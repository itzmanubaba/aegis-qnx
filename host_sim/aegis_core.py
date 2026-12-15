"""
ctypes wrapper of the host build of the QNX shield core, `libaegis_core.so` (qnx-core, `make -C qnx_target libcore`
-> qnx_target/build/v2/lib/libaegis_core.so). It lets Python run the *same C code* that runs on the QNX guest: the
v2 seal/open (HMAC-SHA256) path and the shield filter, for differential tests, the campaign and training with the
shield in the loop.

C ABI (qnx-core's, documented in qnx_target/src/v2/libcore.c; the integrator aligned this wrapper to it when the
streams merged -- proto-py's pre-merge reading bound `aegis_v2_check` and a wire-struct filter, which the real
library does not export):

    int    aegis_v2_seal(unsigned type, const uint8_t key[32], void *buf, size_t len);       /* 0 ok */
    int    aegis_v2_open(unsigned type, const uint8_t key[32], const void *buf, size_t len, void *out);
           /* AEGIS_REJ_OK (-1) or the 0-based index into aegis_proto.REJECT_KEYS; checks with expect_n =
              expect_robot = 0 ("don't check"), so this wrapper applies expect_n / expect_robot afterwards */
    void  *aegis_filter_new_ex(int robot_id, unsigned latency_ms, unsigned watchdog_ms, int lie_ff);
    int    aegis_filter_step(void *h, const aegis_core_state_t *s, const aegis_core_policy_t *p /* or NULL */,
                             aegis_core_out_t *out);
    int    aegis_filter_set_payload(void *h, double kg);
    void   aegis_filter_free(void *h);
    size_t aegis_core_sizeof(int which);                     /* 0 state, 1 policy, 2 out: checked at load */

There is no Python fallback: if the library is missing every entry point raises CoreLibMissing with the build
command (contract §0.1 rule 4, no silent fallback).
"""
from __future__ import annotations

import ctypes
import os
from pathlib import Path

import aegis_proto as proto

ROOT = Path(__file__).resolve().parents[1]
CANDIDATES = (
    ROOT / "qnx_target" / "build" / "v2" / "lib" / "libaegis_core.so",      # qnx-core's Makefile (make libcore)
    ROOT / "qnx_target" / "build" / "host" / "libaegis_core.so",
    ROOT / "qnx_target" / "build" / "linux-mock" / "libaegis_core.so",
    ROOT / "qnx_target" / "build" / "libaegis_core.so",
)


MAX_J = 8
MAX_H = 16


class CoreHS(ctypes.Structure):
    _fields_ = [("c", ctypes.c_float * 3), ("r", ctypes.c_float), ("v", ctypes.c_float * 3), ("kind", ctypes.c_uint8),
                ("pad", ctypes.c_uint8 * 3)]


class CoreState(ctypes.Structure):
    """aegis_core_state_t (libcore.c)."""
    _fields_ = [("t_ns", ctypes.c_uint64), ("n", ctypes.c_uint32), ("sensor_ok", ctypes.c_uint32),
                ("q", ctypes.c_double * MAX_J), ("dq", ctypes.c_double * MAX_J), ("ft_force", ctypes.c_float * 3),
                ("skin_n", ctypes.c_float * 3), ("n_h", ctypes.c_uint32), ("estop", ctypes.c_uint32),
                ("h", CoreHS * MAX_H)]


class CorePolicy(ctypes.Structure):
    """aegis_core_policy_t (libcore.c)."""
    _fields_ = [("policy_session", ctypes.c_uint64), ("policy_seq", ctypes.c_uint64), ("rflags", ctypes.c_uint32),
                ("pad", ctypes.c_uint32), ("tau_ai", ctypes.c_double * MAX_J)]


class CoreOut(ctypes.Structure):
    """aegis_shield_out_t (aegis_shield.h)."""
    _fields_ = [("tau", ctypes.c_double * MAX_J), ("h_joint", ctypes.c_double * MAX_J),
                ("clamp", ctypes.c_uint8 * MAX_J), ("reasons", ctypes.c_uint32), ("state", ctypes.c_uint8),
                ("stop_cat", ctypes.c_uint8), ("out_flags", ctypes.c_uint8), ("infeasible", ctypes.c_uint8),
                ("speed_scale", ctypes.c_double), ("h_min_staff_m", ctypes.c_double),
                ("h_min_head_m", ctypes.c_double), ("probe_force_n", ctypes.c_double),
                ("force_limit_n", ctypes.c_double), ("task_residual", ctypes.c_double)]


