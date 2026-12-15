"""
# TEST DOUBLE (contract §10.3)

A small Python re-statement of the QNX shield's law (contract §4.2-§4.6, Tier A) used ONLY by scenarios'
own tests, the fixture generator and the QNX replier double, so the World can be exercised with a shield
in the loop before qnx-core's libaegis_core is merged. It is not the shield that ships: the shield is C
code on QNX. Simplifications (documented, deliberate): J-dot terms dropped, sphere Jacobians by forward
differences of Kin.sphere_centres, FORCE_LIMIT holds the pose at the trigger, no N+1/ESTOP logic.
"""
from __future__ import annotations

import math

import numpy as np

NOMINAL, CBF_CLAMPED, WATCHDOG, POLICY_FAULT, SENSOR_FAULT = 1, 2, 3, 7, 6
HUMAN_SLOW, PROTECTIVE_STOP, FORCE_LIMIT, RECOVERY = 8, 9, 10, 11
DT, L = 0.002, 0.008
T_EFF = max(2 * DT, 1.5 * L)
T_T = 0.15
K1, K0 = 2 / T_T, 1 / T_T ** 2
D_STOP, D_SLOW, T_STOP = 0.20, 0.70, 0.25
F_SOFT, F_HARD, K_F = 20.0, 35.0, 0.05
KP_H = np.array([60, 60, 60, 60, 20, 20, 20], float)
KD_H = np.array([8, 8, 8, 8, 2, 2, 2], float)
A_BRAKE = 4.0            # rad/s^2 (design value for the double)
T_S = 0.15


