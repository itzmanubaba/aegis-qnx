"""
Target adapters used by the dashboard, the plant bridge and the E2E verifier (owner: ui-back).

QnxSshTarget    -- the real QNX OS 8.0 guest (QEMU, ssh 127.0.0.1:2222), status/audit/slog2/pidin
                   reads and the operator actions (kill -9 of the primary pid, chaos_hog, E-STOP latch,
                   /dev/aegis/cmd, /dev/aegis/estop_reset).
MockLocalTarget -- the Linux mock target (qnx_target/build/linux-mock, TEST ONLY), launched in a
                   private 0700 directory, on an ephemeral UDP port, in its own process group.
                   Always labelled ``LINUX MOCK TARGET — NOT QNX``.

Security rules implemented here (contract §5.12, findings L-29, L-30, SCRIPTS1-04, SCRIPTS3-03,
SCRIPTS3-06, WEB1-07, WEB3-01):
  * ssh runs with BatchMode, IdentitiesOnly, StrictHostKeyChecking=yes against a pinned known_hosts
    file, and a ``%C`` ControlPath (hash of host, port and user); host-key checking is never disabled.
  * remote commands are built only from fixed templates plus values that were validated (ints, floats,
    regex tokens) and ``shlex.quote``-d; nothing user-typed reaches a remote shell unvalidated.
  * non-idempotent commands (kill -9, chaos_hog, RESPAWN, HANDBACK, MARK, ...) are never retried;
    a transport error after sending raises ``TargetUncertain`` ("outcome unknown") instead.
  * the primary is killed by the pid read from a *fresh* status, never ``slay`` by name.
  * the mock never pattern-matches command lines to kill: it kills only its own process group.
"""
from __future__ import annotations

import json
import math
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

from aegis_proto import CTRL_PORT

ROOT = Path(__file__).resolve().parent.parent
MOCK_LABEL = "LINUX MOCK TARGET — NOT QNX"
QNX_LABEL = "QNX OS 8.0 TARGET (QEMU/KVM guest)"

MARK_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
SIMPLE_CMDS = ("RESPAWN", "RESET_COUNTERS", "HANDBACK")
PIDIN_RE = re.compile(r"^\s*(\d+)\s+(\d+)\s+(\S+)\s+(\d+)([a-z?])\s+(\S+)\s*(.*)$")
SLOG_KEEP = 2000


class TargetError(RuntimeError):
    """A target operation failed. ``str()`` is safe to show to a browser; ``detail`` is server-side
    only (it can contain ssh stderr, guest paths or command lines, WEB1-07)."""

    def __init__(self, public: str, detail: str | None = None) -> None:
        super().__init__(public)
        self.detail = detail if detail is not None else public


class TargetUncertain(TargetError):
    """A non-idempotent command may or may not have run (ssh transport error after sending).
    It is reported as such and never re-sent (WEB3-01, SCRIPTS3-03)."""


# ------------------------------------------------------------------------------------------
# helpers shared by both targets
# ------------------------------------------------------------------------------------------
def build_cmd(cmd: str, arg: str | float | None = None) -> str:
    """Validate one /dev/aegis/cmd line (contract §4.9). Raises ValueError on anything else."""
    if cmd in SIMPLE_CMDS:
        if arg is not None:
            raise ValueError(f"{cmd} takes no argument")
        return cmd
    if cmd == "MARK":
        if not isinstance(arg, str) or not MARK_RE.match(arg):
            raise ValueError("MARK token must match [A-Za-z0-9_-]{1,32}")
        return f"MARK {arg}"
    if cmd == "PAYLOAD":
        if isinstance(arg, bool) or not isinstance(arg, (int, float)) or not math.isfinite(arg) \
                or not 0.0 <= float(arg) <= 2.0:
            raise ValueError("PAYLOAD kg must be finite and within 0..2.0")
        return f"PAYLOAD {float(arg):.3f}"
    if cmd == "LOG_LEVEL":
        if isinstance(arg, bool) or not isinstance(arg, int) or not 0 <= arg <= 3:
            raise ValueError("LOG_LEVEL must be an int 0..3")
        return f"LOG_LEVEL {arg}"
    raise ValueError(f"unsupported command {cmd!r}")