class CoreLibMissing(RuntimeError):
    pass


class CoreError(RuntimeError):
    pass


def find_library() -> Path:
    env = os.environ.get("AEGIS_CORE_LIB")
    if env:
        p = Path(env)
        if not p.is_file():
            raise CoreLibMissing(f"AEGIS_CORE_LIB={p} does not exist")
        return p
    for p in CANDIDATES:
        if p.is_file():
            return p
    raise CoreLibMissing("libaegis_core.so not found (looked in $AEGIS_CORE_LIB and "
                         + ", ".join(os.path.relpath(c, ROOT) for c in CANDIDATES)
                         + "). Build it with `make -C qnx_target libcore` (qnx-core).")


_lib = None
_lib_path: Path | None = None


def load(path: str | os.PathLike | None = None) -> ctypes.CDLL:
    """Load (once) and type the library. Raises CoreLibMissing / CoreError, never returns a stand-in."""
    global _lib, _lib_path
    p = Path(path) if path is not None else find_library()
    if _lib is not None and _lib_path == p:
        return _lib
    try:
        lib = ctypes.CDLL(str(p))
    except OSError as e:
        raise CoreLibMissing(f"cannot load {p}: {e}") from None
    missing = [s for s in ("aegis_v2_seal", "aegis_v2_open", "aegis_filter_new_ex", "aegis_filter_step",
                           "aegis_filter_free", "aegis_core_sizeof") if not hasattr(lib, s)]
    if missing:
        raise CoreError(f"{p} lacks symbols {missing}")
    vp, cp, sz = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t
    u = ctypes.c_uint
    lib.aegis_v2_seal.argtypes = [u, cp, vp, sz]
    lib.aegis_v2_seal.restype = ctypes.c_int
    lib.aegis_v2_open.argtypes = [u, cp, vp, sz, vp]
    lib.aegis_v2_open.restype = ctypes.c_int
    lib.aegis_filter_new_ex.argtypes = [ctypes.c_int, u, u, ctypes.c_int]
    lib.aegis_filter_new_ex.restype = vp
    lib.aegis_filter_step.argtypes = [vp, ctypes.POINTER(CoreState), ctypes.POINTER(CorePolicy),
                                      ctypes.POINTER(CoreOut)]
    lib.aegis_filter_step.restype = ctypes.c_int
    lib.aegis_filter_free.argtypes = [vp]
    lib.aegis_filter_free.restype = None
    lib.aegis_core_sizeof.argtypes = [ctypes.c_int]
    lib.aegis_core_sizeof.restype = sz
    if hasattr(lib, "aegis_filter_set_payload"):
        lib.aegis_filter_set_payload.argtypes = [vp, ctypes.c_double]
        lib.aegis_filter_set_payload.restype = ctypes.c_int
    for i, st in enumerate((CoreState, CorePolicy, CoreOut)):
        if lib.aegis_core_sizeof(i) != ctypes.sizeof(st):
            raise CoreError(f"{p}: ABI mismatch for {st.__name__}: C {lib.aegis_core_sizeof(i)} bytes, "
                            f"ctypes {ctypes.sizeof(st)} bytes")
    _lib, _lib_path = lib, p
    return lib


def _key(key: bytes) -> bytes:
    if len(key) != proto.KEY_SIZE:
        raise ValueError(f"key must be {proto.KEY_SIZE} bytes")
    return bytes(key)


REJ_OK = -1


def reject_name(code: int) -> str:
    """AEGIS_REJ_* code -> status `rejects` key ("ok" for AEGIS_REJ_OK)."""
    if code == REJ_OK:
        return "ok"
    if 0 <= code < len(proto.REJECT_KEYS):
        return proto.REJECT_KEYS[code]
    return f"unknown({code})"


def seal(msg_type: int, key: bytes, body: bytes) -> bytes:
    """C seal of a packed body (len = size - 16). Same contract as aegis_proto.seal()."""
    t = proto.MsgType(msg_type)
    size = proto.MSG_SIZE[t]
    if len(body) != size - proto.MAC_SIZE:
        raise ValueError(f"{t.name} body must be {size - proto.MAC_SIZE} bytes")
    buf = ctypes.create_string_buffer(bytes(body) + bytes(proto.MAC_SIZE), size)
    rc = load().aegis_v2_seal(int(t), _key(key), buf, size)
    if rc != 0:
        raise CoreError(f"aegis_v2_seal({t.name}) returned {rc}")
    return buf.raw


