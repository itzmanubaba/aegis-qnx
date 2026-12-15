"""HumanAnimator (contract §5.3): deterministic mocap posing, proximity spheres and human events.

Performance: the full skeleton (FK + two-bone IK + gait) is evaluated on a fixed keyframe grid of
``KEY_DT`` = 10 ms and interpolated in between (positions by a Catmull-Rom cubic through four keys,
orientations by normalised quaternion lerp). The pose is therefore still a pure function of (seed, t, history) — the grid is anchored at t = 0 —
and costs a few tens of microseconds per physics step instead of milliseconds. Human motion is smooth
(the fastest event, the cough, rises over 80 ms); the interpolation error is measured in
tests/test_human.py::test_interpolation_error_small.
"""
from __future__ import annotations

import bisect
import math
from collections import OrderedDict

import mujoco
import numpy as np

from .body import HUMAN_IDS, PEOPLE
from .kin import lerp, mats_to_quats, slerp_mat, smoothstep
from .scripts import ARM_LIFT_S, COUGH_S, NurseScript, idle_outside_pose, patient_pose, seed_params
from .spheres import Sphere, sphere_table

NURSE_SCRIPTS = ("iv_reach", "handover", "fast_lean", "idle_outside")
PATIENT_EVENTS = ("cough", "arm_lift")
KEY_DT = 0.010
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
        self._iv_cache = {}
        self._baked: dict[int, dict] = {}
        self._all_ids = (np.concatenate([self._mocap_ids[w] for w in self._cast]) if self._cast
                         else np.zeros(0, dtype=int))

    # ------------------------------------------------------------------ history
    @property
    def cast(self) -> tuple[str, ...]:
        return tuple(self._cast)

    def _invalidate(self):
        self._keys.clear()
        self._baked.clear()
        self._iv_cache = {}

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

    def _make_key(self, k: int) -> dict:
        P = self.exact_poses(k * KEY_DT)
        kf = {}
        for who in self._cast:
            segs = self._segs[who]
            pos = np.array([P[who][s][0] for s in segs])
            quat = mats_to_quats(np.array([P[who][s][1] for s in segs]))
            kf[who] = (pos, quat)
        return kf

    def bake(self, t0: float, t1: float, processes: int = 8) -> int:
        """Precompute every keyframe in [t0, t1] in parallel worker processes (keys are pure functions of
        (seed, history, k), so the result is identical to computing them lazily). After baking,
        ``apply`` costs only the interpolation. Returns the number of keys baked. Re-baking is needed
        after a later ``start``/``trigger`` (they invalidate all keys)."""
        import concurrent.futures as cf
        ks = list(range(math.floor(t0 / KEY_DT) - 1, math.floor(t1 / KEY_DT) + 3))
        if processes <= 1 or len(ks) < 64:
            for k in ks:
                self._baked[k] = self._make_key(k)
            return len(ks)
        chunks = [ks[i::processes] for i in range(processes)]
        state = (self.seed, self.history(), tuple(self._cast), {w: list(v) for w, v in self._segs.items()})
        with cf.ProcessPoolExecutor(processes) as ex:
            for part in ex.map(_bake_chunk, [state] * len(chunks), chunks):
                self._baked.update(part)
        return len(ks)

    def _key(self, k: int) -> dict:
        kf = self._baked.get(k)
        if kf is not None:
            return kf
        kf = self._keys.get(k)
        if kf is not None:
            self._keys.move_to_end(k)
            return kf
        kf = self._make_key(k)
        self._keys[k] = kf
        if len(self._keys) > _CACHE_MAX:
            self._keys.popitem(last=False)
        return kf

    def _interval(self, k0: int):
        """Stacked keys k0-1..k0+2 for all people: (pos[4, N, 3], quat_b[N, 4], quat_c_aligned[N, 4])."""
        # Integrator: sphere_arrays() samples t-KEY_DT/2, t and t+KEY_DT/2, which straddle two key intervals, so a
        # one-entry cache recomputed the stacked keys on almost every call (0.3 ms per control step). Keep a few.
        iv = self._iv_cache.get(k0)
        if iv is not None:
            return iv
        keys = [self._key(k) for k in (k0 - 1, k0, k0 + 1, k0 + 2)]
        P = np.stack([np.concatenate([kf[w][0] for w in self._cast]) for kf in keys])
        qb = np.concatenate([keys[1][w][1] for w in self._cast])
        qc = np.concatenate([keys[2][w][1] for w in self._cast])
        qc = qc * np.where(np.einsum("ij,ij->i", qb, qc) < 0.0, -1.0, 1.0)[:, None]
        if len(self._iv_cache) >= 8:
            self._iv_cache.pop(next(iter(self._iv_cache)))
        iv = self._iv_cache[k0] = (P, qb, qc)
        return iv

    def _interp_flat(self, t: float):
        """(pos[N, 3], quat[N, 4]) for all segments of the cast in order. Positions: Catmull-Rom cubic
        through keys k-1..k+2; orientations: normalised lerp between keys k and k+1."""
        x = t / KEY_DT
        k0 = math.floor(x)
        a = x - k0
        P, qb, qc = self._interval(k0)
        a2, a3 = a * a, a * a * a
        w = np.array([-0.5 * a3 + a2 - 0.5 * a, 1.5 * a3 - 2.5 * a2 + 1.0,
                      -1.5 * a3 + 2.0 * a2 + 0.5 * a, 0.5 * a3 - 0.5 * a2])
        pos = np.tensordot(w, P, axes=1)
        q = qb * (1.0 - a) + qc * a
        q /= np.sqrt((q * q).sum(axis=1))[:, None]
        return pos, q

    def _interp(self, t: float) -> dict:
        pos, q = self._interp_flat(t)
        out, i = {}, 0
        for who in self._cast:
            n = len(self._segs[who])
            out[who] = (pos[i:i + n], q[i:i + n])
            i += n
        return out

    # ------------------------------------------------------------------ public API
    def apply(self, t: float, data: mujoco.MjData) -> None:
        """Write mocap_pos/mocap_quat of every human segment for time t (deterministic in t)."""
        pos, q = self._interp_flat(t)
        data.mocap_pos[self._all_ids] = pos
        data.mocap_quat[self._all_ids] = q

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

    def _sphere_tables(self):
        """Flat (segment index into the cast-wide pose arrays, local centre, r, kind, human id) of every sphere."""
        tab = getattr(self, "_sph_flat", None)
        if tab is None:
            gi, lc, r, kind, hid, off = [], [], [], [], [], 0
            for who in self._cast:
                si, lci, ri, ki, _ = self._sph[who]
                gi.append(si + off)
                lc.append(lci)
                r.append(np.asarray(ri, float))
                kind.append(np.asarray(ki, int))
                hid.append(np.full(len(ri), HUMAN_IDS[who], int))
                off += len(self._segs[who])
            cat = (lambda xs, shape: np.concatenate(xs) if xs else np.zeros(shape))
            tab = (cat(gi, 0).astype(int), cat(lc, (0, 3)), cat(r, 0), cat(kind, 0).astype(int),
                   cat(hid, 0).astype(int))
            self._sph_flat = tab
        return tab

    def _centres_flat(self, t: float) -> np.ndarray:
        gi, lc, _, _, _ = self._sphere_tables()
        pos, quat = self._interp_flat(t)
        R = _quats_to_mats(quat[gi])
        return pos[gi] + np.einsum("nij,nj->ni", R, lc)

    def sphere_arrays(self, t: float):
        """The same spheres as :meth:`spheres` as arrays ``(C[N,3], R[N], V[N,3], human_id[N], kind[N])``.
        Integrator (merge): the World calls this once per control step at 500 Hz; building ``Sphere`` tuples
        person by person cost ~2 ms per call there. Values equal ``spheres(t)`` (checked in human tests)."""
        gi, lc, r, kind, hid = self._sphere_tables()
        # the three samples in one batched rotation (same arithmetic as _centres_flat per sample)
        poses = [self._interp_flat(x) for x in (t, t - 0.5 * KEY_DT, t + 0.5 * KEY_DT)]
        n = len(gi)
        R = _quats_to_mats(np.concatenate([q[gi] for _, q in poses]))
        P = np.concatenate([p[gi] for p, _ in poses])
        C = P + np.einsum("nij,nj->ni", R, np.concatenate([lc, lc, lc]))
        c, a, b = C[:n], C[n:2 * n], C[2 * n:]
        return c, r.copy(), (b - a) / KEY_DT, hid.copy(), kind.copy()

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


class _PoseOnly(HumanAnimator):
    """HumanAnimator without a MuJoCo model (worker processes of ``bake``)."""

    def __init__(self, seed, history, cast, segs):  # noqa: D401 - deliberately skips the model lookup
        self.model = None
        self.seed = int(seed)
        self.sp = seed_params(self.seed)
        self._nurse_runs = [(t0, NurseScript(name, self.sp)) for t0, name in history["nurse"]]
        self._coughs = list(history["cough"])
        self._arm_lifts = list(history["arm_lift"])
        self._cast = list(cast)
        self._segs = segs
        self._keys = OrderedDict()
        self._baked = {}


def _bake_chunk(state, ks):
    seed, history, cast, segs = state
    p = _PoseOnly(seed, history, cast, segs)
    return {k: p._make_key(k) for k in ks}