def status_schema(st: dict) -> str:
    """'v2' for aegis.status.v2, 'v1' for the legacy flat status, '' if unrecognised."""
    if not isinstance(st, dict):
        return ""
    if st.get("schema") == "aegis.status.v2":
        return "v2"
    if "state" in st and ("active_role" in st or "primary_pid" in st):
        return "v1"
    return ""


def primary_pid_of(st: dict) -> int | None:
    v = (st.get("controller") or {}).get("primary_pid") if status_schema(st) == "v2" else st.get("primary_pid")
    if isinstance(v, bool) or not isinstance(v, int) or v <= 1:
        return None
    return v


def parse_pidin(lines: list[str]) -> list[dict]:
    """Parse QNX ``pidin`` default output (pid tid name prio+policy STATE [blocked])."""
    rows = []
    for ln in lines:
        m = PIDIN_RE.match(ln)
        if not m:
            continue
        pid, tid, name, prio, pol, state, blocked = m.groups()
        rows.append({"pid": int(pid), "tid": int(tid), "name": name, "prio": int(prio), "policy": pol,
                     "prio_str": f"{prio}{pol}", "state": state, "blocked": blocked.strip()})
    return rows


class SlogTail:
    """Thread-safe ring of slog2 lines with monotonically increasing sequence numbers."""

    def __init__(self, keep: int = SLOG_KEEP) -> None:
        self._lines: deque = deque(maxlen=keep)
        self._seq = 0
        self._lock = threading.Lock()
        self.listeners: list = []          # callables(line_dict), called outside the lock

    def push(self, text: str, source: str) -> dict:
        text = text.rstrip("\n")[:400]
        with self._lock:
            self._seq += 1
            item = {"seq": self._seq, "wall_ns": time.time_ns(), "line": text, "source": source,
                    "buffer": _slog_buffer(text)}
            self._lines.append(item)
        for fn in list(self.listeners):
            try:
                fn(item)
            except Exception:   # noqa: BLE001 - a listener must never kill the tail
                pass
        return item

    def since(self, seq: int, limit: int = 500) -> list[dict]:
        with self._lock:
            out = [x for x in self._lines if x["seq"] > seq]
        return out[-limit:]

    @property
    def seq(self) -> int:
        return self._seq


def _slog_buffer(line: str) -> str | None:
    m = re.search(r"\b(aegis_[a-z_]+|chaos_hog)\b", line)
    return m.group(1) if m else None


# ------------------------------------------------------------------------------------------
class BaseTarget:
    kind = "base"
    label = "target"
    udp_port = CTRL_PORT
    udp_host = "127.0.0.1"

    def __init__(self) -> None:
        self.chaos_on = False
        self.chaos_until = 0.0          # monotonic time the last bounded storm ends
        self.estop_on = False
        self.slog_tail = SlogTail()
        self.last_status: dict = {}

    # --- reads --------------------------------------------------------------------------
    def status(self) -> dict:
        raise NotImplementedError

    def audit(self) -> list[dict]:
        return []

    def pidin(self) -> dict:
        raise NotImplementedError

    def slog(self, lines: int = 40) -> list[str]:
        return [x["line"] for x in self.slog_tail.since(0)][-int(lines):]

    def start_slog_follow(self) -> None:
        pass

    def stop_slog_follow(self) -> None:
        pass

    # --- actions ------------------------------------------------------------------------
    def slay_primary(self) -> str:
        raise NotImplementedError

    def chaos(self, seconds: float) -> str:
        raise NotImplementedError

    def set_chaos(self, on: bool, seconds: float | None = None) -> str:
        """v1-compatible wrapper (plant_bridge.py): bounded storm on, or stop."""
        if on:
            return self.chaos(float(seconds or 20.0))
        return self.chaos_stop()

    def chaos_stop(self) -> str:
        raise NotImplementedError

    def estop_latch(self) -> str:
        raise NotImplementedError

    def estop_reset(self, step: str) -> str:
        raise NotImplementedError

    def set_estop(self, on: bool) -> str:
        """v1-only API kept for plant_bridge.py: latch, or release a v1 device by writing 0.
        The v2 dashboard never releases through this; it uses estop_reset(RESET/ENABLE)."""
        raise NotImplementedError

    def command(self, cmd: str, arg=None) -> str:
        raise NotImplementedError

    def info(self) -> dict:
        return {"kind": self.kind, "label": self.label}

    def warmup(self) -> None:
        pass

    def close(self) -> None:
        self.stop_slog_follow()

    @property
    def chaos_active(self) -> bool:
        return self.chaos_on and time.monotonic() < self.chaos_until