def open_(msg_type: int, key: bytes, frame: bytes, *, expect_n: int = 0, expect_robot: int = 0):
    """C structural + MAC check of a frame (libaegis_core aegis_v2_open). Returns the parsed message
    (aegis_proto.unpack_*) or raises ProtoError with the reason the C code reported, so C and Python verdicts
    compare one to one. expect_n / expect_robot are applied after the C check (the exported open checks neither),
    so a frame that fails both a MAC and the robot pin reports `mac` here."""
    t = proto.MsgType(msg_type)
    frame = bytes(frame)
    inbuf = ctypes.create_string_buffer(frame, len(frame))
    out = ctypes.create_string_buffer(max(len(frame), 1))
    rc = load().aegis_v2_open(int(t), _key(key), inbuf, len(frame), out)
    if rc != REJ_OK:
        raise proto.ProtoError(reject_name(rc), "libaegis_core")
    if expect_n and frame[6] != expect_n:
        raise proto.ProtoError("njoints", "libaegis_core")
    if expect_robot and frame[7] != expect_robot:
        raise proto.ProtoError("robot", "libaegis_core")
    return proto.UNPACK[t](frame)


class Filter:
    """One instance of the exact C shield filter (libaegis_core) for a robot (`gen3` / `planar2` or a RobotId)."""

    def __init__(self, robot: int | str, *, latency_ms: int = 8, watchdog_ms: int = 25, lie_ff: bool = True):
        robot_id = proto.ROBOT_IDS[robot] if isinstance(robot, str) else int(robot)
        self._lib = load()
        self._h = self._lib.aegis_filter_new_ex(robot_id, latency_ms, watchdog_ms, int(lie_ff))
        if not self._h:
            raise CoreError(f"aegis_filter_new_ex({robot_id}, {latency_ms}, {watchdog_ms}) returned NULL")
        self.robot_id = robot_id
        self.n = proto.ROBOT_N[proto.RobotId(robot_id)]

    def set_payload(self, kg: float) -> None:
        if self._lib.aegis_filter_set_payload(self._h, float(kg)) != 0:
            raise CoreError(f"aegis_filter_set_payload({kg}) refused")

    def step(self, t_ns: int, q, dq, *, tau_ai=None, policy_session: int = 1, policy_seq: int | None = None,
             rflags: int = proto.RF_VALID, sensor_ok: int = 0x7, estop: bool = False, ft_force=(0.0, 0.0, 0.0),
             skin_n=(0.0, 0.0, 0.0), spheres=()) -> CoreOut:
        """One tick. `tau_ai` None means no new policy record this tick (the watchdog keeps counting).
        spheres: iterable of (centre xyz, radius, velocity xyz, kind). Returns the C aegis_shield_out_t."""
        n = len(q)
        if len(dq) != n or n < 1 or n > MAX_J:
            raise ValueError("q and dq must have the same length 1..8")
        st = CoreState(t_ns=int(t_ns), n=n, sensor_ok=sensor_ok, n_h=0, estop=1 if estop else 0)
        for j in range(n):
            st.q[j], st.dq[j] = float(q[j]), float(dq[j])
        for k in range(3):
            st.ft_force[k], st.skin_n[k] = float(ft_force[k]), float(skin_n[k])
        for k, (c, r, v, kind) in enumerate(list(spheres)[:MAX_H]):
            st.h[k].c[:] = [float(x) for x in c]
            st.h[k].r = float(r)
            st.h[k].v[:] = [float(x) for x in v]
            st.h[k].kind = int(kind)
            st.n_h = k + 1
        pol = None
        if tau_ai is not None:
            self._seq = (getattr(self, "_seq", 0) + 1) if policy_seq is None else int(policy_seq)
            pol = CorePolicy(policy_session=int(policy_session), policy_seq=self._seq, rflags=int(rflags))
            for j in range(n):
                pol.tau_ai[j] = float(tau_ai[j])
        out = CoreOut()
        rc = self._lib.aegis_filter_step(self._h, ctypes.byref(st), ctypes.byref(pol) if pol is not None else None,
                                         ctypes.byref(out))
        if rc != 0:
            raise CoreError(f"aegis_filter_step returned {rc}")
        return out

    def close(self):
        if self._h:
            self._lib.aegis_filter_free(self._h)
        self._h = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
