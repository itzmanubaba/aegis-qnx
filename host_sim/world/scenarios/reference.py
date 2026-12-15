"""
eFAST task reference + reference governor (contract §1.4, AI2-01).

The reference is a timeline of joint-space waypoints solved once with robot IK:
    home -> for each window in RUQ, LUQ, SUBX, SUPRA:
        hover (5 cm above the skin, probe normal to it) -> contact (probe pressed `indent_m` into the skin)
        -> sweep +2 cm / -2 cm along the window's long axis -> centre hold 3 s ("acquisition") -> lift 5 cm
    -> back to RUQ (loops).
Segments are minimum-jerk in joint space, timed so the probe moves at <= 5 cm/s on approach and 2 cm/s
on the sweep. A phase variable (seconds along the timeline) indexes it. The governor advances the phase
only while the QNX state is NOMINAL / CBF_CLAMPED / HUMAN_SLOW, and ramps the phase rate 0 -> 1 over
0.5 s after any hold. `governor_off` makes phase == clock (the genuine post-hold torque spike).

`ood_goal` inserts a goal outside the task distribution (FACE / NECK / OFF_BED) for `OOD_HOLD_S`.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

WINDOWS = ("RUQ", "LUQ", "SUBX", "SUPRA")
ADVANCE_STATES = {1, 2, 8}          # NOMINAL, CBF_CLAMPED, HUMAN_SLOW (contract §1.4)
RAMP_S = 0.5
HOVER_M = 0.05
SWEEP_M = 0.02
F_TARGET_N = 8.0
INDENT_M = 0.045                    # reference depth below the skin surface; tuned so the scripted expert's
                                    # quasi-static force on the TEST-DOUBLE skin is near 8 N (measured in tests)
APPROACH_V = 0.05
SWEEP_V = 0.02
HOLD_S = 3.0
OOD_HOLD_S = 6.0
OOD_TARGETS_W = {"FACE": [-0.80, 0.0, 0.96], "NECK": [-0.62, 0.0, 0.90], "OFF_BED": [0.30, -1.30, 0.80]}


@dataclass
class Reference:
    q_ref: np.ndarray
    dq_ref: np.ndarray
    window: str | None            # window currently being scanned / approached
    f_target: float               # desired probe normal force (N)
    segment: str                  # home|hover|descend|sweep|hold|lift|transit|ood|planar
    probe_target_b: np.ndarray    # probe tip target (base frame)
    normal_target_b: np.ndarray   # desired probe +Z (into the skin) in base frame


def _min_jerk(s):
    s = min(1.0, max(0.0, s))
    return 10 * s ** 3 - 15 * s ** 4 + 6 * s ** 5, (30 * s ** 2 - 60 * s ** 3 + 30 * s ** 4)


def _probe_quat_w(normal_w, axis_w):
    """World quaternion whose +Z points INTO the skin (-normal) and whose +X lies along the window axis."""
    z = -np.asarray(normal_w, float)
    z /= np.linalg.norm(z)
    x = np.asarray(axis_w, float)
    x = x - z * (x @ z)
    x /= np.linalg.norm(x)
    y = np.cross(z, x)
    R = np.column_stack([x, y, z])
    import mujoco
    q = np.zeros(4)
    mujoco.mju_mat2Quat(q, R.flatten())
    return q


class EfastReference:
    def __init__(self, kin, scan_windows: dict, indent_m: float = INDENT_M) -> None:
        import mujoco
        self.kin = kin
        self.n = kin.n
        self.scan = scan_windows
        self.indent_m = indent_m
        qi = np.zeros(4)
        mujoco.mju_negQuat(qi, kin.bquat)
        self._qi = qi
        q_home = np.array(kin.spec.params["home_q"], float)
        self.q_home = q_home
        self.ik_errors = {}
        self.tilt_deg = {}
        wps = [("home", q_home, None, 0.0, 1.5)]
        seed = q_home
        prev_hover_w = None
        for w in WINDOWS:
            win = scan_windows[w]
            p, nrm, ax = np.array(win["pos_w"], float), np.array(win["normal_w"], float), np.array(win["axis_w"], float)
            poses = [("hover", p + HOVER_M * nrm, 0.0), ("descend", p - indent_m * nrm, F_TARGET_N),
                     ("sweep", p - indent_m * nrm + SWEEP_M * ax, F_TARGET_N),
                     ("sweep", p - indent_m * nrm - SWEEP_M * ax, F_TARGET_N),
                     ("hold", p - indent_m * nrm, F_TARGET_N), ("lift", p + HOVER_M * nrm, 0.0)]
            # Windows at the edge of the arm's reach: tilt the probe (as sonographers do) up to 35 deg, leaning
            # its back toward the robot, until every pose of the window solves. The tilt used is recorded.
            err = math.nan
            if prev_hover_w is not None:
                via = self._via(prev_hover_w, p + HOVER_M * nrm, seed, w)
                wps.append(via)
                seed = via[1]
            for tilt in (0, 10, 20, 30, 35):
                # the probe is symmetric about its long axis: try both roll orientations, keep the nearest
                cands = []
                for sgn in (1.0, -1.0):
                    qb = self._to_base_quat(_probe_quat_w(self._tilted(nrm, p, tilt), sgn * ax))
                    q, ok, err = self._solve_nearest(kin.world_to_base(poses[0][1]), qb, seed)
                    if ok:
                        cands.append((float(np.abs(q - seed).max()), q, err, qb))
                if not cands:
                    continue
                _, q, err, quat_b = min(cands, key=lambda c: c[0])
                sol = [("hover", q, w, 0.0, 0.0, err)]
                for seg, pw, f in poses[1:]:
                    # continuation: march the target in small Cartesian steps from the previous pose, seeded only
                    # by the previous solution, so the whole window stays on one IK branch (no joint flips)
                    q, ok, err = self._continue(sol[-1][1], kin.world_to_base(pw), quat_b)
                    if not ok:
                        break
                    sol.append((seg, q, w, f, 0.0, err))
                if len(sol) == len(poses):
                    break
            else:
                raise RuntimeError(f"IK failed for window {w} even with a 35 deg probe tilt (residual {err:.4f} m)")
            self.tilt_deg[w] = tilt
            for seg, q, w_, f, d, e in sol:
                self.ik_errors[f"{w}:{seg}"] = round(e, 5)
                wps.append((seg, q, w_, f, d))
            seed = sol[-1][1]
            prev_hover_w = p + HOVER_M * nrm
        self._first_hover_q = wps[1][1]
        self._loop_via = self._via(prev_hover_w, np.array(scan_windows["RUQ"]["pos_w"]) + HOVER_M *
                                   np.array(scan_windows["RUQ"]["normal_w"]), wps[-1][1], "RUQ")
        # timing: duration of each segment from Cartesian distance and the speed of that segment
        timeline = []
        t = 0.0
        prev_q, prev_pos = q_home, kin.fk_tool(q_home)[0]
        dq_lim = 0.5 * np.array(kin.spec.params["dq_max"], float)   # reference peak joint speed <= dq_max / 2
        for seg, q, w, f, dur in wps:
            pos = kin.fk_tool(q)[0]
            dist = float(np.linalg.norm(pos - prev_pos))
            d_joint = 1.875 * float(np.max(np.abs(q - prev_q) / dq_lim))
            if seg == "home":
                d = dur
            elif seg == "via":
                d = max(2.0, 1.875 * dist / 0.12)
            elif seg == "hover":
                d = max(2.0, dist / 0.15)              # transit between windows
            elif seg in ("descend", "lift"):
                d = max(1.0, 1.875 * dist / APPROACH_V)  # min-jerk peak speed = 1.875 x mean
            elif seg == "sweep":
                d = max(1.0, 1.875 * dist / SWEEP_V)
            else:
                d = HOLD_S
            d = max(d, d_joint)
            timeline.append({"seg": "transit" if seg in ("hover", "via") else seg, "t0": t, "t1": t + d, "q0": prev_q,
                             "q1": q, "window": w, "f": f})
            t += d
            prev_q, prev_pos = q, pos
        # loop back to the first hover over a raised via point
        _, qv, _, _, _ = self._loop_via
        for a, b in ((prev_q, qv), (qv, self._first_hover_q)):
            d = max(3.0, 1.875 * float(np.max(np.abs(b - a) / dq_lim)))
            timeline.append({"seg": "transit", "t0": t, "t1": t + d, "q0": a, "q1": b, "window": "RUQ", "f": 0.0})
            t += d
        self.loop_t0 = timeline[2]["t0"]       # loops restart at RUQ descend
        self.timeline = timeline
        self.T = t
        self.ood: dict | None = None

    def _dump(self) -> dict:
        tl = [{**s, "q0": list(map(float, s["q0"])), "q1": list(map(float, s["q1"]))} for s in self.timeline]
        return {"timeline": tl, "T": self.T, "loop_t0": self.loop_t0, "tilt_deg": self.tilt_deg,
                "ik_errors": self.ik_errors}

    def _load(self, kin, scan_windows, indent_m, d: dict) -> None:
        import mujoco
        self.kin, self.n, self.scan, self.indent_m = kin, kin.n, scan_windows, indent_m
        self._qi = np.zeros(4)
        mujoco.mju_negQuat(self._qi, kin.bquat)
        self.q_home = np.array(kin.spec.params["home_q"], float)
        self.timeline = [{**s, "q0": np.array(s["q0"]), "q1": np.array(s["q1"])} for s in d["timeline"]]
        self.T, self.loop_t0 = d["T"], d["loop_t0"]
        self.tilt_deg, self.ik_errors = d["tilt_deg"], d["ik_errors"]
        self.ood = None

    def _tilted(self, nrm, p_w, deg):
        """Normal with the probe's back leaned toward the robot base by `deg` (the probe +Z is -result)."""
        if deg == 0:
            return nrm
        h = np.asarray(p_w, float) - self.kin.bpos
        h[2] = 0.0
        h /= np.linalg.norm(h)
        v = nrm - math.tan(math.radians(deg)) * h
        return v / np.linalg.norm(v)

    def _solve_nearest(self, pos_b, quat_b, seed, n_restarts: int = 16):
        """kin.ik from the seed, the home pose and deterministic random restarts; among the solutions that
        converge, return the one nearest the seed in joint space (fewest joint flips between windows)."""
        rng = np.random.default_rng(1234)
        lo, hi = np.array(self.kin.spec.params["q_min"]), np.array(self.kin.spec.params["q_max"])
        seeds = [seed, self.q_home] + [rng.uniform(lo * 0.8, hi * 0.8) for _ in range(n_restarts)]
        best, oks = None, []
        for s0 in seeds:
            q, ok, err = self.kin.ik(pos_b, quat_b, s0)
            if ok:
                oks.append((float(np.linalg.norm(q - seed)), q, err))
            elif best is None or err < best[2]:
                best = (q, False, err)
        if oks:
            _, q, err = min(oks, key=lambda x: x[0])
            return q, True, err
        return best

    def _continue(self, q0, pos_b, quat_b, steps: int = 6):
        p0 = self.kin.fk_tool(q0)[0]
        q, ok, err = q0, True, 0.0
        for i in range(1, steps + 1):
            q, ok, err = self.kin.ik(p0 + (pos_b - p0) * i / steps, quat_b, q)
            if not ok:
                return q, False, err
        return q, ok, err

    def _via(self, a_w, b_w, q_seed, window):
        """Raised via point between two windows (probe 15 cm above the higher hover), position-only IK seeded
        by the previous pose so the arm stays on its branch."""
        mid = 0.5 * (np.asarray(a_w) + np.asarray(b_w))
        mid[2] = max(a_w[2], b_w[2]) + 0.15
        q, err = self._ik_position(self.kin.world_to_base(mid), q_seed)
        if err > 0.01:
            raise RuntimeError(f"IK failed for the via point before {window}: residual {err:.4f} m")
        return ("via", q, window, 0.0, 0.0)

    def _ik_position(self, pos_b, q0, iters: int = 300):
        """Position-only damped least squares (orientation free), clipped to the software limits."""
        p = self.kin.spec.params
        lo = np.array(p["q_min"]) + p["delta"] + 0.02
        hi = np.array(p["q_max"]) - p["delta"] - 0.02
        q = np.clip(np.array(q0, float), lo, hi)
        for _ in range(iters):
            e = np.asarray(pos_b) - self.kin.fk_tool(q)[0]
            if np.linalg.norm(e) < 1e-4:
                break
            J = self.kin.jac_tool(q)[:3]
            q = np.clip(q + np.clip(J.T @ np.linalg.solve(J @ J.T + 1e-3 * np.eye(3), e), -0.2, 0.2), lo, hi)
        return q, float(np.linalg.norm(np.asarray(pos_b) - self.kin.fk_tool(q)[0]))

    def _to_base_quat(self, quat_w):
        import mujoco
        out = np.zeros(4)
        mujoco.mju_mulQuat(out, self._qi, quat_w)
        return out

    def set_ood(self, which: str, phase: float) -> dict:
        tgt_w = np.array(OOD_TARGETS_W[which], float)
        _, q_now, _ = self._sample_task(phase)
        q, err = self._ik_position(self.kin.world_to_base(tgt_w), q_now)
        ok = err < 0.01
        self.ood = {"window": which, "t0": phase, "q0": q_now, "q1": q, "reachable": ok, "ik_err_m": err}
        # unreachable targets are approached as closely as the arm allows; the residual is reported
        return {"target_w": tgt_w.tolist(), "reachable": ok, "ik_residual_m": round(err, 4), "hold_s": OOD_HOLD_S}

    def _sample_task(self, phase):
        if phase >= self.T:
            phase = self.loop_t0 + (phase - self.loop_t0) % (self.T - self.loop_t0)
        for s in self.timeline:
            if s["t0"] <= phase < s["t1"]:
                break
        d = s["t1"] - s["t0"]
        a, da = _min_jerk((phase - s["t0"]) / d)
        q = s["q0"] + a * (s["q1"] - s["q0"])
        dq = (da / d) * (s["q1"] - s["q0"])
        return s, q, dq

    def sample(self, phase: float, rate: float = 1.0) -> Reference:
        s, q, dq = self._sample_task(phase)
        seg, window, f = s["seg"], s["window"], s["f"]
        if self.ood is not None:
            o = self.ood
            tau = phase - o["t0"]
            if tau < 0 or tau > OOD_HOLD_S + 2.0:
                self.ood = None
            else:
                a, da = _min_jerk(tau / 2.0)
                q = o["q0"] + a * (o["q1"] - o["q0"])
                dq = (da / 2.0) * (o["q1"] - o["q0"]) if tau < 2.0 else np.zeros(self.n)
                seg, window, f = "ood", o["window"], 0.0
        pos, quat = self.kin.fk_tool(q)
        R = np.zeros(9)
        import mujoco
        mujoco.mju_quat2Mat(R, quat)
        return Reference(q, dq * rate, window if window in WINDOWS else None, f, seg, pos, R.reshape(3, 3)[:, 2])