# ------------------------------------------------------------------------------------------
class QnxSshTarget(BaseTarget):
    kind = "qnx"
    label = QNX_LABEL

    def __init__(self, host: str = "127.0.0.1", port: int | None = None, user: str = "root",
                 key: str | None = None, bin_dir: str = "/data/aegis", known_hosts: str | None = None,
                 udp_addr: str | None = None, ssh_bin: str = "ssh") -> None:
        super().__init__()
        self.host = host
        self.port = int(port or os.environ.get("QNX_SSH_PORT", 2222))
        self.user = user
        self.key = key or os.environ.get("QNX_SSH_KEY") or _default_key()
        self.bin_dir = bin_dir
        self.known_hosts = Path(known_hosts or os.environ.get("AEGIS_KNOWN_HOSTS",
                                                              ROOT / "scripts" / "qnx_known_hosts"))
        addr = udp_addr or os.environ.get("AEGIS_QNX_ADDR", "127.0.0.1:5555")
        h, _, p = addr.rpartition(":")
        self.udp_host, self.udp_port = h or "127.0.0.1", int(p)
        self.ssh_bin = ssh_bin
        self._follow: subprocess.Popen | None = None
        self._follow_stop = threading.Event()
        self._follow_thread: threading.Thread | None = None

    # --- ssh plumbing -------------------------------------------------------------------
    def ssh_argv(self) -> list[str]:
        cm = Path.home() / ".ssh" / "aegis-cm-%C"
        return [self.ssh_bin, "-i", self.key, "-p", str(self.port),
                "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={self.known_hosts}",
                "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=5",
                "-o", "ServerAliveCountMax=3",
                "-o", "ControlMaster=auto", "-o", f"ControlPath={cm}", "-o", "ControlPersist=600",
                f"{self.user}@{self.host}", "--"]

    def _preflight(self) -> None:
        if not self.known_hosts.is_file():
            raise TargetError("pinned known_hosts file missing (harden: scripts/qnx_known_hosts)",
                              f"known_hosts not found: {self.known_hosts}")

    def run(self, remote: str, *, idempotent: bool, timeout: float = 10.0) -> str:
        """Run one fixed-template remote command. Idempotent reads may be retried once on an ssh
        transport error (exit 255) or timeout; anything else is sent exactly once."""
        self._preflight()
        attempts = 2 if idempotent else 1
        last_detail = ""
        for _ in range(attempts):
            try:
                out = subprocess.run(self.ssh_argv() + [remote], capture_output=True, text=True,
                                     timeout=timeout, stdin=subprocess.DEVNULL)
            except subprocess.TimeoutExpired:
                last_detail = f"ssh timeout after {timeout:.0f} s: {remote}"
                if not idempotent:
                    raise TargetUncertain("target action timed out; outcome unknown (not retried)",
                                          last_detail) from None
                continue
            if out.returncode == 255:
                last_detail = (out.stderr.strip() or "ssh transport error")[:400]
                if not idempotent:
                    raise TargetUncertain("ssh transport error; outcome unknown (not retried)", last_detail)
                continue
            if out.returncode != 0:
                raise TargetError(f"target command failed (exit {out.returncode})",
                                  f"{remote}: {out.stderr.strip()[:400]}")
            return out.stdout
        raise TargetError("target unreachable over ssh", last_detail)

    def warmup(self) -> None:
        """Open the ControlMaster channel before time-critical actions need it."""
        self.run("true", idempotent=True, timeout=30)

    # --- reads --------------------------------------------------------------------------
    def status(self) -> dict:
        st = json.loads(self.run("cat /dev/aegis/status", idempotent=True, timeout=5))
        if isinstance(st, dict):
            self.last_status = st
        return st

    def audit(self) -> list[dict]:
        try:
            out = self.run("tail -n 64 /dev/aegis/audit 2>/dev/null || true", idempotent=True, timeout=5)
        except TargetError:
            return []
        rows = []
        for ln in out.splitlines()[-64:]:
            try:
                obj = json.loads(ln)
            except ValueError:
                continue
            if isinstance(obj, dict):
                rows.append(obj)
        return rows

    def pidin(self) -> dict:
        out = self.run("pidin", idempotent=True, timeout=8)
        lines = out.splitlines()[:600]
        return {"source": "pidin (QNX)", "lines": lines, "rows": parse_pidin(lines)}

    def slog(self, lines: int = 40) -> list[str]:
        if self.slog_tail.seq == 0:
            out = self.run(f"slog2info 2>/dev/null | tail -n {int(max(1, min(lines, 500)))}",
                           idempotent=True, timeout=10)
            return [ln for ln in out.splitlines() if ln.strip()]
        return super().slog(lines)

    def start_slog_follow(self) -> None:
        """Long-lived ``slog2info -w`` over the ControlMaster; restarted with backoff if ssh exits."""
        if self._follow_thread and self._follow_thread.is_alive():
            return
        self._follow_stop.clear()
        self._follow_thread = threading.Thread(target=self._follow_loop, name="slog2-follow", daemon=True)
        self._follow_thread.start()

    def _follow_loop(self) -> None:
        backoff = 1.0
        while not self._follow_stop.is_set():
            try:
                self._preflight()
                self._follow = subprocess.Popen(self.ssh_argv() + ["slog2info -w"], stdout=subprocess.PIPE,
                                                stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                                text=True, errors="replace", start_new_session=True)
                self.slog_tail.push("[dashboard] slog2info -w attached", "dashboard")
                backoff = 1.0
                assert self._follow.stdout is not None
                for line in self._follow.stdout:
                    if self._follow_stop.is_set():
                        break
                    self.slog_tail.push(line[:400], "slog2")
                self._follow.wait(timeout=2)
            except (OSError, TargetError, subprocess.TimeoutExpired) as exc:
                self.slog_tail.push(f"[dashboard] slog2 tail error: {str(exc)[:120]}", "dashboard")
            if self._follow_stop.wait(backoff):
                break
            backoff = min(backoff * 2, 15.0)

    def stop_slog_follow(self) -> None:
        self._follow_stop.set()
        p = self._follow
        if p and p.poll() is None:
            with _suppress():
                os.killpg(p.pid, signal.SIGTERM)
            with _suppress():
                p.wait(timeout=2)

    # --- actions ------------------------------------------------------------------------
    def slay_primary(self) -> str:
        """kill -9 the primary pid read from a *fresh* status (contract §1.5, never slay by name)."""
        st = self.status()
        pid = primary_pid_of(st)
        if pid is None:
            raise TargetError("no primary pid in a fresh status read; nothing killed")
        out = self.run(f"kill -9 {int(pid)}; echo $?", idempotent=False, timeout=10).strip().splitlines()
        rc = out[-1] if out else "?"
        if rc != "0":
            raise TargetError(f"kill -9 {pid} returned {rc}")
        return f"kill -9 {pid} (primary pid from fresh status): ok"

    def chaos(self, seconds: float) -> str:
        secs = int(seconds)
        if not 1 <= secs <= 60:
            raise ValueError("chaos seconds must be 1..60")
        log = "/tmp/aegis_chaos_hog.log"
        bin_ = shlex.quote(f"{self.bin_dir}/chaos_hog")
        remote = (f"{bin_} 4 10 {secs} </dev/null >{log} 2>&1 & "
                  f"sleep 0.4; cat {log}; echo '--- pidin -p chaos_hog'; pidin -p chaos_hog 2>&1 | head -n 12")
        out = self.run(remote, idempotent=False, timeout=15)
        self.chaos_on = True
        self.chaos_until = time.monotonic() + secs
        return out.strip()

    def chaos_stop(self) -> str:
        out = self.run("slay -f chaos_hog >/dev/null 2>&1; echo $?", idempotent=True, timeout=10)
        self.chaos_on = False
        return f"slay -f chaos_hog: {out.strip()}"

    def estop_latch(self) -> str:
        # Latching twice is harmless (idempotent), but keep the deadline short: it is the ssh leg
        # of the E-STOP fan-out, the UDP legs already went out.
        out = self.run("echo 1 > /dev/aegis/estop && cat /dev/aegis/estop", idempotent=True, timeout=3)
        self.estop_on = True
        return out.strip()

    def estop_reset(self, step: str) -> str:
        if step not in ("RESET", "ENABLE"):
            raise ValueError("step must be RESET or ENABLE")
        out = self.run(f"echo {step} > /dev/aegis/estop_reset && echo ok", idempotent=False, timeout=5)
        return out.strip()

    def set_estop(self, on: bool) -> str:
        out = self.run(f"echo {1 if on else 0} > /dev/aegis/estop && cat /dev/aegis/estop",
                       idempotent=bool(on), timeout=10)
        self.estop_on = on
        return out.strip()

    def command(self, cmd: str, arg=None) -> str:
        line = build_cmd(cmd, arg)
        idem = cmd in ("RESET_COUNTERS", "LOG_LEVEL", "PAYLOAD")
        out = self.run(f"echo {shlex.quote(line)} > /dev/aegis/cmd && cat /dev/aegis/cmd",
                       idempotent=idem, timeout=10)
        return out.strip()

    def info(self) -> dict:
        d = super().info()
        d.update(udp=f"{self.udp_host}:{self.udp_port}")
        return d


