"""Take engine: take clock, director wrapper, 60 Hz telemetry sampler, timeline and transcript.

The engine never decides what a beat proved; it records what was observed (with the take clock
and the server's own sim time) and hands before/after counters to the storyboard's gates.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .clients import Action
from .terminal import CmdResult, status_subset


class Director:
    """Thin wrapper over window.director in demo/director.html. No-op when there is no page."""

    def __init__(self, page=None) -> None:
        self.page = page
        self.calls: list[tuple[str, list]] = []

    def __call__(self, fn: str, *args) -> None:
        self.calls.append((fn, list(args)))
        if self.page is not None:
            self.page.evaluate("([f, a]) => window.director[f](...a)", [fn, list(args)])

    def query(self, js: str) -> Any:
        return self.page.evaluate(js) if self.page is not None else None

    def wait(self, seconds: float) -> None:
        if seconds <= 0:
            return
        if self.page is not None:
            self.page.wait_for_timeout(int(seconds * 1000))
        else:
            time.sleep(seconds)


class Sampler(threading.Thread):
    """Polls /api/state at ~60 Hz on its own client. Writes every sample; the main thread only reads
    `latest`. Also produces a render_native-compatible trajectory (v1) for the native replay."""

    def __init__(self, client, clock: Callable[[], float], out_dir: Path, hz: float = 60.0) -> None:
        super().__init__(name="demo-sampler", daemon=True)
        self.client, self.clock, self.period = client, clock, 1.0 / hz
        self.out_dir = out_dir
        self.stop_evt = threading.Event()
        self.latest: dict | None = None
        self.latest_raw: dict | None = None
        self.samples = 0
        self.errors = 0
        self.edges: list[dict] = []          # role/state transitions as seen by the sampler
        self.fallback_events: list[dict] = []
        self._tel = open(out_dir / "telemetry.jsonl", "w")
        self._traj = open(out_dir / "trajectory.jsonl", "w")
        self.lock = threading.Lock()

    def run(self) -> None:
        prev = None
        nxt = time.monotonic()
        while not self.stop_evt.is_set():
            try:
                raw = self.client.state()
                c = self.client.counters(raw)
            except Exception:  # dashboard busy: counted, never hidden
                self.errors += 1
                self.stop_evt.wait(0.05)
                continue
            t = round(self.clock(), 3)
            c["take_t"] = t
            with self.lock:
                self.latest, self.latest_raw = c, raw
                self.samples += 1
            self._tel.write(json.dumps({k: v for k, v in c.items() if k not in ("states_seen", "roles_seen")},
                                       separators=(",", ":"), allow_nan=False) + "\n")
            if "qnx" in raw and "raw" in raw:          # v1 snapshot -> render_native trajectory frame
                fr = {"t": raw["t"], "take_t": t, "state": raw["state"], "role": raw["role"],
                      "link_ok": raw["link_ok"], "rogue": raw["rogue"], "freeze": raw["freeze"],
                      "margin_pct": raw["margin_pct"], "tau_ai": raw["tau_ai"], "qnx_q": raw["qnx"]["q"],
                      "qnx_tau": raw["qnx"]["tau"], "qnx_violated": raw["qnx"]["violated"],
                      "raw_q": raw["raw"]["q"], "raw_violated": raw["raw"]["violated"],
                      "fallback_ticks": raw["metrics"]["drive_fallback_ticks"]}
                self._traj.write(json.dumps(fr, separators=(",", ":")) + "\n")
            if prev is not None:
                for key in ("role", "state"):
                    if c.get(key) != prev.get(key):
                        self.edges.append({"take_t": t, "sim_t": c.get("sim_t"), "key": key,
                                           "from": prev.get(key), "to": c.get(key), "rogue": c.get("rogue"),
                                           "freeze": c.get("freeze")})
                if c.get("drive_fallback_ticks", 0) != prev.get("drive_fallback_ticks", 0):
                    self.fallback_events.append({"take_t": t, "sim_t": c.get("sim_t"),
                                                 "drive_fallback_ticks": c.get("drive_fallback_ticks")})
            prev = c
            nxt += self.period
            delay = nxt - time.monotonic()
            if delay > 0:
                self.stop_evt.wait(delay)
            else:
                nxt = time.monotonic()

    def stop(self) -> None:
        self.stop_evt.set()
        self.join(timeout=3)
        self._tel.close()
        self._traj.close()


@dataclass
class Take:
    client: Any
    director: Director
    terminal: Any
    out_dir: Path
    pace: str = "film"                  # "film" holds each beat to its storyboard time; "fast" does not
    t0: float = field(default_factory=time.monotonic)
    timeline: list = field(default_factory=list)
    transcript: list = field(default_factory=list)
    actions: list = field(default_factory=list)
    sampler: Sampler | None = None

    # ------------------------------------------------------------------ clock
    def t(self) -> float:
        return time.monotonic() - self.t0

    def note(self, kind: str, **kw) -> dict:
        e = {"take_t": round(self.t(), 3), "kind": kind, **kw}
        self.timeline.append(e)
        return e

    def counters(self) -> dict:
        """A fresh read (not the sampler's) so before/after deltas are exact at the call."""
        return self.client.counters(self.client.state())

    def live(self) -> None:
        if self.sampler is None or self.sampler.latest is None:
            return
        with self.sampler.lock:
            c = dict(self.sampler.latest)
        faults = []
        if c.get("rogue"):
            faults.append("rogue_torque")
        if c.get("freeze"):
            faults.append("policy_freeze")
        faults += [f for f in c.get("faults_active") or [] if f not in faults]
        self.director("live", {
            "state": c.get("state"), "role": c.get("role"), "primary_pid": c.get("t_primary_pid"),
            "shadow_pid": c.get("t_shadow_pid"), "failovers": c.get("t_failover_count"),
            "raw_viol": c.get("raw_violation_steps"), "prot_viol": c.get("qnx_violation_steps"),
            "crc": c.get("t_crc_rejects"), "sim_t": c.get("sim_t"), "take_t": round(self.t(), 1)})
        self.director("injected", faults)

    def idle(self, seconds: float) -> None:
        end = time.monotonic() + max(0.0, seconds)
        while True:
            self.live()
            left = end - time.monotonic()
            if left <= 0:
                return
            self.director.wait(min(0.1, left))

    def at(self, t: float) -> None:
        """Hold until t seconds into the take (film pace only)."""
        if self.pace == "film":
            self.idle(t - self.t())
        else:
            self.live()

    def wait_for(self, what: str, pred: Callable[[dict], bool], timeout: float = 30.0) -> dict | None:
        start = self.t()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            c = self.counters()
            if pred(c):
                self.note("observed", what=what, waited_s=round(self.t() - start, 3), sim_t=c.get("sim_t"))
                return c
            self.idle(0.05)
        self.note("timeout", what=what, waited_s=round(self.t() - start, 3))
        return None

    # ------------------------------------------------------------------ actions
    def act(self, fn: Callable[[], Action], label: str) -> Action:
        self.director("cmd", label, "api")
        a = fn()
        a.t_dispatch -= self.t0
        a.t_response -= self.t0
        self.actions.append(a.to_json())
        self.note("action", action=a.name, ok=a.ok, t_dispatch=round(a.t_dispatch, 3),
                  server_sim_t=a.server_sim_t)
        msg = a.body.get("output") or a.body.get("error") or ("ok" if a.ok else f"HTTP {a.body.get('http_status')}")
        self.director("out", str(msg), "out" if a.ok else "crit")
        return a

    def sh(self, cmd: str, show: Callable[[str], str] | None = None) -> CmdResult:
        self.director("cmd", cmd, self.terminal.prompt)
        r = self.terminal.run(cmd)
        r.t_start -= self.t0
        r.t_end -= self.t0
        self.transcript.append(r.to_json())
        self.director("out", show(r.output) if show else r.output, "out" if r.ok else "crit")
        return r

    def status(self) -> CmdResult:
        return self.sh(self.terminal.status_cmd(), status_subset)