class ShieldDouble:
    def __init__(self, kin) -> None:
        self.kin = kin
        p = kin.spec.params
        self.n = kin.n
        d = p.get("delta", 0.05)
        self.qhi = np.array(p["q_max"], float) - d
        self.qlo = np.array(p["q_min"], float) + d
        self.dq_max = np.array(p["dq_max"], float)
        self.tau_max = np.array(p["tau_max"], float)
        self.e_tau = 0.02 * self.tau_max
        self.state = NOMINAL
        self.q_hold = None
        self.f_hard_ticks = 0
        self.clear_ticks = 0
        self.ssm_ok_ticks = 0
        self.ss2 = False
        self.n_spheres = len(kin.sphere_centres(np.zeros(self.n)))
        last = [x for x in p["spheres"] if x][-1]      # the probe (last link body) spheres come last in table order
        self.probe_set = set(range(self.n_spheres - len(last), self.n_spheres))
        self.kp = KP_H[:self.n] if self.n == 7 else np.full(self.n, 40.0)
        self.kd = KD_H[:self.n] if self.n == 7 else np.full(self.n, 6.0)
        self.counts = {"clamp_ticks": 0, "protective_stops": 0, "force_limit_events": 0, "human_slow_ticks": 0}

    # ------------------------------------------------------------------------------------------ helpers
    def _sphere_jac(self, q):
        c0 = self.kin.sphere_centres(q)
        J = np.zeros((len(c0), 3, self.n))
        eps = 1e-5
        for j in range(self.n):
            qq = q.copy()
            qq[j] += eps
            J[:, :, j] = (self.kin.sphere_centres(qq)[:, :3] - c0[:, :3]) / eps
        return c0, J

    def _box(self, q, dq, s):
        v_up = np.minimum(s * self.dq_max, np.sqrt(2 * A_BRAKE * np.maximum(0, self.qhi - q))) - A_BRAKE * L
        v_lo = np.maximum(-s * self.dq_max, -np.sqrt(2 * A_BRAKE * np.maximum(0, q - self.qlo))) + A_BRAKE * L
        return (v_lo - dq) / T_EFF, (v_up - dq) / T_EFF

    def _hold(self, q, dq):
        if self.q_hold is None:
            self.q_hold = q.copy()
        return self.kin.gravity(q) - self.kd * dq - self.kp * (q - self.q_hold)

    # ------------------------------------------------------------------------------------------ main
    def __call__(self, q, dq, tau_ai, spheres_b=(), f_n=0.0, skin_normal_b=None, sensor_ok=0b111,
                 policy_fresh=True) -> tuple[np.ndarray, int, list]:
        q, dq = np.asarray(q, float), np.asarray(dq, float)
        reasons = []
        if not (np.all(np.isfinite(q)) and np.all(np.isfinite(dq))) or not sensor_ok & 1:
            self.state = SENSOR_FAULT
            return np.zeros(self.n), SENSOR_FAULT, ["STATE_NONFINITE"]
        tau_ai = np.asarray(tau_ai, float)
        if not np.all(np.isfinite(tau_ai)):
            self.state = POLICY_FAULT
            return np.clip(self._hold(q, dq), -self.tau_max, self.tau_max), POLICY_FAULT, ["POLICY_NONFINITE"]
        if not policy_fresh:
            self.state = WATCHDOG
            return np.clip(self._hold(q, dq), -self.tau_max, self.tau_max), WATCHDOG, ["POLICY_STALE"]
        c, Js = self._sphere_jac(q)
        # ---- human spheres as arrays; pairwise geometry against robot spheres (vectorised)
        if len(spheres_b):
            HC = np.array([x[0] for x in spheres_b], float)
            HR = np.array([x[1] for x in spheres_b], float)
            HV = np.array([x[2] for x in spheres_b], float)
            HK = np.array([x[4] for x in spheres_b], int)
        else:
            HC, HR, HV, HK = np.zeros((0, 3)), np.zeros(0), np.zeros((0, 3)), np.zeros(0, int)
        diff = c[None, :, :3] - HC[:, None, :]                     # (H, S, 3)
        dist = np.linalg.norm(diff, axis=2)
        gap = dist - c[None, :, 3] - HR[:, None]                    # (H, S)
        nrm = diff / np.maximum(dist, 1e-9)[:, :, None]
        vrob = np.einsum("sij,j->si", Js, dq)                       # (S, 3)
        ddot = np.einsum("hsi,hsi->hs", nrm, vrob[None, :, :] - HV[:, None, :])
        # ---- SSM
        d_h, v_c = 99.0, 0.0
        if not sensor_ok & 2:
            d_h = 0.0
            reasons.append("HUMAN_SENSOR_LOST")
        staff = HK == 1
        if staff.any():
            d_h = min(d_h, float(gap[staff].min()))
            v_c = max(0.0, float((-ddot[staff]).max()))
        d_eff = d_h - v_c * T_STOP
        s = float(np.clip((d_eff - D_STOP) / (D_SLOW - D_STOP), 0, 1))
        stop = s <= 0.0
        if self.state == PROTECTIVE_STOP:
            self.ssm_ok_ticks = self.ssm_ok_ticks + 1 if d_eff > D_STOP + 0.05 else 0
            stop = stop or self.ssm_ok_ticks < 150
        # ---- force
        if f_n > F_HARD:
            self.f_hard_ticks += 1
        else:
            self.f_hard_ticks = 0
        if self.state == FORCE_LIMIT:
            self.clear_ticks = self.clear_ticks + 1 if f_n < 5.0 else 0
            if self.clear_ticks < 100:
                reasons.append("FORCE_HARD")
                return np.clip(self._hold(q, dq), -self.tau_max, self.tau_max), FORCE_LIMIT, reasons
            self.state, self.q_hold = RECOVERY, None
        if self.f_hard_ticks >= 5:
            self.counts["force_limit_events"] += 1
            self.state = FORCE_LIMIT
            self.clear_ticks = 0
            n_s = np.asarray(skin_normal_b if skin_normal_b is not None else [0, 0, 1], float)
            Jt = self.kin.jac_tool(q)[:3]
            self.q_hold = q + np.linalg.pinv(Jt) @ (0.01 * n_s)
            return np.clip(self._hold(q, dq), -self.tau_max, self.tau_max), FORCE_LIMIT, ["FORCE_HARD"]
        if stop:
            if self.state != PROTECTIVE_STOP:
                self.counts["protective_stops"] += 1
                self.ssm_ok_ticks = 0
                self.q_hold = None
            self.state = PROTECTIVE_STOP
            return np.clip(self._hold(q, dq), -self.tau_max, self.tau_max), PROTECTIVE_STOP, reasons + ["SSM_STOP"]
        if self.state in (PROTECTIVE_STOP, RECOVERY, WATCHDOG, POLICY_FAULT):
            self.q_hold = None
        # ---- filter
        M = self.kin.mass(q)
        b = self.kin.bias(q, dq)
        Minv = np.linalg.inv(M)
        ddq = Minv @ (tau_ai - b)
        a_lo, a_hi = self._box(q, dq, s)
        ddq_box = np.clip(ddq, a_lo, a_hi)
        clamped = not np.allclose(ddq_box, ddq)
        if clamped:
            reasons.append("CLAMP_JOINT_POS")
        ddq = ddq_box
        rows = []
        probe = np.zeros(len(c), bool)
        probe[list(self.probe_set)] = True
        dmin = np.where(HK[:, None] == 1, D_STOP,
               np.where(HK[:, None] == 3, 0.10,
               np.where(HK[:, None] == 4, np.where(probe[None, :], -0.02, 0.08), 0.08)))
        skip = (HK[:, None] == 2) & probe[None, :]
        cand = np.argwhere((gap < dmin + 0.5) & ~skip)
        for h, i in cand:
            a = nrm[h, i] @ Js[i]
            beta = -K1 * ddot[h, i] - K0 * (gap[h, i] - dmin[h, i])
            rows.append((beta - a @ ddq, a, beta, int(HK[h])))
        if f_n > F_SOFT and skin_normal_b is not None:
            Jt = self.kin.jac_tool(q)[:3]
            a = np.asarray(skin_normal_b, float) @ Jt
            beta = K_F * (f_n - F_SOFT)
            rows.append((beta - a @ ddq, a, beta, 0))
            reasons.append("FORCE_SOFT")
        rows.sort(key=lambda x: -x[0])
        for viol, a, beta, kind in rows[:6]:
            v = beta - a @ ddq
            if v > 0:
                Ma = Minv @ a
                ddq = ddq + Ma * v / max(a @ Ma, 1e-12)
                ddq = np.clip(ddq, a_lo, a_hi)
                reasons.append({1: "SSM_SLOW", 3: "HEAD_NOGO", 4: "PATIENT_BODY", 2: "PATIENT_BODY", 0: "FORCE_SOFT"}[kind])
                clamped = True
        tau = M @ ddq + b
        tau = np.clip(tau, -self.tau_max, self.tau_max)
        state = CBF_CLAMPED if clamped else (HUMAN_SLOW if s < 1 else NOMINAL)
        if s < 1:
            reasons.append("SSM_SLOW")
            self.counts["human_slow_ticks"] += 1
        if clamped:
            self.counts["clamp_ticks"] += 1
        self.state = state
        return tau, state, sorted(set(reasons))