def _default_key() -> str:
    """Prefer a dedicated key (SCRIPTS3-06); fall back to the key the existing VM bootstrap used."""
    dedicated = Path.home() / ".ssh" / "aegis_qnx_ed25519"
    return str(dedicated if dedicated.exists() else Path.home() / ".ssh" / "id_ed25519")


class _suppress:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return exc[0] is not None and issubclass(exc[0], (OSError, ProcessLookupError,
                                                         subprocess.TimeoutExpired))


# ------------------------------------------------------------------------------------------
def free_udp_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


class MockLocalTarget(BaseTarget):
    """Linux mock target -- TEST ONLY, never presented as QNX.

    Runs the qnx-core Linux mock binaries in a private ``mkdtemp`` directory (0700), on an
    ephemeral UDP port, with a per-run shm name, inside one process group that is the only thing
    ``close()`` kills (L-30). Two generations are supported:

      v1  mock_resmgr + safety_supervisor + shadow_controller (flat status, FIFOs under dev/aegis)
      v2  aegis_resmgr_mock + aegis_primary + aegis_shadow     (aegis.status.v2, contract §4.9)
    """

    kind = "mock"
    label = MOCK_LABEL

    V2_BINS = ("aegis_resmgr_mock", "aegis_primary", "aegis_shadow")
    V1_BINS = ("mock_resmgr", "safety_supervisor", "shadow_controller")

    def __init__(self, bin_dir: Path | None = None, mock_dir: Path | None = None,
                 holdover_ms: int = 3000, key_dir: str | None = None, robot: str | None = None,
                 udp_port: int | None = None) -> None:
        super().__init__()
        self.bin_dir = Path(bin_dir or ROOT / "qnx_target" / "build" / "linux-mock")
        explicit = mock_dir or os.environ.get("AEGIS_MOCK_DIR")
        self._own_dir = explicit is None
        self.mock_dir = Path(explicit) if explicit else Path(tempfile.mkdtemp(prefix="aegis_mock_"))
        self.dev_dir = self.mock_dir / "dev" / "aegis"
        self.holdover_ms = int(holdover_ms)
        self.key_dir = key_dir or os.environ.get("AEGIS_KEY_DIR")
        self.robot = robot or os.environ.get("AEGIS_ROBOT", "planar2")
        self.udp_port = int(udp_port or os.environ.get("AEGIS_MOCK_UDP_PORT") or free_udp_port())
        self.shm_name = f"/aegis_state_{os.getuid()}_{os.getpid()}_{os.urandom(2).hex()}"
        self.generation = "v2" if all((self.bin_dir / b).exists() for b in self.V2_BINS) else "v1"
        self.env = dict(os.environ, AEGIS_MOCK_DIR=str(self.mock_dir), AEGIS_UDP_PORT=str(self.udp_port),
                        AEGIS_SHM_NAME=self.shm_name, AEGIS_DEV_DIR=str(self.dev_dir))
        self.pgid: int | None = None
        self._procs: list[subprocess.Popen] = []
        self._reaper_stop = threading.Event()
        self._reaper: threading.Thread | None = None
        self._slog_pos = 0
        self._slog_thread: threading.Thread | None = None
        self._slog_stop = threading.Event()
        self._reset_armed_until = 0.0

    # --- lifecycle ----------------------------------------------------------------------
    def _spawn(self, name: str, args: list[str]) -> subprocess.Popen:
        log = open(self.mock_dir / f"{name}.log", "ab")    # noqa: SIM115 - handed to the child
        try:
            # First child leads a new process group (same session, so later children may join it
            # with setpgid; a new *session* would make that EPERM). close() kills only this group.
            kw = {"process_group": 0 if self.pgid is None else self.pgid}
            p = subprocess.Popen([str(self.bin_dir / args[0])] + args[1:], env=self.env, stdout=log,
                                 stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, close_fds=True, **kw)
        finally:
            log.close()
        if self.pgid is None:
            self.pgid = p.pid
        self._procs.append(p)
        return p

    def _reap_loop(self) -> None:
        """Reap our direct children (resmgr, primary, shadow, chaos_hog) as soon as they die, so a
        killed primary never lingers as a zombie that still answers kill(pid, 0). Primaries that the
        shadow respawned are the shadow's children and are reaped by the shadow."""
        while not self._reaper_stop.wait(0.05):
            for p in list(self._procs):
                p.poll()

    def start_stack(self) -> None:
        bins = self.V2_BINS if self.generation == "v2" else self.V1_BINS
        for b in bins + ("chaos_hog",):
            if not (self.bin_dir / b).exists():
                raise TargetError(f"mock binary {b} missing: run 'make -C qnx_target host'")
        self.stop_stack()
        self.mock_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.mock_dir, 0o700)
        (self.mock_dir / "slog2.log").write_text("")
        self._slog_pos = 0
        if self.generation == "v2":
            if not self.key_dir:
                raise TargetError("v2 mock needs AEGIS_KEY_DIR (contract §3.2)")
            common = ["-R", self.robot, "-k", str(self.key_dir), "-p", str(self.udp_port), "-b", "127.0.0.1"]
            self._spawn("resmgr", ["aegis_resmgr_mock", "-r"])
            self._wait_for(lambda: (self.dev_dir / "status").exists(), "mock resmgr status")
            self._spawn("primary", ["aegis_primary", *common, "-c", "0"])
            time.sleep(0.3)
            self._spawn("shadow", ["aegis_shadow", *common, "-c", "1"])
            self._wait_for(lambda: (self.status().get("controller") or {}).get("standby_pid"), "standby armed")
        else:
            self._spawn("resmgr", ["mock_resmgr", "-r"])
            self._wait_for(lambda: (self.dev_dir / "status").exists(), "mock_resmgr status")
            self._spawn("primary", ["safety_supervisor", "-c", "0x1"])
            time.sleep(0.3)
            self._spawn("shadow", ["shadow_controller", "-H", str(self.holdover_ms), "-c", "0x2",
                                   "--", "-c", "0x1"])
            self._wait_for(lambda: self.status().get("shadow_alive"), "shadow armed")
        self._reaper_stop.clear()
        self._reaper = threading.Thread(target=self._reap_loop, name="mock-reaper", daemon=True)
        self._reaper.start()

    def _wait_for(self, pred, what: str, timeout: float = 5.0) -> None:
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                if pred():
                    return
            except (OSError, ValueError, TargetError):
                pass
            time.sleep(0.05)
        raise TargetError(f"timeout waiting for {what}")

    def _pkill(self, name: str) -> int:
        """v1 test-API compatibility (test_mock_target.py): SIGKILL the processes *of this stack's
        process group* whose executable is ``name``. Never touches anything outside the group
        (the old system-wide command-line pattern kill hit other agents' stacks, L-30). Returns 0 if any
        process was killed, 1 otherwise (pkill convention)."""
        if self.pgid is None:
            return 1
        killed = 0
        for p in Path("/proc").iterdir():
            if not p.name.isdigit():
                continue
            try:
                pid = int(p.name)
                if os.getpgid(pid) != self.pgid:
                    continue
                argv0 = (p / "cmdline").read_bytes().split(b"\0", 1)[0].decode(errors="replace")
            except (OSError, ProcessLookupError):
                continue
            if Path(argv0).name == name:
                with _suppress():
                    os.kill(pid, signal.SIGKILL)
                    killed += 1
        return 0 if killed else 1

    def stop_stack(self) -> None:
        if self.pgid is not None:
            with _suppress():
                os.killpg(self.pgid, signal.SIGKILL)
            for p in self._procs:
                with _suppress():
                    p.wait(timeout=2)
        self._procs.clear()
        self.pgid = None
        self._reaper_stop.set()
        shm = Path("/dev/shm") / self.shm_name.lstrip("/")
        with _suppress():
            shm.unlink()

    def close(self) -> None:
        self.stop_slog_follow()
        self.stop_stack()
        if self._own_dir:
            shutil.rmtree(self.mock_dir, ignore_errors=True)

    # --- reads --------------------------------------------------------------------------
    def status(self) -> dict:
        try:
            st = json.loads((self.dev_dir / "status").read_text())
        except OSError as exc:
            raise TargetError("mock status unreadable", str(exc)) from exc
        if isinstance(st, dict):
            self.last_status = st
        return st

    def audit(self) -> list[dict]:
        path = self.dev_dir / "audit"
        try:
            lines = path.read_text().splitlines()[-64:]
        except OSError:
            return []
        rows = []
        for ln in lines:
            try:
                obj = json.loads(ln)
            except ValueError:
                continue
            if isinstance(obj, dict):
                rows.append(obj)
        return rows

    def slog(self, lines: int = 40) -> list[str]:
        try:
            return (self.mock_dir / "slog2.log").read_text().splitlines()[-int(lines):]
        except OSError:
            return []

    def start_slog_follow(self) -> None:
        if self._slog_thread and self._slog_thread.is_alive():
            return
        self._slog_stop.clear()
        self._slog_thread = threading.Thread(target=self._slog_loop, name="mock-slog-follow", daemon=True)
        self._slog_thread.start()

    def _slog_loop(self) -> None:
        path = self.mock_dir / "slog2.log"
        while not self._slog_stop.wait(0.1):
            try:
                size = path.stat().st_size
                if size < self._slog_pos:
                    self._slog_pos = 0          # truncated by a stack restart
                if size == self._slog_pos:
                    continue
                with open(path, "rb") as fh:
                    fh.seek(self._slog_pos)
                    chunk = fh.read(min(size - self._slog_pos, 256 * 1024))
                last_nl = chunk.rfind(b"\n")
                if last_nl < 0:
                    continue
                self._slog_pos += last_nl + 1
                for ln in chunk[:last_nl].decode(errors="replace").splitlines():
                    if ln.strip():
                        self.slog_tail.push(ln, "slog2(mock file)")
            except OSError:
                continue

    def stop_slog_follow(self) -> None:
        self._slog_stop.set()

    def pidin(self) -> dict:
        """Linux /proc view of this stack's processes, formatted like pidin (labelled as mock)."""
        rows, lines = [], []
        pids = []
        for p in Path("/proc").iterdir():
            if not p.name.isdigit():
                continue
            try:
                stat = (p / "stat").read_text()
            except OSError:
                continue
            fields = stat.rsplit(")", 1)[1].split()
            if self.pgid is not None and int(fields[2]) == self.pgid:
                pids.append(int(p.name))
        for pid in sorted(pids):
            try:
                comm = Path(f"/proc/{pid}/comm").read_text().strip()
                tids = sorted(int(t.name) for t in Path(f"/proc/{pid}/task").iterdir())
            except OSError:
                continue
            for tid in tids:
                try:
                    st = Path(f"/proc/{pid}/task/{tid}/stat").read_text().rsplit(")", 1)[1].split()
                except OSError:
                    continue
                state, rt_prio, policy = st[0], int(st[37]), int(st[38])
                pol = {0: "o", 1: "f", 2: "r", 3: "b", 5: "i", 6: "d"}.get(policy, "?")
                row = {"pid": pid, "tid": tid, "name": comm, "prio": rt_prio, "policy": pol,
                       "prio_str": f"{rt_prio}{pol}", "state": state, "blocked": ""}
                rows.append(row)
                lines.append(f"{pid:>8} {tid:>3} {comm:<24} {rt_prio:>3}{pol} {state}")
        return {"source": "linux /proc (mock target, not QNX pidin)", "lines": lines, "rows": rows}

    # --- actions ------------------------------------------------------------------------
    def slay_primary(self) -> str:
        st = self.status()
        pid = primary_pid_of(st)
        if pid is None:
            raise TargetError("no primary pid in a fresh status read; nothing killed")
        if self.pgid is None or os.getpgid(pid) != self.pgid:
            raise TargetError(f"pid {pid} is not part of this mock stack; refusing to kill it")
        os.kill(pid, signal.SIGKILL)
        return f"kill -9 {pid} (primary pid from fresh status; mock stand-in for QNX)"

    def chaos(self, seconds: float) -> str:
        secs = int(seconds)
        if not 1 <= secs <= 60:
            raise ValueError("chaos seconds must be 1..60")
        p = self._spawn("chaos", ["chaos_hog", "4", "10", str(secs)])
        time.sleep(0.3)
        self.chaos_on = True
        self.chaos_until = time.monotonic() + secs
        try:
            out = (self.mock_dir / "chaos.log").read_text().splitlines()[-6:]
        except OSError:
            out = []
        return f"chaos_hog pid {p.pid} for {secs} s (mock):\n" + "\n".join(out)

    def chaos_stop(self) -> str:
        n = 0
        for p in self._procs:
            if Path(p.args[0]).name == "chaos_hog" and p.poll() is None:
                p.kill()
                n += 1
        self.chaos_on = False
        return f"chaos_hog stopped ({n} process(es))"

    def _dev_write(self, name: str, text: str) -> None:
        path = self.dev_dir / name
        try:
            if path.is_fifo():
                fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
                try:
                    os.write(fd, (text + "\n").encode())
                finally:
                    os.close(fd)
            else:
                path.write_text(text + "\n")
        except OSError as exc:
            raise TargetError(f"mock /dev/aegis/{name} write failed", str(exc)) from exc

    def estop_latch(self) -> str:
        self._dev_write("estop", "1")
        self.estop_on = True
        return "estop <- 1"

    def estop_reset(self, step: str) -> str:
        if step not in ("RESET", "ENABLE"):
            raise ValueError("step must be RESET or ENABLE")
        if self.generation == "v2":
            self._dev_write("estop_reset", step)
            return f"estop_reset <- {step}"
        # v1 mock has no estop_reset node: the two-step rule is enforced here (dashboard side only).
        if step == "RESET":
            self._reset_armed_until = time.monotonic() + 10.0
            return "RESET armed for 10 s (v1 mock: two-step enforced by the dashboard, not the target)"
        if time.monotonic() > self._reset_armed_until:
            raise TargetError("ENABLE refused: RESET was not armed within the last 10 s")
        self._reset_armed_until = 0.0
        self._dev_write("estop", "0")
        self.estop_on = False
        return "estop <- 0 (v1 mock release after RESET+ENABLE)"

    def set_estop(self, on: bool) -> str:
        self._dev_write("estop", "1" if on else "0")
        self.estop_on = on
        return f"estop <- {1 if on else 0}"

    def command(self, cmd: str, arg=None) -> str:
        line = build_cmd(cmd, arg)
        if self.generation == "v1" and cmd not in ("RESPAWN", "RESET_COUNTERS"):
            raise TargetError(f"{cmd} is not supported by the v1 mock target")
        self._dev_write("cmd", line)
        return f"OK {line}"

    def info(self) -> dict:
        d = super().info()
        d.update(udp=f"127.0.0.1:{self.udp_port}", generation=self.generation)
        return d


def make_target(kind: str, **kw) -> BaseTarget:
    if kind == "qnx":
        allowed = ("host", "port", "user", "key", "bin_dir", "known_hosts", "udp_addr", "ssh_bin")
        return QnxSshTarget(**{k: v for k, v in kw.items() if k in allowed})
    if kind == "mock":
        allowed = ("bin_dir", "mock_dir", "holdover_ms", "key_dir", "robot", "udp_port")
        return MockLocalTarget(**{k: v for k, v in kw.items() if k in allowed})
    raise ValueError(kind)
