"""Launch the REAL v1 shield binaries (Linux mock build of qnx_target/src: safety_supervisor, shadow_controller,
mock_resmgr) for the moonshot runs. LINUX MOCK TARGET — NOT QNX.

Differences from host_sim/target.py MockLocalTarget (ui-back's code, not modified):
- every process is started in ONE process group we own; teardown is os.killpg(pgid) — never `pkill -f <name>`
  (another stream's pkill by name was observed killing unrelated gcc runs whose argv contained the name);
- private mock dir and a moonshot port (8190–8199 range, contract §6.2);
- the primary pid for `slay` is read from a fresh status read, then `kill -9 <pid>`.
v1 uses the fixed shm name /aegis_state: callers MUST hold `flock /tmp/aegis-net.lock` (the server and campaign
take it themselves via moonshot.v1.stack.net_lock()).
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LABEL = "LINUX MOCK TARGET — NOT QNX"


def _flock_blocking(fd: int, timeout: float, path: str) -> None:
    """Blocking LOCK_EX (queues with the other `flock` waiters; a LOCK_NB poll loses every race to them)."""
    if threading.current_thread() is not threading.main_thread():
        t0 = time.time()
        while True:                       # no SIGALRM off the main thread: fall back to polling
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                if time.time() - t0 > timeout:
                    raise TimeoutError(f"could not take {path} in {timeout:.0f} s") from None
                time.sleep(0.02)

    def _alarm(signum, frame):
        raise TimeoutError(f"could not take {path} in {timeout:.0f} s")

    old = signal.signal(signal.SIGALRM, _alarm)
    signal.setitimer(signal.ITIMER_REAL, timeout)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


def _held_by_ancestor(path: str) -> bool:
    """True if one of our ancestors (e.g. `flock /tmp/aegis-net.lock pytest ...`) already holds `path`.

    flock locks belong to an open file description, so taking the lock again on a NEW fd would queue behind our
    own ancestor and deadlock until the timeout. Uses scripts/net_lock.py (the same check the conftest fixture uses).
    """
    import importlib.util
    spec = importlib.util.spec_from_file_location("_aegis_net_lock", ROOT / "scripts" / "net_lock.py")
    if spec is None or spec.loader is None:
        return False
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
        return bool(mod.held_by_ancestor(Path(path)))
    except Exception:
        return False


@contextlib.contextmanager
def net_lock(path: str = "/tmp/aegis-net.lock", timeout: float = 1800.0):
    if os.environ.get("AEGIS_NET_LOCK_HELD") == "1" or _held_by_ancestor(path):  # lock already held by our caller
        yield
        return
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        _flock_blocking(fd, timeout, path)
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


class StackError(RuntimeError):
    pass


class MockStack:
    kind = "mock"
    label = LABEL

    def __init__(self, port: int = 8193, holdover_ms: int = 3000, bin_dir: Path | None = None,
                 mock_dir: Path | None = None):
        self.bin_dir = Path(bin_dir or ROOT / "qnx_target" / "build" / "linux-mock")
        self.mock_dir = Path(mock_dir or tempfile.mkdtemp(prefix="aegis_moonshot_"))
        self.dev_dir = self.mock_dir / "dev" / "aegis"
        self.port = port
        self.holdover_ms = holdover_ms
        self.pgid: int | None = None
        self.env = dict(os.environ, AEGIS_MOCK_DIR=str(self.mock_dir), AEGIS_UDP_PORT=str(port))

    def _spawn(self, args: list[str], log: str) -> int:
        f = open(self.mock_dir / log, "ab")
        # one process group per stack (pgid = first child), in our session: a child cannot join a group that
        # lives in another session (EPERM), so no start_new_session here
        kw = {"process_group": self.pgid if self.pgid else 0}
        p = subprocess.Popen([str(self.bin_dir / args[0])] + args[1:], stdout=f, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, env=self.env, **kw)
        f.close()
        if self.pgid is None:
            self.pgid = p.pid
        return p.pid

    def start(self) -> None:
        try:
            self._start()
        except BaseException:
            self.stop()
            raise

    def _start(self) -> None:
        for b in ("mock_resmgr", "safety_supervisor", "shadow_controller"):
            if not (self.bin_dir / b).exists():
                raise StackError(f"{self.bin_dir / b} missing: run 'make -C qnx_target host'")
        self.mock_dir.mkdir(parents=True, exist_ok=True)
        (self.mock_dir / "slog2.log").write_text("")
        self._spawn(["mock_resmgr", "-r"], "resmgr.log")
        self._wait(lambda: (self.dev_dir / "status").exists(), "mock_resmgr status")
        self._spawn(["safety_supervisor", "-c", "0x1"], "primary.log")
        time.sleep(0.3)
        self._spawn(["shadow_controller", "-H", str(self.holdover_ms), "-c", "0x2", "--", "-c", "0x1"], "shadow.log")
        self._wait(lambda: self.status().get("shadow_alive"), "shadow armed")

    def _wait(self, pred, what: str, timeout: float = 6.0) -> None:
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                if pred():
                    return
            except (OSError, ValueError):
                pass
            time.sleep(0.05)
        raise StackError(f"timeout waiting for {what}")

    def status(self) -> dict:
        return json.loads((self.dev_dir / "status").read_text())

    def slog(self) -> list[str]:
        try:
            return (self.mock_dir / "slog2.log").read_text().splitlines()
        except OSError:
            return []

    def slay_primary(self) -> dict:
        """kill -9 of the primary pid read from a fresh status (never by name)."""
        st = self.status()
        pid = int(st.get("primary_pid") or 0)
        if pid <= 0:
            raise StackError("status has no primary_pid")
        os.kill(pid, signal.SIGKILL)
        return {"killed_pid": pid, "wall_ns": time.time_ns()}

    def stop(self) -> None:
        if self.pgid:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.pgid, signal.SIGKILL)
            self.pgid = None
            time.sleep(0.1)

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()
