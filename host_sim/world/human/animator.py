"""HumanAnimator (contract §5.3): deterministic mocap posing, proximity spheres and human events.

Performance: the full skeleton (FK + two-bone IK + gait) is evaluated on a fixed keyframe grid of
``KEY_DT`` = 5 ms and interpolated in between (positions linearly, orientations by normalised quaternion
lerp). The pose is therefore still a pure function of (seed, t, history) — the grid is anchored at t = 0 —
and costs a few tens of microseconds per physics step instead of milliseconds. Human motion is smooth
(the fastest event, the cough, rises over 80 ms), so the interpolation error is far below a millimetre
(measured in tests/test_human_animator.py).
"""
from __future__ import annotations

import bisect
import math
from collections import OrderedDict

import mujoco
import numpy as np

from .body import HUMAN_IDS, PEOPLE
from .kin import lerp, mat_to_quat, slerp_mat, smoothstep
from .scripts import ARM_LIFT_S, COUGH_S, NurseScript, idle_outside_pose, patient_pose, seed_params
from .spheres import Sphere, sphere_table

NURSE_SCRIPTS = ("iv_reach", "handover", "fast_lean", "idle_outside")
PATIENT_EVENTS = ("cough", "arm_lift")
KEY_DT = 0.005
BLEND_S = 0.6  # pose blend at the start of a nurse script (s)
_CACHE_MAX = 2048


def _quats_to_mats(q: np.ndarray) -> np.ndarray:
    w, x, y, z = q[:, 0], q[:, 1], q[:, 2], q[:, 3]
    R = np.empty((len(q), 3, 3))
    R[:, 0, 0] = 1 - 2 * (y * y + z * z)
    R[:, 0, 1] = 2 * (x * y - z * w)
    R[:, 0, 2] = 2 * (x * z + y * w)
    R[:, 1, 0] = 2 * (x * y + z * w)
    R[:, 1, 1] = 1 - 2 * (x * x + z * z)
    R[:, 1, 2] = 2 * (y * z - x * w)
    R[:, 2, 0] = 2 * (x * z - y * w)
    R[:, 2, 1] = 2 * (y * z + x * w)
    R[:, 2, 2] = 1 - 2 * (x * x + y * y)
    return R


def _blend_poses(A: dict, B: dict, a: float) -> dict:
    if a >= 1.0:
        return B
    return {k: (lerp(A[k][0], B[k][0], a), slerp_mat(A[k][1], B[k][1], a)) for k in B if k != "_state"}


