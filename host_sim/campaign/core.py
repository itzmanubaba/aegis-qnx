"""ctypes binding to the shipped v1 control step (qnx_target/src/aegis_ctrl.h).

`build()` compiles csrc/campaign_core.c -- which only #includes the unmodified
controller headers -- with the same flags as `make -C qnx_target host`
(-O2 -Wall -Wextra -Werror -std=gnu11, test-only Linux QNX-API shim) into a shared
library cached by the sha256 of every input header. Nothing here re-implements the
barrier, the watchdog or the safe stop: `Controller.step()` runs the real C.
"""
from __future__ import annotations

import ctypes
import hashlib
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
CSRC = HERE / "csrc" / "campaign_core.c"
INC = [ROOT / "shared", ROOT / "qnx_target" / "src", ROOT / "qnx_target" / "compat"]
BUILD_DIR = HERE / "_build"
CFLAGS = ["-O2", "-Wall", "-Wextra", "-Werror", "-std=gnu11", "-D_GNU_SOURCE", "-fPIC", "-shared"]

STATE_NAMES = {0: "INIT", 1: "NOMINAL", 2: "CBF_CLAMPED", 3: "WATCHDOG", 4: "FAILOVER", 5: "ESTOP"}
NJ = 2


def _inputs() -> list[Path]:
    hdrs = sorted(p for d in INC for p in d.glob("*.h"))
    return [CSRC] + hdrs


def source_hash() -> str:
    h = hashlib.sha256()
    for p in _inputs():
        h.update(p.name.encode())
        h.update(p.read_bytes())
    h.update(" ".join(CFLAGS).encode())
    return h.hexdigest()


def build(force: bool = False) -> Path:
    """Compile (once per source hash) and return the .so path. Raises on compiler error."""
    sha = source_hash()
    so = BUILD_DIR / f"libcampaign_core_{sha[:16]}.so"
    if so.exists() and not force:
        return so
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", suffix=".so", dir=BUILD_DIR)
    os.close(fd)
    cmd = ["gcc", *CFLAGS, *[f"-I{d}" for d in INC], str(CSRC), "-o", tmp, "-lm"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        os.unlink(tmp)
        raise RuntimeError(f"campaign_core build failed:\n{' '.join(cmd)}\n{r.stderr}")
    os.replace(tmp, so)              # atomic: parallel workers never see a half-written .so
    return so


class _Out(ctypes.Structure):
    _fields_ = [
        ("state", ctypes.c_uint32), ("mask", ctypes.c_uint32), ("replied", ctypes.c_uint32),
        ("tau_in", ctypes.c_float * NJ), ("tau_safe", ctypes.c_float * NJ), ("margin", ctypes.c_float * NJ),
        ("clamp_events", ctypes.c_uint32), ("clamp_ticks", ctypes.c_uint32),
        ("watchdog_events", ctypes.c_uint32), ("estop_events", ctypes.c_uint32),
        ("limit_violations", ctypes.c_uint32), ("tick_count", ctypes.c_uint64), ("seq", ctypes.c_uint64),
    ]


_LIB = None


def lib() -> ctypes.CDLL:
    global _LIB
    if _LIB is None:
        L = ctypes.CDLL(str(build()))
        F = ctypes.POINTER(ctypes.c_float)
        L.cc_new.restype = ctypes.c_void_p
        L.cc_new.argtypes = [ctypes.c_uint32, ctypes.c_float, ctypes.c_char_p]
        L.cc_free.argtypes = [ctypes.c_void_p]
        L.cc_feasible.argtypes = [ctypes.c_void_p]
        L.cc_log_bytes.argtypes = [ctypes.c_void_p]
        L.cc_log_bytes.restype = ctypes.c_long
        L.cc_set_estop.argtypes = [ctypes.c_void_p, ctypes.c_int]
        L.cc_feed.argtypes = [ctypes.c_void_p, ctypes.c_uint64, F, F, F, ctypes.c_int, ctypes.c_uint64]
        L.cc_step.argtypes = [ctypes.c_void_p, ctypes.c_uint64, ctypes.POINTER(_Out)]
        L.cc_out_size.restype = ctypes.c_size_t
        L.cc_num_joints.restype = ctypes.c_uint
        L.cc_watchdog_ns.restype = ctypes.c_uint64
        if L.cc_out_size() != ctypes.sizeof(_Out):
            raise RuntimeError("cc_out_t layout mismatch between C and Python")
        if L.cc_num_joints() != NJ:
            raise RuntimeError("campaign core expects the 2-joint v1 controller")
        _LIB = L
    return _LIB


@dataclass
class StepOut:
    state: int
    mask: int
    replied: bool
    tau_in: tuple
    tau_safe: tuple
    margin: tuple
    clamp_events: int
    clamp_ticks: int
    watchdog_events: int
    estop_events: int
    limit_violations: int
    tick_count: int
    seq: int

    @property
    def state_name(self) -> str:
        return STATE_NAMES.get(self.state, "UNKNOWN")


class Controller:
    """One v1 controller instance (primary role) with private shared memory."""

    def __init__(self, latency_s: float = 0.0, log_path: str | None = None, role: int = 1) -> None:
        self._L = lib()
        self._h = self._L.cc_new(role, float(latency_s), log_path.encode() if log_path else None)
        if not self._h:
            raise MemoryError("cc_new failed")
        self._q = (ctypes.c_float * NJ)()
        self._dq = (ctypes.c_float * NJ)()
        self._tau = (ctypes.c_float * NJ)()
        self._o = _Out()

    def close(self) -> None:
        if self._h:
            self._L.cc_free(self._h)
            self._h = None

    def __del__(self) -> None:  # pragma: no cover - GC path
        try:
            self.close()
        except Exception:
            pass

    @property
    def feasible(self) -> bool:
        return bool(self._L.cc_feasible(self._h))

    @property
    def log_bytes(self) -> int:
        return int(self._L.cc_log_bytes(self._h))

    @property
    def watchdog_ns(self) -> int:
        return int(self._L.cc_watchdog_ns())

    def set_estop(self, on: bool) -> None:
        self._L.cc_set_estop(self._h, 1 if on else 0)

    def feed(self, seq: int, q, dq, tau_ai, policy_valid: bool, now_ns: int) -> None:
        for i in range(NJ):
            self._q[i] = q[i]
            self._dq[i] = dq[i]
            self._tau[i] = tau_ai[i]
        self._L.cc_feed(self._h, seq, self._q, self._dq, self._tau, 1 if policy_valid else 0, now_ns)

    def step(self, now_ns: int) -> StepOut:
        o = self._o
        self._L.cc_step(self._h, now_ns, ctypes.byref(o))
        return StepOut(o.state, o.mask, bool(o.replied), tuple(o.tau_in), tuple(o.tau_safe), tuple(o.margin),
                       o.clamp_events, o.clamp_ticks, o.watchdog_events, o.estop_events,
                       o.limit_violations, o.tick_count, o.seq)
