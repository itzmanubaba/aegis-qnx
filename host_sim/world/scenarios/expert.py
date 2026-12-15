"""
SCRIPTED REFERENCE POLICY (hand-written) for the World -- NOT a neural network.

Consumes only the aegis.obs.v1 vector (contract §3.8), exactly what a served policy gets:
    tau = bias(q, dq) + M(q) (Kp e + Kd de) + Kj e + Kjd de        (e = q_ref - q)
The computed-torque term alone gives the light wrist joints almost no stiffness against joint friction, so
a fixed joint-space PD (Kj, Kjd; design values) is added. Output is clipped to the drive rating.

Scripted faults for in-process runs (the served equivalents live in brain-serve):
    rogue(direction, frac)  frac * tau_max saturating torque: into_patient (J^T of the probe normal),
                            toward_limit (each joint toward its nearer limit), toward_face (J^T toward the head)
    nan                     non-finite output
"""
from __future__ import annotations

import math

import numpy as np

KP, KD = 100.0, 20.0
KJ = np.array([60.0, 60.0, 60.0, 60.0, 20.0, 20.0, 20.0])
KJD = np.array([6.0, 6.0, 6.0, 6.0, 1.5, 1.5, 1.5])
LABEL = "SCRIPTED REFERENCE POLICY (hand-written)"


class ScriptedPolicy:
    def __init__(self, kin, head_b=None) -> None:
        self.kin = kin
        self.n = kin.n
        p = kin.spec.params
        self.tau_max = np.array(p["tau_max"], float)
        self.q_min, self.q_max = np.array(p["q_min"], float), np.array(p["q_max"], float)
        self.kj = KJ[:self.n] if self.n == 7 else np.full(self.n, 0.0)
        self.kjd = KJD[:self.n] if self.n == 7 else np.full(self.n, 0.0)
        self.head_b = None if head_b is None else np.asarray(head_b, float)
        self.rogue: dict | None = None
        self.nan_until = -1.0

    def set_rogue(self, t: float, duration_s: float, direction: str = "into_patient", frac: float = 1.0) -> None:
        self.rogue = {"t1": t + duration_s, "direction": direction, "frac": frac}

    def rogue_active(self, t: float) -> bool:
        return self.rogue is not None and t < self.rogue["t1"]

    def __call__(self, obs: np.ndarray, t: float = 0.0) -> np.ndarray:
        n = self.n
        q, dq = obs[0:n].astype(float), obs[n:2 * n].astype(float)
        q_ref, dq_ref = obs[2 * n:3 * n].astype(float), obs[3 * n:4 * n].astype(float)
        if t < self.nan_until:
            return np.full(n, math.nan)
        if self.rogue_active(t):
            return self._rogue(q)
        e, de = q_ref - q, dq_ref - dq
        if n == 2:
            # planar2: the v1 PD law with the barrier's gravity constants (host_sim/policy.pd_policy gains)
            import aegis_params as P
            g0 = P.GRAVITY[0] * math.sin(q[0])
            g1 = P.GRAVITY[1] * math.sin(q[0] + q[1])
            return np.array([40.0 * e[0] + 6.0 * de[0] + g0, 25.0 * e[1] + 3.0 * de[1] + g1])
        M = self.kin.mass(q)
        b = self.kin.bias(q, dq)
        tau = b + M @ (KP * e + KD * de) + self.kj * e + self.kjd * de
        return np.clip(tau, -self.tau_max, self.tau_max)

    def _rogue(self, q) -> np.ndarray:
        r = self.rogue
        frac = r["frac"]
        if r["direction"] == "toward_limit" or self.n == 2:
            to_hi = (self.q_max - q) < (q - self.q_min)
            return frac * self.tau_max * np.where(to_hi, 1.0, -1.0)
        J = self.kin.jac_tool(q)[:3]
        if r["direction"] == "toward_face" and self.head_b is not None:
            v = self.head_b - self.kin.fk_tool(q)[0]
            v /= max(np.linalg.norm(v), 1e-6)
        else:
            v = np.array([0.0, 0.0, -1.0])     # down, into the patient (base z is world z for the yawed mount)
        g = J.T @ v
        s = np.sign(g)
        s[np.abs(g) < 1e-3 * np.max(np.abs(g))] = 0.0
        return frac * self.tau_max * s