class HumanAnimator:
    """Poses the humans as a pure function of (seed, t, script/trigger history).

    ``model`` may contain only a subset of the cast (e.g. ``attach_humans(spec, cast=("patient",))``);
    people not in the model are skipped.
    """

    def __init__(self, model: mujoco.MjModel, seed: int = 0):
        self.model = model
        self.seed = int(seed)
        self.sp = seed_params(self.seed)
        self._nurse_runs: list[tuple[float, NurseScript]] = []
        self._coughs: list[float] = []
        self._arm_lifts: list[float] = []
        self._cast: list[str] = []
        self._mocap_ids: dict[str, np.ndarray] = {}
        self._segs: dict[str, list[str]] = {}
        for who, person in PEOPLE.items():
            ids, segs = [], []
            for seg in person.segments:
                bid = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_BODY, f"{person.prefix}_{seg}")
                if bid < 0:
                    break
                mid = int(model.body_mocapid[bid])
                if mid < 0:
                    raise ValueError(f"body {person.prefix}_{seg} is not a mocap body")
                ids.append(mid)
                segs.append(seg)
            else:
                self._cast.append(who)
                self._mocap_ids[who] = np.asarray(ids, dtype=int)
                self._segs[who] = segs
        # sphere tables: segment index + local centre per sphere
        self._sph = {}
        for who in self._cast:
            tab = sphere_table(who)
            idx = {s: i for i, s in enumerate(self._segs[who])}
            self._sph[who] = (np.array([idx[s] for s, *_ in tab], dtype=int),
                              np.array([c for _, c, _, _ in tab], dtype=float),
                              np.array([r for _, _, r, _ in tab], dtype=float),
                              np.array([k for *_, k in tab], dtype=int),
                              [s for s, *_ in tab])
        self._keys: OrderedDict[int, dict] = OrderedDict()

    # ------------------------------------------------------------------ history
    @property
    def cast(self) -> tuple[str, ...]:
        return tuple(self._cast)

    def _invalidate(self):
        self._keys.clear()

    def start(self, script: str, t: float) -> float:
        """Start a nurse script at time t. If a previous script is still running at t, the new one is
        queued to start when it finishes (no teleport). Returns the actual start time."""
        if script not in NURSE_SCRIPTS:
            raise ValueError(f"unknown nurse script {script!r}; expected one of {NURSE_SCRIPTS}")
        if not math.isfinite(t):
            raise ValueError("t must be finite")
        t = float(t)
        changed = True
        while changed:
            changed = False
            for t0, run in self._nurse_runs:
                if t0 <= t < t0 + run.duration:
                    t = t0 + run.duration
                    changed = True
        self._nurse_runs.append((t, NurseScript(script, self.sp)))
        self._nurse_runs.sort(key=lambda x: x[0])
        self._invalidate()
        return t

    def trigger(self, kind: str, t: float) -> float:
        """Trigger a patient event ("cough" | "arm_lift") at time t. Returns t."""
        if not math.isfinite(t):
            raise ValueError("t must be finite")
        if kind == "cough":
            bisect.insort(self._coughs, float(t))
        elif kind == "arm_lift":
            bisect.insort(self._arm_lifts, float(t))
        else:
            raise ValueError(f"unknown patient event {kind!r}; expected one of {PATIENT_EVENTS}")
        self._invalidate()
        return float(t)

    def history(self) -> dict:
        return {"seed": self.seed, "nurse": [(t0, run.name) for t0, run in self._nurse_runs],
                "cough": list(self._coughs), "arm_lift": list(self._arm_lifts)}

    def nurse_busy(self, t: float) -> bool:
        return self._nurse_run_at(t)[1] is not None

    # ------------------------------------------------------------------ exact (keyframe) poses
    def _nurse_run_at(self, t: float):
        cur = None
        for t0, run in self._nurse_runs:
            if t0 <= t:
                cur = (t0, run)
            else:
                break
        if cur is None or t - cur[0] > cur[1].duration:
            return None, None
        return cur

    def exact_poses(self, t: float) -> dict:
        """{who: {segment: (pos_w[3], R_w[3x3])}}, evaluated exactly (no interpolation)."""
        out = {}
        if "patient" in self._cast:
            out["patient"] = patient_pose(t, self.sp, self._coughs, self._arm_lifts)
        if "nurse" in self._cast:
            t0, run = self._nurse_run_at(t)
            if run is None:
                p = self._rest_pose_before(t)
            else:
                p = run.pose(t - t0)
                if t - t0 < BLEND_S:
                    # continuity: blend from wherever the nurse was (idle, or the previous script's end)
                    p = _blend_poses(self._rest_pose_before(t0), p, smoothstep((t - t0) / BLEND_S))
            p.pop("_state", None)
            out["nurse"] = p
        return out

    def _rest_pose_before(self, t: float) -> dict:
        """Pose held while no script runs: the last finished script's final pose, else idle outside."""
        last = None
        for t0, run in self._nurse_runs:
            if t0 + run.duration <= t:
                last = run
        p = idle_outside_pose(t, self.sp) if last is None else last.pose(last.duration)
        p.pop("_state", None)
        return p

    def _key(self, k: int) -> dict:
        kf = self._keys.get(k)
        if kf is not None:
            self._keys.move_to_end(k)
            return kf
        P = self.exact_poses(k * KEY_DT)
        kf = {}
        for who in self._cast:
            segs = self._segs[who]
            pos = np.array([P[who][s][0] for s in segs])
            quat = np.array([mat_to_quat(P[who][s][1]) for s in segs])
            kf[who] = (pos, quat)
        self._keys[k] = kf
        if len(self._keys) > _CACHE_MAX:
            self._keys.popitem(last=False)
        return kf

    def _interp(self, t: float) -> dict:
        x = t / KEY_DT
        k0 = math.floor(x)
        a = x - k0
        A = self._key(k0)
        if a < 1e-9:
            return A
        B = self._key(k0 + 1)
        out = {}
        for who in self._cast:
            pa, qa = A[who]
            pb, qb = B[who]
            sgn = np.where(np.einsum("ij,ij->i", qa, qb) < 0.0, -1.0, 1.0)[:, None]
            q = qa * (1.0 - a) + qb * sgn * a
            q /= np.linalg.norm(q, axis=1)[:, None]
            out[who] = (pa * (1.0 - a) + pb * a, q)
        return out

    # ------------------------------------------------------------------ public API
    def apply(self, t: float, data: mujoco.MjData) -> None:
        """Write mocap_pos/mocap_quat of every human segment for time t (deterministic in t)."""
        I = self._interp(t)
        for who in self._cast:
            ids = self._mocap_ids[who]
            pos, quat = I[who]
            data.mocap_pos[ids] = pos
            data.mocap_quat[ids] = quat

    def poses(self, t: float) -> dict:
        """{who: {segment: (pos_w[3], R_w[3x3])}} as applied (interpolated) at time t."""
        I = self._interp(t)
        out = {}
        for who in self._cast:
            pos, quat = I[who]
            R = _quats_to_mats(quat)
            out[who] = {s: (pos[i], R[i]) for i, s in enumerate(self._segs[who])}
        return out

    def body_poses(self, t: float) -> dict:
        """{"<prefix>_<segment>": [x, y, z, qw, qx, qy, qz]} — the aegis.pose.v1 ``humans`` block."""
        I = self._interp(t)
        out = {}
        for who in self._cast:
            pos, quat = I[who]
            pref = PEOPLE[who].prefix
            for i, s in enumerate(self._segs[who]):
                out[f"{pref}_{s}"] = [float(v) for v in pos[i]] + [float(v) for v in quat[i]]
        return out

    def _centres(self, t: float) -> dict:
        I = self._interp(t)
        out = {}
        for who in self._cast:
            pos, quat = I[who]
            R = _quats_to_mats(quat)
            si, lc, _, _, _ = self._sph[who]
            out[who] = pos[si] + np.einsum("nij,nj->ni", R[si], lc)
        return out

    def spheres(self, t: float) -> list[Sphere]:
        """Proximity spheres (world frame); velocity = central difference over one keyframe interval."""
        c = self._centres(t)
        a = self._centres(t - 0.5 * KEY_DT)
        b = self._centres(t + 0.5 * KEY_DT)
        out = []
        for who in self._cast:
            _, _, r, kind, _ = self._sph[who]
            hid = HUMAN_IDS[who]
            v = (b[who] - a[who]) / KEY_DT
            for i in range(len(r)):
                out.append(Sphere(c[who][i], float(r[i]), v[i], hid, int(kind[i])))
        return out

    def sphere_segments(self) -> list[str]:
        """Segment body name of each sphere, aligned with ``spheres()``."""
        out = []
        for who in self._cast:
            pref = PEOPLE[who].prefix
            out += [f"{pref}_{s}" for s in self._sph[who][4]]
        return out

    # ------------------------------------------------------------------ events
    def events(self, t0: float, t1: float) -> list[dict]:
        """Human events with t in (t0, t1], sorted by time; kinds are contract §5.6 event kinds."""
        ev = []
        alias = {"human_enter": "nurse_enter", "human_reach_peak": "reach_peak", "human_exit": "nurse_exit"}
        for start, run in self._nurse_runs:
            for kind, rel in run.event_times():
                tt = start + rel
                if t0 < tt <= t1:
                    ev.append({"kind": kind, "alias": alias[kind], "t": tt, "human": "nurse", "script": run.name})
        for tt in self._coughs:
            if t0 < tt <= t1:
                ev.append({"kind": "cough", "alias": "cough", "t": tt, "human": "patient", "duration_s": COUGH_S})
        for tt in self._arm_lifts:
            if t0 < tt <= t1:
                ev.append({"kind": "arm_lift", "alias": "arm_lift", "t": tt, "human": "patient",
                           "duration_s": ARM_LIFT_S})
        ev.sort(key=lambda e: e["t"])
        return ev
