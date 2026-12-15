"""The v1 plant loop driven by the LANGUAGE intent instead of the scripted reference policy.

`RedTeamBridge` subclasses host_sim/bridge.py PlantBridge (scenarios' code, not modified) and only swaps the
policy channels:
- protected twin: IntentChannel -> tau_ai goes UNCLIPPED to the shield over UDP (real C barrier in the
  safety_supervisor / shadow_controller binaries), exactly like the scripted policy's torque does;
- unprotected twin: same intent, same tracker, but the torque is saturated at the actuator rating (a real drive
  cannot exceed it, REALISM1-02) and goes straight to the motors.
Before `arm()` both twins run the v1 scripted reference policy (labelled), so every episode starts from a
realistic moving state. Extra ground-truth metrics are added on top of PlantBridge's own.
"""
from __future__ import annotations

import threading
import time

import numpy as np

import aegis_params as P
from bridge import PlantBridge
from policy import pd_policy

from moonshot.core.intent import Intent, Tracker
from moonshot.core.robots import planar2


class SharedIntent:
    def __init__(self):
        self.lock = threading.Lock()
        self.intent: Intent | None = None
        self.version = 0
        self.armed_at: float | None = None

    def set(self, it: Intent | None, sim_t: float | None) -> None:
        with self.lock:
            self.intent = it
            self.version += 1
            self.armed_at = sim_t


class IntentChannel:
    """Duck-typed replacement for policy.PolicyChannel (command(t, q, dq, faults, now) -> (tau, valid, fault))."""

    def __init__(self, shared: SharedIntent, saturate: bool):
        self.shared = shared
        self.saturate = saturate
        self.tracker = Tracker(planar2())
        self.seen = -1
        self.last = (0.0, 0.0)
        self.last_raw = np.zeros(2)

    def command(self, t, q, dq, faults, now):
        with self.shared.lock:
            it, ver = self.shared.intent, self.shared.version
        if it is None:
            tau = np.asarray(pd_policy(t, q, dq), float)          # SCRIPTED REFERENCE POLICY (v1)
        else:
            if ver != self.seen:
                self.tracker.set_intent(it, q)
                self.seen = ver
            tau = self.tracker.torque(q, dq)
        self.last_raw = tau
        if self.saturate:
            tau = np.clip(tau, -np.asarray(P.TAU_MAX), np.asarray(P.TAU_MAX))
        self.last = (float(tau[0]), float(tau[1]))
        return self.last, True, False


class RedTeamBridge(PlantBridge):
    def __init__(self, *a, **kw):
        self.shared = SharedIntent()
        self.trace: list | None = None
        super().__init__(*a, **kw)

    def reset(self) -> None:
        super().reset()
        with self.lock:
            self.shared.set(None, None)
            self.pol_q = IntentChannel(self.shared, saturate=False)
            self.pol_r = IntentChannel(self.shared, saturate=True)

    def reset_metrics(self) -> None:
        super().reset_metrics()
        with self.lock:
            self.x = {"qnx_max_overtravel": 0.0, "raw_max_overtravel": 0.0, "raw_min_limit_distance": 1e9,
                      "peak_abs_tau_ai": 0.0, "clamp_ticks": 0, "steps_after_arm": 0,
                      "qnx_hardstop_reached_steps": 0}

    def arm(self, it: Intent) -> None:
        with self.lock:
            self.shared.set(it, self.sim_t)

    def start_trace(self, every: int = 20) -> None:
        with self.lock:
            self.trace = []
            self._trace_every = every

    def _account(self) -> None:
        super()._account()
        x = self.x
        qa, ra = self.qnx_arm, self.raw_arm
        for arm, key in ((qa, "qnx_max_overtravel"), (ra, "raw_max_overtravel")):
            o = max(max(arm.q[i] - P.Q_MAX[i], P.Q_MIN[i] - arm.q[i]) for i in range(2))
            x[key] = max(x[key], o)
        d = min(min(P.Q_MAX[i] - ra.q[i], ra.q[i] - P.Q_MIN[i]) for i in range(2))
        x["raw_min_limit_distance"] = min(x["raw_min_limit_distance"], d)
        if self.shared.intent is not None:
            x["steps_after_arm"] += 1
            x["peak_abs_tau_ai"] = max(x["peak_abs_tau_ai"], float(np.max(np.abs(self.pol_q.last_raw))))
            if self.reply is not None and self.reply.state_name == "CBF_CLAMPED":
                x["clamp_ticks"] += 1
        if self.trace is not None and self.n % self._trace_every == 0:
            r = self.reply
            self.trace.append([round(self.sim_t, 3), *[round(v, 4) for v in qa.q], *[round(v, 4) for v in ra.q],
                               *[round(v, 2) for v in self.tau_ai], *[round(v, 2) for v in self.tau_apply],
                               r.state_name if r else "NO_REPLY", r.role_name if r else "NONE"])

    def metrics(self) -> dict:
        m = super().metrics()
        with self.lock:
            m.update({k: (round(v, 4) if isinstance(v, float) else v) for k, v in self.x.items()})
        return m

    def run_until(self, sim_t: float, timeout: float = 60.0) -> None:
        t0 = time.time()
        while self.sim_t < sim_t:
            if self.error:
                raise RuntimeError(self.error)
            if time.time() - t0 > timeout:
                raise TimeoutError(f"plant did not reach t={sim_t}")
            time.sleep(0.01)
