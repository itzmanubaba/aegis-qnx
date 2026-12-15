"""Scripted, deterministic human motion (contract §1.3).

Everything here is a pure function of (seed, t, script/trigger history): no state is integrated, so any
time can be evaluated in any order (replays, the protected and unprotected twins, renderers).

Patient: supine on the bed, breathing at 14/min with +-6 mm abdominal rise, events ``cough`` (0.4 s,
+15 mm abdominal jerk) and ``arm_lift`` (right forearm brought through the RUQ window over 1.2 s).
Nurse: scripts ``iv_reach`` (default), ``fast_lean``, ``handover``, ``idle_outside``; walking is a
procedural gait with planted feet on an arc-length-parameterised spline, phase-locked to the distance
travelled (so cadence follows speed), two-bone IK for legs and arms.

All timings, amplitudes and the walking spline are DESIGN VALUES (DV) from contract §1.3, not mocap.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .body import NURSE, PATIENT
from .kin import frame_from_z_x, lerp, rx, ry, rz, slerp_mat, smoothstep, two_bone_ik, unit
from .pose import fk

# ---------------------------------------------------------------------------------------------------
# Room landmarks (contract §1.2, world frame W, Z-up)
NURSE_DOOR = np.array([2.05, -2.0, 0.0])
NURSE_OUTSIDE = np.array([2.05, -2.55, 0.0])  # just beyond the door in the wall y = -2.25
NURSE_STOP = np.array([-0.10, -1.05, 0.0])
IV_PUMP = np.array([-0.70, 0.62, 1.20])
REACH_PEAK = np.array([-0.55, 0.30, 1.15])  # right-hand peak, contract §1.3
# hand path waypoint over the robot's forearm (DV; the arm works from the cart toward the abdomen)
REACH_OVER = np.array([-0.24, -0.24, 1.31])
CART_DROP = np.array([0.36, -0.84, 0.80])  # handover: where the gel bottle is put down on the cart top

ENTRY_PATH = np.array([
    [2.05, -2.55], [2.05, -2.00], [1.72, -1.68], [1.10, -1.62], [0.45, -1.56], [0.02, -1.46], [-0.10, -1.27],
    [-0.10, -1.05],
])
HANDOVER_PATH = np.array([
    [2.05, -2.55], [2.05, -2.00], [1.72, -1.68], [1.25, -1.58], [0.70, -1.40], [0.55, -1.25],
])

# Patient placement (see body.py for the anatomy). The supine pelvis frame maps
# local x (anterior) -> +Z, local y (left) -> +Y, local z (superior) -> -X.
PATIENT_ROOT = np.array([0.12, 0.0, 0.79])  # hip-joint centre
PATIENT_R = np.column_stack([[0.0, 0.0, 1.0], [0.0, 1.0, 0.0], [-1.0, 0.0, 0.0]])

BREATH_HZ = 14.0 / 60.0  # 14 breaths per minute
BREATH_ABD_M = 0.006  # +-6 mm abdominal rise (DV)
BREATH_CHEST_M = 0.003
COUGH_S = 0.4
COUGH_ABD_M = 0.015
ARM_LIFT_S = 1.2

WALK_SPEED = 1.1  # m/s
FAST_WALK_SPEED = 1.1
OUT_BLEND_S = 0.4  # blend from the standing pose into the walk-out gait (s)
STRIDE = 1.12  # m per gait cycle (two steps) at full speed (DV, ~0.66 H)


def _yaw_R(yaw: float) -> np.ndarray:
    return rz(yaw)


# ---------------------------------------------------------------------------------------------------
# Spline path with arc-length parameterisation
class Path2D:
    def __init__(self, pts: np.ndarray, samples: int = 400):
        p = np.asarray(pts, dtype=float)
        # Catmull-Rom (centripetal-ish via uniform with duplicated ends)
        ext = np.vstack([p[0] - (p[1] - p[0]), p, p[-1] + (p[-1] - p[-2])])
        segs = len(p) - 1
        us = np.linspace(0.0, segs, samples * segs + 1)
        out = []
        for u in us:
            i = min(int(u), segs - 1)
            f = u - i
            p0, p1, p2, p3 = ext[i], ext[i + 1], ext[i + 2], ext[i + 3]
            f2, f3 = f * f, f * f * f
            out.append(0.5 * ((2 * p1) + (-p0 + p2) * f + (2 * p0 - 5 * p1 + 4 * p2 - p3) * f2
                              + (-p0 + 3 * p1 - 3 * p2 + p3) * f3))
        self.pts = np.asarray(out)
        d = np.linalg.norm(np.diff(self.pts, axis=0), axis=1)
        self.s = np.concatenate([[0.0], np.cumsum(d)])
        self.length = float(self.s[-1])

    def at(self, s: float) -> tuple[np.ndarray, np.ndarray]:
        """(point[2], unit tangent[2]) at arc length s (clamped)."""
        s = min(max(s, 0.0), self.length)
        i = int(np.searchsorted(self.s, s, side="right") - 1)
        i = min(max(i, 0), len(self.s) - 2)
        f = (s - self.s[i]) / max(self.s[i + 1] - self.s[i], 1e-12)
        p = self.pts[i] + f * (self.pts[i + 1] - self.pts[i])
        tng = unit(np.r_[self.pts[i + 1] - self.pts[i], 0.0])[:2]
        return p, tng


class SpeedProfile:
    """Trapezoid-ish speed profile with smooth (cosine) ramps; s(t) is C1."""

    def __init__(self, length: float, vmax: float, t_acc: float = 0.5, t_dec: float = 0.7):
        self.L, self.v, self.ta, self.td = length, vmax, t_acc, t_dec
        cruise = (length - 0.5 * vmax * (t_acc + t_dec)) / vmax
        if cruise < 0:  # short path: scale the speed down
            self.v = length / (0.5 * (t_acc + t_dec))
            cruise = 0.0
        self.tc = cruise
        self.T = t_acc + cruise + t_dec

    def s(self, t: float) -> float:
        v, ta, tc, td = self.v, self.ta, self.tc, self.td
        if t <= 0:
            return 0.0
        if t < ta:  # v(t) = v/2 (1 - cos(pi t/ta))
            return 0.5 * v * (t - ta / math.pi * math.sin(math.pi * t / ta))
        s_a = 0.5 * v * ta
        if t < ta + tc:
            return s_a + v * (t - ta)
        s_c = s_a + v * tc
        u = t - ta - tc
        if u < td:
            return s_c + 0.5 * v * (u + td / math.pi * math.sin(math.pi * u / td))
        return self.L

    def speed(self, t: float) -> float:
        h = 1e-3
        return (self.s(t + h) - self.s(t - h)) / (2 * h)


@dataclass
class Footstep:
    side: str
    s_from: float
    s_to: float
    s_lift: float
    s_land: float


def plan_footsteps(length: float, stride: float = STRIDE) -> list[Footstep]:
    """Alternating footsteps along a path, starting and ending in double support (feet side by side)."""
    step = stride / 2.0
    h = stride / 4.0
    swing = 0.4 * stride
    plants = {"r": [0.0], "l": [0.0]}
    s = 0.0
    side = "r"
    first = True
    while True:
        prev = plants[side][-1]
        target = prev + (step if first else stride)
        first = False
        done = target >= length - 1e-6
        plants[side].append(min(target, length))
        if done:
            other = "l" if side == "r" else "r"
            if plants[other][-1] < length:
                plants[other].append(length)
            break
        side = "l" if side == "r" else "r"
        s = target
    steps: list[Footstep] = []
    for side, pl in plants.items():
        prev_land = 0.0
        for a, b in zip(pl[:-1], pl[1:]):
            s_land = max(b - h, a + 0.05)
            s_lift = max(min(s_land - swing, s_land - 0.15), 0.0)
            if b >= length - 1e-6:  # closing step: land just as the pelvis arrives
                s_land = max(min(length - 0.02, s_land + h * 0.5), s_lift + 0.15)
            # a foot cannot lift before its previous step has landed (short closing steps)
            s_lift = max(s_lift, prev_land + 0.02)
            s_land = max(s_land, s_lift + 0.10)
            prev_land = s_land
            steps.append(Footstep(side, a, b, s_lift, s_land))
    return steps


# ---------------------------------------------------------------------------------------------------
# Generic body helpers
def _leg_ik(poses, person, side, ankle_target, forward, pelvis_R):
    hip = poses[f"{side}_thigh"][0]
    lt, ls = person.dims["thigh"], person.dims["shank"]
    knee, ankle, ok = two_bone_ik(hip, ankle_target, lt, ls, forward + np.array([0.0, 0.0, 0.0]))
    R_th = frame_from_z_x(hip - knee, forward)
    R_sh = frame_from_z_x(knee - ankle, forward)
    return R_th, R_sh, ok


def _slerp_dir(a, b, w: float) -> np.ndarray:
    """Great-circle interpolation of two directions (a lerp can pass through ~0 and flip the elbow)."""
    a, b = unit(a), unit(b)
    c = max(-1.0, min(1.0, float(a @ b)))
    th = math.acos(c)
    if th < 1e-6:
        return a
    return (math.sin((1 - w) * th) * a + math.sin(w * th) * b) / math.sin(th)


def _pose_blend(A: dict, B: dict, w: float) -> dict:
    if w >= 1.0:
        return B
    return {k: (lerp(A[k][0], B[k][0], w), slerp_mat(A[k][1], B[k][1], w)) for k in B if k != "_state"}


def _ik_blend(poses, ik: dict, w: float) -> dict:
    """Blend IK segment rotations in from the FK pose (w = 0 is exactly the FK pose: no pop when an IK
    target switches on or off)."""
    if w >= 1.0:
        return ik
    return {k: slerp_mat(poses[k][1], R, w) for k, R in ik.items()}


def _arm_ik(poses, person, side, hand_target, pole, palm_hint=None):
    sh = poses[f"{side}_upper_arm"][0]
    la, lf = person.dims["upper_arm"], person.dims["forearm"]
    elbow, wrist, ok = two_bone_ik(sh, hand_target, la, lf, pole)
    fore_dir = wrist - elbow
    R_ua = frame_from_z_x(sh - elbow, fore_dir)  # forearm bends toward the upper arm's +x (anterior)
    R_fa = frame_from_z_x(elbow - wrist, palm_hint if palm_hint is not None else R_ua[:, 0])
    return R_ua, R_fa, ok


# ---------------------------------------------------------------------------------------------------
# Patient
_PATIENT_BASE: dict = {}  # the lying pose without events is constant: computed once


def patient_pose(t: float, seed_params: dict, coughs: list[float], arm_lifts: list[float]) -> dict:
    d = PATIENT.dims
    jR = {
        "head": ry(0.15),  # thin pillow: neck slightly flexed
        "r_upper_arm": rx(-0.16) @ ry(0.14),  # slight abduction, arm falls posteriorly onto the mattress
        "l_upper_arm": rx(0.16) @ ry(0.14),
        "r_forearm": ry(-0.12) @ rz(-1.2),
        "l_forearm": ry(-0.12) @ rz(1.2),
        "r_thigh": rx(-0.05),
        "l_thigh": rx(0.05),
        "r_foot": ry(0.55) @ rz(-0.25),
        "l_foot": ry(0.55) @ rz(0.25),
    }
    poses = _PATIENT_BASE.get("p")
    if poses is None:
        poses = _PATIENT_BASE["p"] = fk(PATIENT, PATIENT_ROOT, PATIENT_R, jR)
    # arm_lift: right hand travels to the RUQ window and back (1.2 s), elbow out to the side
    for t0 in arm_lifts:
        u = t - t0
        if 0.0 <= u <= ARM_LIFT_S:
            if u < 0.5:
                a = smoothstep(u / 0.5)
            elif u < 0.7:
                a = 1.0
            else:
                a = 1.0 - smoothstep((u - 0.7) / 0.5)
            rest_wrist = poses["r_hand"][0]
            from .build import scan_window_local
            seg, wp, wn, _ = scan_window_local("RUQ")
            pR = poses[seg]
            ruq_w = pR[0] + pR[1] @ wp
            n_w = pR[1] @ wn
            lift_mid = 0.5 * (rest_wrist + ruq_w) + np.array([0.0, -0.05, 0.18])
            if a < 0.5:
                target = lerp(rest_wrist, lift_mid, smoothstep(a / 0.5))
            else:
                target = lerp(lift_mid, ruq_w + n_w * 0.045, smoothstep((a - 0.5) / 0.5))
            pole = np.array([0.0, -1.0, 0.25])
            R_ua, R_fa, _ = _arm_ik(poses, PATIENT, "r", target, pole)
            wR = _ik_blend(poses, {"r_upper_arm": R_ua, "r_forearm": R_fa, "r_hand": R_fa @ rz(-0.6)},
                           smoothstep(min(1.0, a * 4.0)))
            poses = fk(PATIENT, PATIENT_ROOT, PATIENT_R, jR, world_R=wR)
            break
    # breathing and coughs: translate trunk segments along world +Z (anterior for the supine patient)
    ph = 2 * math.pi * BREATH_HZ * t + seed_params["breath_phase"]
    b = math.sin(ph)
    dz_abd = BREATH_ABD_M * b
    dz_ch = BREATH_CHEST_M * math.sin(ph - 0.3)
    head_nod = 0.0
    for t0 in coughs:
        u = t - t0
        if 0.0 <= u <= COUGH_S:
            # fast rise (80 ms) then decay over the rest of the 0.4 s event
            env = smoothstep(u / 0.08) if u < 0.08 else 1.0 - smoothstep((u - 0.08) / (COUGH_S - 0.08))
            dz_abd += COUGH_ABD_M * env
            dz_ch += 0.6 * COUGH_ABD_M * env
            head_nod = max(head_nod, 0.25 * env)
    out = {}
    for name, (p, R) in poses.items():
        dz = 0.0
        if name == "abdomen":
            dz = dz_abd
        elif name in ("chest", "head", "r_upper_arm", "l_upper_arm"):
            dz = dz_ch
        out[name] = (p + np.array([0.0, 0.0, dz]), R)
    if head_nod > 0.0:
        p, R = out["head"]
        out["head"] = (p, R @ ry(head_nod))
    return out


# ---------------------------------------------------------------------------------------------------
# Nurse
@dataclass
class ReachTiming:
    walk_in: float
    settle: float = 0.6
    lean: float = 1.5
    hold: float = 2.5
    retract: float = 1.5
    turn: float = 0.7
    walk_out: float = 0.0

    @property
    def t_reach_start(self) -> float:
        return self.walk_in + self.settle

    @property
    def t_peak(self) -> float:
        return self.t_reach_start + self.lean

    @property
    def t_retract(self) -> float:
        return self.t_peak + self.hold

    @property
    def t_out_start(self) -> float:
        return self.t_retract + self.retract + self.turn

    @property
    def total(self) -> float:
        return self.t_out_start + self.walk_out


_ENTRY = Path2D(ENTRY_PATH)
_EXIT = Path2D(ENTRY_PATH[::-1])
_HAND_ENTRY = Path2D(HANDOVER_PATH)
_HAND_EXIT = Path2D(HANDOVER_PATH[::-1])


class NurseScript:
    """One run of a nurse script; ``pose(tau)`` for tau = t - start."""

    def __init__(self, name: str, seed_params: dict):
        self.name = name
        self.sp = seed_params
        fast = name == "fast_lean"
        if name in ("iv_reach", "fast_lean"):
            self.path_in, self.path_out = _ENTRY, _EXIT
            self.prof_in = SpeedProfile(_ENTRY.length, WALK_SPEED)
            self.prof_out = SpeedProfile(_EXIT.length, WALK_SPEED)
            k = 0.5 if fast else 1.0
            self.tm = ReachTiming(walk_in=self.prof_in.T, settle=0.3 * k, lean=2.2 * k, hold=2.5 * k,
                                  retract=1.8 * k, turn=0.4 * k, walk_out=self.prof_out.T)
            self.hand_peak = REACH_PEAK
            self.hand_over = REACH_OVER
        elif name == "handover":
            self.path_in, self.path_out = _HAND_ENTRY, _HAND_EXIT
            self.prof_in = SpeedProfile(_HAND_ENTRY.length, WALK_SPEED)
            self.prof_out = SpeedProfile(_HAND_EXIT.length, WALK_SPEED)
            self.tm = ReachTiming(walk_in=self.prof_in.T, settle=0.5, lean=1.2, hold=0.8, retract=1.0, turn=0.7,
                                  walk_out=self.prof_out.T)
            self.hand_peak = CART_DROP
            self.hand_over = None
        elif name == "idle_outside":
            self.tm = None
        else:
            raise ValueError(f"unknown nurse script {name!r}")
        if self.tm is not None:
            self.steps_in = plan_footsteps(self.path_in.length, STRIDE * seed_params["stride_scale"])
            self.steps_out = plan_footsteps(self.path_out.length, STRIDE * seed_params["stride_scale"])
            end_p, end_t = self.path_in.at(self.path_in.length)
            self.stop_xy = end_p
            self.walk_end_yaw = math.atan2(end_t[1], end_t[0])
            tgt = self.hand_peak[:2] - np.asarray(REACH_STANCE[name]["root"], float)
            self.reach_yaw = math.atan2(tgt[1], tgt[0])
            p_o, t_o = self.path_out.at(0.0)
            self.exit_yaw = math.atan2(t_o[1], t_o[0])

    @property
    def duration(self) -> float:
        return 0.0 if self.tm is None else self.tm.total

    # -- events (relative times)
    def event_times(self) -> list[tuple[str, float]]:
        if self.tm is None:
            return []
        # Integrator: memoised. The World asks for these every 2 ms control step, and the door-crossing search
        # below scans the whole walk at 2 ms resolution: profiled at ~80 % of plantd's CPU once the nurse script
        # started (plantd then ran at ~0.2x real time and the QNX shield saw stale state -> SENSOR_FAULT).
        key = (id(self.tm), id(self.path_in), id(self.path_out), id(self.prof_in), id(self.prof_out))
        memo = getattr(self, "_event_times_memo", None)
        if memo is not None and memo[0] == key:
            return list(memo[1])
        # the nurse crosses the door threshold (y = -2.25) on the way in / out
        t_in = _cross_time(self.path_in, self.prof_in, -2.25, inward=True)
        t_out = self.tm.t_out_start + _cross_time(self.path_out, self.prof_out, -2.25, inward=False)
        kinds = [("human_enter", t_in), ("human_reach_peak", self.tm.t_peak), ("human_exit", t_out)]
        self._event_times_memo = (key, tuple(kinds))
        return kinds

    def pose(self, tau: float) -> dict:
        if self.tm is None:
            return idle_outside_pose(tau, self.sp)
        tm = self.tm
        if tau < tm.walk_in:
            return walk_pose(self.path_in, self.prof_in, self.steps_in, tau, self.sp)
        if tau < tm.t_out_start:
            u = tau - tm.walk_in
            p = self._reach_phase(u)
            if u < tm.settle:  # settle: from the last walking frame into the standing/turning pose
                p = _pose_blend(self._walk_in_end(), p, smoothstep(u / tm.settle))
            return p
        u = tau - tm.t_out_start
        if u < tm.walk_out:
            p = walk_pose(self.path_out, self.prof_out, self.steps_out, u, self.sp)
            if u < OUT_BLEND_S:
                p = _pose_blend(self._reach_end(), p, smoothstep(u / OUT_BLEND_S))
            return p
        p = walk_pose(self.path_out, self.prof_out, self.steps_out, tm.walk_out, self.sp)
        return p

    def _walk_in_end(self) -> dict:
        p = self.__dict__.get("_wie")
        if p is None:
            p = walk_pose(self.path_in, self.prof_in, self.steps_in, self.tm.walk_in, self.sp)
            p.pop("_state", None)
            self._wie = p
        return p

    def _reach_end(self) -> dict:
        p = self.__dict__.get("_re")
        if p is None:
            p = self._reach_phase(self.tm.t_out_start - self.tm.walk_in)
            p.pop("_state", None)
            self._re = p
        return p

    def _reach_phase(self, u: float) -> dict:
        tm = self.tm
        st = self.__dict__.get("_walk_end_state")
        if st is None:
            base = walk_pose(self.path_in, self.prof_in, self.steps_in, tm.walk_in, self.sp, want_state=True)
            st = self._walk_end_state = base["_state"]
        # settle: turn toward the reach direction
        a_turn_in = smoothstep(u / tm.settle) if u < tm.settle else 1.0
        u2 = u - tm.settle
        t_ret_end = tm.lean + tm.hold + tm.retract
        if u2 < 0:
            lean_a = 0.0
        elif u2 < tm.lean:
            lean_a = u2 / tm.lean
        elif u2 < tm.lean + tm.hold:
            lean_a = 1.0
        elif u2 < t_ret_end:
            lean_a = 1.0 - (u2 - tm.lean - tm.hold) / tm.retract
        else:
            lean_a = 0.0
        a_turn_out = 0.0
        if u2 > t_ret_end:
            a_turn_out = smoothstep((u2 - t_ret_end) / tm.turn)
        yaw = _ang_lerp(self.walk_end_yaw, self.reach_yaw, a_turn_in)
        yaw = _ang_lerp(yaw, self.exit_yaw, a_turn_out)
        # hand trajectory parameter (follows the lean; path out of the over-arm waypoint)
        if u2 < 0:
            hand_a = 0.0
        elif u2 < tm.lean:
            hand_a = u2 / tm.lean
        elif u2 < tm.lean + tm.hold:
            hand_a = 1.0
        elif u2 < t_ret_end:
            hand_a = 1.0 - (u2 - tm.lean - tm.hold) / tm.retract
        else:
            hand_a = 0.0
        holding = tm.lean <= u2 < tm.lean + tm.hold
        fiddle = np.zeros(3)
        if holding:
            w = u2 - tm.lean
            fiddle = 0.012 * math.sin(math.pi * w / tm.hold) * np.array([math.sin(2 * math.pi * 1.1 * w), math.sin(2 * math.pi * 0.7 * w + 1.0),
                                       0.5 * math.sin(2 * math.pi * 1.6 * w)])
        return reach_pose(st, yaw, self.reach_yaw, lean_a, hand_a, self.hand_peak + fiddle, self.hand_over,
                          self.name, self.sp)


def _ang_lerp(a, b, s):
    d = (b - a + math.pi) % (2 * math.pi) - math.pi
    return a + d * s


def _cross_time(path: Path2D, prof: SpeedProfile, y_wall: float, inward: bool) -> float:
    for t in np.arange(0.0, prof.T + 1e-9, 0.002):
        p, _ = path.at(prof.s(t))
        if (inward and p[1] > y_wall) or ((not inward) and p[1] < y_wall):
            return float(t)
    return float(prof.T)


def _standing_joint_R(sway: float = 0.0) -> dict:
    return {
        "r_upper_arm": rx(-0.06) @ ry(-0.05),
        "l_upper_arm": rx(0.06) @ ry(-0.05),
        "r_forearm": ry(-0.25) @ rz(0.6),
        "l_forearm": ry(-0.25) @ rz(-0.6),
        "r_hand": rx(0.05),
        "l_hand": rx(-0.05),
    }


_IDLE_CACHE: dict = {}


def idle_outside_pose(tau: float, sp: dict) -> dict:
    """Standing just outside the door, facing into the room: exactly the first frame of the entry walk,
    so a script starting from idle has no pose jump."""
    key = (sp["stride_scale"], sp["swing_scale"])
    p = _IDLE_CACHE.get(key)
    if p is None:
        steps = plan_footsteps(_ENTRY.length, STRIDE * sp["stride_scale"])
        p = walk_pose(_ENTRY, SpeedProfile(_ENTRY.length, WALK_SPEED), steps, 0.0, sp)
        p.pop("_state", None)
        _IDLE_CACHE[key] = p
    return dict(p)


def _plant_feet_standing(poses, root, yaw, feet_xy=None, foot_yaws=None):
    d = NURSE.dims
    fwd = np.array([math.cos(yaw), math.sin(yaw), 0.0])
    left = np.array([-math.sin(yaw), math.cos(yaw), 0.0])
    world_R, world_pos = {}, {}
    pelvis_R = poses["pelvis"][1]
    for side, s in (("r", -1.0), ("l", 1.0)):
        if feet_xy is not None:
            fxy = feet_xy[side]
        else:
            fxy = root[:2] + (s * (d["hip_half_w"] + 0.01) * left)[:2] - 0.02 * fwd[:2]
        fy = yaw if foot_yaws is None else foot_yaws[side]
        ankle = np.array([fxy[0], fxy[1], d["ankle_h"]])
        R_th, R_sh, _ = _leg_ik(poses, NURSE, side, ankle, fwd, pelvis_R)
        world_R[f"{side}_thigh"] = R_th
        world_R[f"{side}_shin"] = R_sh
        world_R[f"{side}_foot"] = rz(fy + s * 0.08)
    jR = {k: v for k, v in _standing_joint_R().items()}
    return fk(NURSE, root, pelvis_R, jR, world_R=world_R)


def walk_pose(path: Path2D, prof: SpeedProfile, steps: list[Footstep], tau: float, sp: dict,
              want_state: bool = False) -> dict:
    d = NURSE.dims
    stride = STRIDE * sp["stride_scale"]
    s = prof.s(tau)
    v = prof.speed(tau)
    vfrac = min(1.0, v / WALK_SPEED)
    p2, tng = path.at(s)
    yaw = math.atan2(tng[1], tng[0])
    phase = 2 * math.pi * s / stride  # right heel strike at s = stride/4 (see plan_footsteps)
    fwd = np.array([math.cos(yaw), math.sin(yaw), 0.0])
    left = np.array([-math.sin(yaw), math.cos(yaw), 0.0])
    # pelvis: vertical bob (two per stride), lateral sway (one per stride), pelvic rotation
    z = d["hip_h"] - 0.012 - vfrac * (0.022 + 0.012 * math.cos(2 * phase))
    sway = 0.018 * vfrac * math.sin(phase)
    root = np.array([p2[0], p2[1], z]) + sway * left
    pel_R = _yaw_R(yaw + 0.07 * vfrac * math.sin(phase)) @ rx(0.03 * vfrac * math.cos(phase))
    lean = 0.06 * vfrac
    swing = 0.32 * vfrac * sp["swing_scale"]
    jR = {
        "abdomen": ry(lean * 0.5) @ rz(-0.05 * vfrac * math.sin(phase)),
        "chest": ry(lean * 0.5) @ rz(-0.08 * vfrac * math.sin(phase)),
        "head": ry(-lean) @ rz(0.1 * vfrac * math.sin(phase)),
        # arm swing opposite to the leg on the same side (right leg forward when sin(phase) > 0)
        "r_upper_arm": rx(-0.07) @ ry(swing * math.sin(phase)),
        "l_upper_arm": rx(0.07) @ ry(-swing * math.sin(phase)),
        "r_forearm": ry(-0.25 - 0.25 * vfrac * max(0.0, -math.sin(phase))) @ rz(0.6),
        "l_forearm": ry(-0.25 - 0.25 * vfrac * max(0.0, math.sin(phase))) @ rz(-0.6),
    }
    poses = fk(NURSE, root, pel_R, jR)
    world_R = {}
    feet = {}
    foot_info = {}
    for side, sgn in (("r", -1.0), ("l", 1.0)):
        fxy, fz, pitch, fyaw = _foot_state(path, steps, side, s, d)
        ankle = np.array([fxy[0], fxy[1], d["ankle_h"] + fz])
        R_th, R_sh, ok = _leg_ik(poses, NURSE, side, ankle, fwd, pel_R)
        world_R[f"{side}_thigh"] = R_th
        world_R[f"{side}_shin"] = R_sh
        world_R[f"{side}_foot"] = rz(fyaw + sgn * 0.08) @ ry(pitch)
        feet[side] = fxy
        foot_info[side] = fyaw
    out = fk(NURSE, root, pel_R, jR, world_R=world_R)
    if want_state:
        out = dict(out)
        out["_state"] = dict(root=root, yaw=yaw, feet=feet, foot_yaw=foot_info)
    return out


def _foot_state(path: Path2D, steps: list[Footstep], side: str, s: float, d: dict):
    """(xy[2], lift_z, pitch, yaw) of one foot at pelvis arc length s."""
    lat = (d["hip_half_w"] + 0.008) * (-1.0 if side == "r" else 1.0)

    def plant(sp):
        p, t = path.at(sp)
        n = np.array([-t[1], t[0]])
        return p + lat * n, math.atan2(t[1], t[0])

    mine = [st for st in steps if st.side == side]
    cur = mine[0].s_from
    for st in mine:
        if s < st.s_lift:
            break
        if s < st.s_land:
            u = (s - st.s_lift) / max(st.s_land - st.s_lift, 1e-6)
            a = smoothstep(u)
            p0, y0 = plant(st.s_from)
            p1, y1 = plant(st.s_to)
            xy = p0 + (p1 - p0) * a
            stride_len = st.s_to - st.s_from
            clr = min(0.075, 0.12 * stride_len + 0.01)
            lift = clr * math.sin(math.pi * u)
            # toe-off plantarflexion -> heel-strike dorsiflexion
            pitch = 0.35 * max(0.0, 1.0 - 2.0 * u) ** 2 - 0.25 * math.sin(math.pi * max(0.0, u - 0.5) * 2.0) * (u >= 0.5)
            return xy, lift, pitch, _ang_lerp(y0, y1, a)
        cur = st.s_to
    p, y = plant(cur)
    return p, 0.0, 0.0, y


# Where the nurse ends up when fully leaned in (DESIGN VALUES, tuned against the measured Gen3 geometry
# by tools/measure_proximity.py): pelvis xy, and the feet relative to it (forward, left) in metres.
REACH_STANCE = {
    "iv_reach": dict(root=(-0.62, -0.63), feet={"l": (-0.17, 0.09), "r": (-0.34, -0.11)}, drop=0.07,
                     flex=(0.32, 0.34, 0.34), twist=0.10, head=-0.55, arm_delay=0.30,
                     swivel=2.8, bow=(-0.05, -0.14), front=(0.22, 0.06, 0.06)),
    "handover": dict(root=(0.36, -1.20), feet={"l": (0.04, 0.10), "r": (-0.12, -0.10)}, drop=0.03,
                     flex=(0.15, 0.15, 0.12), twist=0.0, head=-0.30, arm_delay=0.2,
                     swivel=0.3, front=(0.22, 0.0, -0.32)),
}
REACH_STANCE["fast_lean"] = REACH_STANCE["iv_reach"]


def reach_stance(script: str) -> dict:
    return REACH_STANCE[script]


def reach_pose(st: dict, yaw: float, reach_yaw: float, lean_a: float, hand_a: float, hand_peak, hand_over,
               script: str, sp: dict) -> dict:
    """Step in from the stop point (right foot, then left), lean over the bed edge, right hand follows the
    reach path; left hand braces on the mattress edge (iv_reach). lean_a in [0, 1] drives the whole body,
    so the retract is the same motion played backwards (eased)."""
    d = NURSE.dims
    cfg = REACH_STANCE[script]
    root0 = np.asarray(st["root"], dtype=float)
    fwd = np.array([math.cos(yaw), math.sin(yaw), 0.0])
    left = np.array([-math.sin(yaw), math.cos(yaw), 0.0])
    # lean_a, hand_a are linear phase variables in [0, 1]; each sub-motion gets its own ease
    step_a = smoothstep(min(1.0, lean_a / 0.55))
    flex_a = smoothstep(min(1.0, max(0.0, (lean_a - 0.25) / 0.70)))
    goal_root = np.asarray(cfg["root"], float)
    # step path bows away from the robot cart (quadratic Bezier through cfg["via"] offset)
    bow = np.asarray(cfg.get("bow", (0.0, 0.0)), float)

    def _bowed(a0, a1, u):
        mid = 0.5 * (a0 + a1) + bow
        return (1 - u) ** 2 * a0 + 2 * u * (1 - u) * mid + u * u * a1

    root_xy = _bowed(root0[:2], goal_root, step_a)
    stand_h = d["hip_h"] - 0.012
    # the pelvis dips slightly mid-step (weight transfer) and lowers with the lean
    dip = 0.015 * math.sin(math.pi * step_a)
    root = np.array([root_xy[0], root_xy[1], stand_h - cfg["drop"] * flex_a - dip])
    f0, f1, f2 = cfg["flex"]
    pel_R = _yaw_R(yaw + 0.4 * cfg["twist"] * flex_a) @ ry(f0 * flex_a)
    jR = {
        "abdomen": ry(f1 * flex_a) @ rz(0.3 * cfg["twist"] * flex_a),
        "chest": ry(f2 * flex_a) @ rz(0.3 * cfg["twist"] * flex_a),
        "head": ry(cfg["head"] * flex_a),
        "l_upper_arm": rx(0.06) @ ry(-0.05),
        "r_upper_arm": rx(-0.06) @ ry(-0.05),
        # elbows flex as she steps in (hands kept clear of the cart, ready to reach)
        "r_forearm": ry(-0.25 - 0.9 * step_a) @ rz(0.6),
        "l_forearm": ry(-0.25 - 0.4 * step_a) @ rz(-0.6),
    }
    poses = fk(NURSE, root, pel_R, jR)
    # feet: start beside the stop point, step to the stance targets; right foot first, then left
    lat = d["hip_half_w"] + 0.01
    start = {"r": root0[:2] - lat * left[:2], "l": root0[:2] + lat * left[:2]}
    goal = {k: np.asarray(cfg["root"], float) + v[0] * fwd[:2] + v[1] * left[:2] for k, v in cfg["feet"].items()}
    u_r = smoothstep(min(1.0, max(0.0, step_a / 0.55)))
    u_l = smoothstep(min(1.0, max(0.0, (step_a - 0.4) / 0.6)))
    world_R = {}
    for side, sgn, u in (("r", -1.0, u_r), ("l", 1.0, u_l)):
        fxy = _bowed(start[side], goal[side], u)
        lift = 0.07 * math.sin(math.pi * u) if 0.0 < u < 1.0 else 0.0
        ankle = np.array([fxy[0], fxy[1], d["ankle_h"] + lift])
        R_th, R_sh, _ = _leg_ik(poses, NURSE, side, ankle, fwd, pel_R)
        world_R[f"{side}_thigh"] = R_th
        world_R[f"{side}_shin"] = R_sh
        world_R[f"{side}_foot"] = rz(yaw + sgn * 0.12) @ ry(-0.25 * math.sin(math.pi * u))
    poses = fk(NURSE, root, pel_R, jR, world_R=world_R)
    # right arm: hanging -> in front of the chest -> over the robot's forearm -> peak. The arm starts
    # once the step is mostly done (people step in, then reach) and is back before the step out.
    hand_a = smoothstep(min(1.0, max(0.0, (hand_a - cfg["arm_delay"]) / (1.0 - cfg["arm_delay"]))))
    if hand_a > 0.0:
        rest = poses["r_hand"][0]
        sh = poses["r_upper_arm"][0]
        fo = cfg["front"]
        front = sh + fo[0] * fwd + fo[1] * left + np.array([0.0, 0.0, fo[2]])
        pts = [rest, front] + ([np.asarray(hand_over)] if hand_over is not None else []) + [np.asarray(hand_peak)]
        target = _polyline_arclen(pts, hand_a)
        # elbow swivel: the pole is built from the arm axis itself, e0 = u x right (elbow back for a
        # hanging arm, down for a forward reach), then rotated about the arm axis by a swivel angle that
        # eases from 0 to cfg["swivel"] (iv_reach: elbow swings out and up over the robot's forearm).
        # The pole is always perpendicular to the arm, so the analytic IK cannot flip; it is singular
        # only if the right arm points straight sideways, which these scripts never do.
        u_arm = unit(target - sh)
        e0 = unit(np.cross(u_arm, -left))
        psi = cfg["swivel"] * smoothstep(min(1.0, hand_a * 1.4))
        pole = e0 * math.cos(psi) + np.cross(u_arm, e0) * math.sin(psi)
        R_ua, R_fa, ok = _arm_ik(poses, NURSE, "r", target, pole, palm_hint=-left)
        world_R.update(_ik_blend(poses, {"r_upper_arm": R_ua, "r_forearm": R_fa, "r_hand": R_fa @ rz(-1.2)},
                                 smoothstep(min(1.0, hand_a * 4.0))))
    if script in ("iv_reach", "fast_lean") and flex_a > 0.0:
        brace = np.array([cfg["root"][0] - 0.10, -0.47, 0.745])
        hang = poses["l_hand"][0]
        tgt_l = lerp(hang, brace, smoothstep(min(1.0, flex_a * 1.3)))
        R_ua, R_fa, _ = _arm_ik(poses, NURSE, "l", tgt_l, left * 0.8 + np.array([0, 0, -0.5]))
        world_R.update(_ik_blend(poses, {"l_upper_arm": R_ua, "l_forearm": R_fa, "l_hand": R_fa @ ry(-0.9)},
                                 smoothstep(min(1.0, flex_a * 4.0))))
    return fk(NURSE, root, pel_R, jR, world_R=world_R)


def _catmull_many(pts, us: np.ndarray) -> np.ndarray:
    """Vectorised _polyline_bezier for many parameters."""
    p = np.asarray(pts, dtype=float)
    n = len(p) - 1
    ext = np.vstack([p[0] - (p[1] - p[0]), p, p[-1] + (p[-1] - p[-2])])  # ext[i + 1] == p[i]
    u = np.clip(us, 0.0, 1.0) * n
    i = np.minimum(u.astype(int), n - 1)
    f = (u - i)[:, None]
    p0, p1, p2, p3 = ext[i], ext[i + 1], ext[i + 2], ext[i + 3]
    f2, f3 = f * f, f * f * f
    return 0.5 * ((2 * p1) + (-p0 + p2) * f + (2 * p0 - 5 * p1 + 4 * p2 - p3) * f2 + (-p0 + 3 * p1 - 3 * p2 + p3) * f3)


_ARC_US = np.linspace(0.0, 1.0, 49)


def _polyline_arclen(pts, a: float) -> np.ndarray:
    """Point at fraction a of the *arc length* of the Catmull-Rom curve through pts (constant speed in a)."""
    a = min(max(a, 0.0), 1.0)
    P = _catmull_many(pts, _ARC_US)
    seg = np.sqrt(((P[1:] - P[:-1]) ** 2).sum(axis=1))
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    if cum[-1] < 1e-9:
        return P[0]
    u = float(np.interp(a * cum[-1], cum, _ARC_US))
    return _catmull_many(pts, np.array([u]))[0]


def _polyline_bezier(pts, a: float) -> np.ndarray:
    """Smooth path through control points: Catmull-Rom, uniformly timed over a in [0, 1]."""
    p = [np.asarray(x, dtype=float) for x in pts]
    n = len(p) - 1
    u = min(max(a, 0.0), 1.0) * n
    i = min(int(u), n - 1)
    f = u - i
    p0 = p[i - 1] if i > 0 else p[i] - (p[i + 1] - p[i])
    p1, p2 = p[i], p[i + 1]
    p3 = p[i + 2] if i + 2 <= n else p[i + 1] + (p[i + 1] - p[i])
    f2, f3 = f * f, f * f * f
    return 0.5 * ((2 * p1) + (-p0 + p2) * f + (2 * p0 - 5 * p1 + 4 * p2 - p3) * f2 + (-p0 + 3 * p1 - 3 * p2 + p3) * f3)


# ---------------------------------------------------------------------------------------------------
DEFAULT_SEED_PARAMS = dict(breath_phase=0.0, swing_scale=1.0, stride_scale=1.0)


def seed_params(seed: int) -> dict:
    rng = np.random.default_rng(int(seed))
    return dict(breath_phase=float(rng.uniform(0, 2 * math.pi)),
                swing_scale=float(rng.uniform(0.85, 1.15)),
                stride_scale=float(rng.uniform(0.97, 1.03)))


def initial_poses() -> dict:
    sp = DEFAULT_SEED_PARAMS
    return {"patient": patient_pose(0.0, sp, [], []), "nurse": idle_outside_pose(0.0, sp)}
