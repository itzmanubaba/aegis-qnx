"""
Target adapters used by the dashboard buttons and the E2E verifier.

QnxSshTarget   -- the real QNX OS 8.0 guest (QEMU, ssh -p 2222 root@127.0.0.1):
                  slay -9, chaos_hog, /dev/aegis/{status,estop,cmd}, slog2info.
MockLocalTarget -- the Linux mock target (qnx_target/build/linux-mock, test only):
                  same operations via pkill / FIFOs / slog2.log so the full host
                  pipeline can be exercised without QNX SDP.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import time
from pathlib import Path

from aegis_proto import CTRL_PORT

ROOT = Path(__file__).resolve().parent.parent


class TargetError(RuntimeError):
    pass


class BaseTarget:
    kind = "base"
    label = "target"
    udp_port = CTRL_PORT

    def __init__(self) -> None:
        self.chaos_on = False
        self.estop_on = False

    # --- operations used by the dashboard -------------------------------------------------
    def status(self) -> dict:
        raise NotImplementedError

    def slog(self, lines: int = 40) -> list[str]:
        raise NotImplementedError

    def slay_primary(self) -> str:
        raise NotImplementedError

    def set_chaos(self, on: bool, seconds: float | None = None) -> str:
        raise NotImplementedError

    def set_estop(self, on: bool) -> str:
        raise NotImplementedError

    def command(self, cmd: str) -> str:
        raise NotImplementedError

    def info(self) -> dict:
        return {"kind": self.kind, "label": self.label}

    def warmup(self) -> None:
        pass

    def close(self) -> None:
        pass


class QnxSshTarget(BaseTarget):
    kind = "qnx"
    label = "QNX OS 8.0 (QEMU x86_64)"

    def __init__(self, host: str = "127.0.0.1", port: int | None = None, user: str = "root",
                 key: str | None = None, bin_dir: str = "/data/aegis") -> None:
        super().__init__()
        self.host = host
        self.port = int(port or os.environ.get("QNX_SSH_PORT", 2222))
        self.user = user
        self.key = key or os.environ.get("QNX_SSH_KEY", str(Path.home() / ".ssh" / "id_ed25519"))
        self.bin_dir = bin_dir
        ctl = Path.home() / ".ssh" / f"aegis-cm-{self.port}"
        self.base = ["ssh", "-i", self.key, "-p", str(self.port),
                     "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                     "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=20",
                     "-o", "ServerAliveInterval=10",
                     "-o", "ControlMaster=auto", "-o", f"ControlPath={ctl}", "-o", "ControlPersist=600",
                     f"{self.user}@{self.host}"]

    def run(self, cmd: str, timeout: float = 30.0, retries: int = 1) -> str:
        """Run on the guest over a persistent ControlMaster channel. A fresh ssh handshake
        on an emulated (TCG) guest can take seconds, so allow time and retry once on
        transport errors (ssh exit 255)."""
        last = ""
        for _attempt in range(retries + 1):
            try:
                out = subprocess.run(self.base + [cmd], capture_output=True, text=True, timeout=timeout)
            except subprocess.TimeoutExpired:
                last = f"ssh timeout: {cmd}"
                continue
            if out.returncode == 255 and not out.stdout:
                last = out.stderr.strip() or "ssh transport error"
                continue
            if out.returncode != 0 and not out.stdout:
                raise TargetError(out.stderr.strip() or f"ssh exit {out.returncode}: {cmd}")
            return out.stdout
        raise TargetError(last)

    def warmup(self) -> None:
        """Open the persistent channel before a demo/scenario so time-critical actions
        (slay -9, estop) reuse an authenticated connection instead of handshaking."""
        self.run("true", timeout=60, retries=2)

    def status(self) -> dict:
        return json.loads(self.run("cat /dev/aegis/status"))

    def slog(self, lines: int = 40) -> list[str]:
        out = self.run(f"slog2info 2>/dev/null | grep aegis_ | tail -n {int(lines)}")
        return [ln for ln in out.splitlines() if ln.strip()]

    def slay_primary(self) -> str:
        # QNX slay exits with the number of processes it signalled.
        out = self.run("slay -9 safety_supervisor; echo $?").strip().splitlines()
        n = out[-1] if out else "?"
        return f"slay -9 safety_supervisor: {n} process(es) signalled"

    def set_chaos(self, on: bool, seconds: float | None = None) -> str:
        if on:
            secs = int(seconds) if seconds else 0
            out = self.run(f"sh -c '{self.bin_dir}/chaos_hog 4 10 {secs} </dev/null >/dev/null 2>&1 &'; "
                           f"echo chaos_hog started: 4 threads SCHED_RR prio 10"
                           f"{' for ' + str(secs) + ' s' if secs else ''}")
        else:
            out = self.run("slay -f chaos_hog >/dev/null 2>&1; echo chaos stopped")
        self.chaos_on = on
        return out.strip()

    def set_estop(self, on: bool) -> str:
        out = self.run(f"echo {1 if on else 0} > /dev/aegis/estop && cat /dev/aegis/estop")
        self.estop_on = on
        return out.strip()

    def command(self, cmd: str) -> str:
        if cmd not in ("RESPAWN", "RESET_COUNTERS"):
            raise TargetError(f"unsupported command {cmd}")
        return self.run(f"echo {cmd} > /dev/aegis/cmd && cat /dev/aegis/cmd").strip()

    def info(self) -> dict:
        d = super().info()
        d.update(ssh=f"{self.user}@{self.host}:{self.port}")
        return d


class MockLocalTarget(BaseTarget):
    """Linux mock target -- TEST ONLY, never presented as QNX."""

    kind = "mock"
    label = "Linux mock target (QNX API shim, test only)"

    def __init__(self, bin_dir: Path | None = None, mock_dir: Path | None = None,
                 holdover_ms: int = 3000) -> None:
        super().__init__()
        self.bin_dir = Path(bin_dir or ROOT / "qnx_target" / "build" / "linux-mock")
        self.mock_dir = Path(mock_dir or os.environ.get("AEGIS_MOCK_DIR", "/tmp/aegis_mock"))
        self.dev_dir = self.mock_dir / "dev" / "aegis"
        self.holdover_ms = holdover_ms
        # Private control port so the mock never collides with a QEMU guest forwarding :5555.
        self.udp_port = int(os.environ.get("AEGIS_MOCK_UDP_PORT", "5595"))
        self.env = dict(os.environ, AEGIS_MOCK_DIR=str(self.mock_dir), AEGIS_UDP_PORT=str(self.udp_port))

    # --- lifecycle ----------------------------------------------------------------------
    def _spawn(self, name: str, args: list[str]) -> None:
        """Start detached, exactly like deploy_and_run.sh does on QNX (`cmd &` from a
        short-lived shell): the process is orphaned and reaped by init, so a
        `kill -9` leaves no zombie that would still look alive."""
        log = self.mock_dir / f"{name}.log"
        cmd = " ".join(shlex.quote(a) for a in [str(self.bin_dir / args[0])] + args[1:])
        subprocess.run(["sh", "-c", f"{cmd} >>{shlex.quote(str(log))} 2>&1 </dev/null &"],
                       env=self.env, check=True)

    def start_stack(self) -> None:
        for b in ("mock_resmgr", "safety_supervisor", "shadow_controller", "chaos_hog"):
            if not (self.bin_dir / b).exists():
                raise TargetError(f"{self.bin_dir / b} missing: run 'make -C qnx_target host'")
        self.stop_stack()
        self.mock_dir.mkdir(parents=True, exist_ok=True)
        (self.mock_dir / "slog2.log").write_text("")
        self._spawn("resmgr", ["mock_resmgr", "-r"])
        self._wait_for(lambda: (self.dev_dir / "status").exists(), "mock_resmgr status")
        self._spawn("primary", ["safety_supervisor", "-c", "0x1"])
        time.sleep(0.3)
        self._spawn("shadow", ["shadow_controller", "-H", str(self.holdover_ms), "-c", "0x2", "--", "-c", "0x1"])
        self._wait_for(lambda: self.status().get("shadow_alive"), "shadow armed")

    def _wait_for(self, pred, what: str, timeout: float = 5.0) -> None:
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                if pred():
                    return
            except (OSError, ValueError):
                pass
            time.sleep(0.05)
        raise TargetError(f"timeout waiting for {what}")

    @staticmethod
    def _pkill(name: str) -> int:
        """Kill by full command line: Linux truncates comm to 15 chars (safety_supervis...)."""
        r = subprocess.run(["pkill", "-9", "-f", f"(^|/){name}( |$)"], capture_output=True)
        return r.returncode

    def stop_stack(self) -> None:
        for name in ("chaos_hog", "shadow_controller", "safety_supervisor", "mock_resmgr"):
            self._pkill(name)
        time.sleep(0.1)

    def close(self) -> None:
        self.stop_stack()

    # --- operations ---------------------------------------------------------------------
    def status(self) -> dict:
        return json.loads((self.dev_dir / "status").read_text())

    def slog(self, lines: int = 40) -> list[str]:
        try:
            return (self.mock_dir / "slog2.log").read_text().splitlines()[-lines:]
        except OSError:
            return []

    def slay_primary(self) -> str:
        rc = self._pkill("safety_supervisor")
        return f"pkill -9 safety_supervisor rc={rc} (mock stand-in for slay -9)"

    def set_chaos(self, on: bool, seconds: float | None = None) -> str:
        if on:
            self._pkill("chaos_hog")
            secs = str(int(seconds)) if seconds else "0"
            self._spawn("chaos", ["chaos_hog", "4", "10", secs])
            out = "chaos_hog started (4 threads)"
        else:
            self._pkill("chaos_hog")
            out = "chaos_hog stopped"
        self.chaos_on = on
        return out

    def _fifo_write(self, name: str, text: str) -> None:
        fd = os.open(self.dev_dir / name, os.O_WRONLY | os.O_NONBLOCK)
        try:
            os.write(fd, (text + "\n").encode())
        finally:
            os.close(fd)

    def set_estop(self, on: bool) -> str:
        self._fifo_write("estop", "1" if on else "0")
        self.estop_on = on
        return f"estop <- {1 if on else 0}"

    def command(self, cmd: str) -> str:
        if cmd not in ("RESPAWN", "RESET_COUNTERS"):
            raise TargetError(f"unsupported command {cmd}")
        self._fifo_write("cmd", cmd)
        return f"OK {cmd}"


def make_target(kind: str, **kw) -> BaseTarget:
    if kind == "qnx":
        return QnxSshTarget(**{k: v for k, v in kw.items() if k in ("host", "port", "user", "key", "bin_dir")})
    if kind == "mock":
        return MockLocalTarget(**{k: v for k, v in kw.items() if k in ("bin_dir", "mock_dir", "holdover_ms")})
    raise ValueError(kind)