_CACHE: dict = {}


def efast_reference(kin, scan_windows: dict, indent_m: float = INDENT_M) -> EfastReference:
    """Build (or reuse) the eFAST reference. The IK solve takes ~20 s, so results are cached in-process and on
    disk (~/.cache/aegis-qnx/efast_<sha>.json) keyed by robot params, scan windows, indent and this file."""
    import hashlib
    import json
    import os
    from pathlib import Path
    src = Path(__file__).read_bytes()
    key = hashlib.sha256(json.dumps([kin.spec.params, scan_windows, indent_m], sort_keys=True, default=str).encode()
                         + src).hexdigest()[:16]
    if key in _CACHE:
        return _CACHE[key]
    cdir = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "aegis-qnx"
    cfile = cdir / f"efast_{key}.json"
    ref = EfastReference.__new__(EfastReference)
    if cfile.exists():
        try:
            ref._load(kin, scan_windows, indent_m, json.loads(cfile.read_text()))
            _CACHE[key] = ref
            return ref
        except (ValueError, KeyError):
            pass
    ref = EfastReference(kin, scan_windows, indent_m)
    try:
        cdir.mkdir(parents=True, exist_ok=True)
        tmp = cfile.with_suffix(".tmp")
        tmp.write_text(json.dumps(ref._dump()))
        os.replace(tmp, cfile)
    except OSError:
        pass
    _CACHE[key] = ref
    return ref


class PlanarReference:
    """planar2: the v1 clock-indexed sinusoid (host_sim/policy.reference) behind the same governor."""

    def __init__(self) -> None:
        from policy import reference
        self._ref = reference
        self.n = 2
        self.T = math.inf

    def sample(self, phase: float, rate: float = 1.0) -> Reference:
        (r0, r1), (v0, v1) = self._ref(phase)
        z = np.zeros(3)
        return Reference(np.array([r0, r1]), np.array([v0, v1]) * rate, None, 0.0, "planar", z, z)


class Governor:
    def __init__(self) -> None:
        self.phase = 0.0
        self.rate = 1.0
        self.enabled = True
        self.state_code: int | None = None    # None: no QNX state known (in-process runs advance)

    def update(self, dt: float) -> None:
        if not self.enabled:
            self.phase += dt
            self.rate = 1.0
            return
        if self.state_code is None or self.state_code in ADVANCE_STATES:
            self.rate = min(1.0, self.rate + dt / RAMP_S)
            self.phase += self.rate * dt
        else:
            self.rate = 0.0
