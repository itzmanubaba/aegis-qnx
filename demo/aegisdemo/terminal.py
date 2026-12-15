"""Read-only target commands shown in the director's terminal pane.

Every command's full raw output is kept in the take's transcript (DEMO2-03); the pane may show a
shortened view, but the transcript keeps exactly what came back. Host-side API actions are shown
with a ``dashboard>`` prompt in a different colour, never with the guest's ``#`` prompt.

* ``QnxTerminal`` runs over the dashboard's ssh target (integrator only; read-only commands).
* ``MockTerminal`` reads the Linux mock's files and runs ``ps`` on the host: labelled NOT QNX.
"""
from __future__ import annotations

import json
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

STATUS_FIELDS = ("platform", "state", "active_role", "ticks", "primary_pid", "shadow_pid", "shadow_active",
                 "clamp_events", "watchdog_events", "failover_count", "respawn_count", "crc_rejects",
                 "lockstep_checks", "lockstep_mismatch", "limit_violations")


@dataclass
class CmdResult:
    cmd: str
    output: str
    ok: bool
    t_start: float
    t_end: float
    prompt: str          # "#" guest shell, "$" host shell (mock), "dashboard>" API

    def to_json(self) -> dict:
        return {"cmd": self.cmd, "output": self.output, "ok": self.ok, "prompt": self.prompt,
                "t_start": round(self.t_start, 3), "t_end": round(self.t_end, 3)}


def status_subset(raw: str) -> str:
    try:
        s = json.loads(raw)
    except ValueError:
        return raw
    lines = [f'  "{k}": {json.dumps(s[k])},' for k in STATUS_FIELDS if k in s]
    return "{\n" + "\n".join(lines) + "\n  ... }"


class QnxTerminal:
    title = "root@qnx (ssh, read-only commands)"
    prompt = "#"

    def __init__(self, target, clock: Callable[[], float]) -> None:
        self.target, self.clock = target, clock

    def run(self, cmd: str) -> CmdResult:
        t0 = self.clock()
        try:
            out, ok = self.target.run(cmd, timeout=30, retries=0), True
        except Exception as exc:  # shown and kept verbatim; the beat's gate decides what it means
            out, ok = f"ERROR {exc}", False
        return CmdResult(cmd, out, ok, t0, self.clock(), self.prompt)

    def intro(self) -> list[str]:
        return ["uname -a", "pidin -F '%a %b %N %p %J %H' | grep -E 'aegis_resmgr|safety_supervisor|shadow_controller'"]

    def status_cmd(self) -> str:
        return "cat /dev/aegis/status"

    def slog_cmd(self) -> str:
        return "slog2info | grep -E 'PROMOTED|posix_spawn|HANDOVER|FENCE' | tail -n 6"

    def storm_cmd(self) -> str:
        return "pidin -F '%a %b %N %p %J' | grep chaos_hog"


class MockTerminal:
    title = "linux-mock (NOT QNX) — host shell, read-only"
    prompt = "$"

    def __init__(self, mock_dir: Path, clock: Callable[[], float]) -> None:
        self.mock_dir, self.clock = Path(mock_dir), clock

    def run(self, cmd: str) -> CmdResult:
        t0 = self.clock()
        r = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, timeout=20,
                           cwd=str(self.mock_dir))
        out = (r.stdout + r.stderr).rstrip()
        return CmdResult(cmd, out, r.returncode == 0, t0, self.clock(), self.prompt)

    def intro(self) -> list[str]:
        return ["uname -sr", "ps -eo pid,cls,rtprio,comm | grep -E 'mock_resmgr|safety_super|shadow_contr' | grep -v grep"]

    def status_cmd(self) -> str:
        return "cat dev/aegis/status"

    def slog_cmd(self) -> str:
        return "grep -E 'PROMOTED|posix_spawn|HANDOVER|FENCE' slog2.log | tail -n 6"

    def storm_cmd(self) -> str:
        return "ps -eLo pid,cls,rtprio,comm | grep chaos_hog | grep -v grep | head -n 5"


def wait_until(pred, timeout: float, step: float = 0.05) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(step)
    return False
