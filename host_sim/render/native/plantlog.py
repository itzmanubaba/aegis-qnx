"""Read recorded runs into a :class:`Track` the renderer can sample at any time.

Two inputs are supported (contract §5.5, §10.3):

* a run directory ``RUN/`` with ``plantlog/plantlog_*.npz`` (100 Hz chunks), ``events.jsonl`` and ``manifest.json``;
* a frames file ``*.jsonl`` (the §10.3 fixture format: world manifest first, then ``aegis.pose.v1`` /
  ``aegis.telem.v2`` / ``aegis.event.v1`` frames).

The plantlog key names are not fixed by the contract text ("t,q,dq,tau_ai,tau_safe,qnx state,reasons,forces,spheres
per twin"). This reader uses the names in :data:`PLANTLOG_KEYS` and fails loudly, listing what it found, when a
required one is missing; render-native's request file asks scenarios to write exactly these names.

Nothing here invents samples. :meth:`Track.sample` either returns the latest sample at or before ``t`` (``interp=
"hold"``) or linearly interpolates the continuous channels between the two neighbouring samples (``"linear"``);
discrete channels (state, role, reasons, flags) are always held. Which mode was used goes into the sidecar.
"""
from __future__ import annotations

import bisect
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

# contract §4.7 state codes and §4.8 reason bits (names are the JSON strings)
STATE_NAMES = {0: "INIT", 1: "NOMINAL", 2: "CBF_CLAMPED", 3: "WATCHDOG", 4: "FAILOVER", 5: "ESTOP",
               6: "SENSOR_FAULT", 7: "POLICY_FAULT", 8: "HUMAN_SLOW", 9: "PROTECTIVE_STOP", 10: "FORCE_LIMIT",
               11: "RECOVERY", 12: "INFEASIBLE"}
ROLE_NAMES = {0: "NONE", 1: "PRIMARY", 2: "SHADOW"}
REASON_BITS = ["CLAMP_JOINT_POS", "CLAMP_JOINT_VEL", "TORQUE_SAT", "HEAD_NOGO", "PATIENT_BODY", "FORCE_SOFT",
               "FORCE_HARD", "SSM_SLOW", "SSM_STOP", "HUMAN_SENSOR_LOST", "POLICY_STALE", "POLICY_NONFINITE",
               "POLICY_SESSION_NEW", "STATE_NONFINITE", "STATE_IMPLAUSIBLE", "ESTOP_LATCHED", "INFEASIBLE",
               "RECOVERY_RAMP", "PROMOTED", "OOD_FLAG", "SCRIPTED_POLICY", "PAYLOAD_DECLARED",
               "FAULT_INJECTION_FLAG", "PLANT_SESSION_CHANGED"]
CLAMP_MASK = 0x7F  # bits 0-6: "A clamp glow is drawn only when bits 0-6 are set" (§4.8)

PLANTLOG_KEYS = {
    "required": ["t", "P_q"],
    "optional": ["P_dq", "P_tau_ai", "P_tau_safe", "P_probe_force_n", "P_violated",
                 "U_q", "U_dq", "U_tau", "U_probe_force_n", "U_violated",
                 "qnx_state", "qnx_role", "qnx_reasons", "qnx_epoch", "qnx_clamp",
                 "humans_names", "humans_pose", "faults_active"],
}
CONT = ("q", "dq", "tau_ai", "tau_safe", "tau", "probe_force_n")


class PlantlogError(ValueError):
    pass


def reasons_to_names(mask: int) -> list[str]:
    return [n for i, n in enumerate(REASON_BITS) if mask >> i & 1]


def _names(arr, table) -> list[str]:
    a = np.asarray(arr)
    if a.dtype.kind in "iu":
        return [table.get(int(x), "UNKNOWN") for x in a]
    return [str(x) for x in a]


@dataclass
class Sample:
    t: float
    twins: dict[str, dict]
    state: str
    role: str
    reasons: list[str]
    clamp: list[bool] | None
    epoch: int | None
    humans: dict[str, np.ndarray]
    faults: list[str]
    index: int


@dataclass
class Track:
    t: np.ndarray
    twins: dict[str, dict[str, np.ndarray]]
    state: list[str]
    role: list[str]
    reasons: np.ndarray | None = None
    clamp: np.ndarray | None = None
    epoch: np.ndarray | None = None
    humans_names: list[str] = field(default_factory=list)
    humans_pose: np.ndarray | None = None
    events: list[dict] = field(default_factory=list)
    fault_windows: list[tuple[str, float, float]] = field(default_factory=list)
    manifest: dict = field(default_factory=dict)
    run_id: str = "unknown"
    inputs: list[dict] = field(default_factory=list)
    source_kind: str = "plantlog"

    @property
    def n_joints(self) -> int:
        return int(self.twins["P"]["q"].shape[1])

    @property
    def t0(self) -> float:
        return float(self.t[0])

    @property
    def t1(self) -> float:
        return float(self.t[-1])

    def faults_at(self, t: float) -> list[str]:
        return sorted({n for n, a, b in self.fault_windows if a <= t < b})

    def sample(self, t: float, interp: str = "hold") -> Sample:
        if interp not in ("hold", "linear"):
            raise ValueError(f"interp must be hold|linear, got {interp!r}")
        n = len(self.t)
        i = max(0, min(n - 1, bisect.bisect_right(self.t, t) - 1))
        j = min(n - 1, i + 1)
        a = 0.0
        if interp == "linear" and j != i and self.t[j] > self.t[i] and t > self.t[i]:
            a = min(1.0, (t - self.t[i]) / (self.t[j] - self.t[i]))
        twins = {}
        for tw, ch in self.twins.items():
            d = {}
            for k, v in ch.items():
                if k in CONT:
                    d[k] = v[i] if a == 0.0 else (1 - a) * v[i] + a * v[j]
                else:
                    d[k] = v[i]
            twins[tw] = d
        humans = {}
        if self.humans_pose is not None:
            hp = self.humans_pose[i] if a == 0.0 else _lerp_pose(self.humans_pose[i], self.humans_pose[j], a)
            humans = {nm: hp[k] for k, nm in enumerate(self.humans_names)}
        return Sample(t=float(t), twins=twins, state=self.state[i], role=self.role[i],
                      reasons=reasons_to_names(int(self.reasons[i])) if self.reasons is not None else [],
                      clamp=[bool(x) for x in self.clamp[i]] if self.clamp is not None else None,
                      epoch=int(self.epoch[i]) if self.epoch is not None else None,
                      humans=humans, faults=self.faults_at(t), index=i)

    def state_segments(self) -> list[tuple[float, float, str]]:
        """Maximal constant-state intervals, for the timeline strip."""
        segs, start = [], 0
        for k in range(1, len(self.state) + 1):
            if k == len(self.state) or self.state[k] != self.state[start]:
                end = float(self.t[k]) if k < len(self.t) else float(self.t[-1])
                segs.append((float(self.t[start]), end, self.state[start]))
                start = k
        return segs


def _lerp_pose(a: np.ndarray, b: np.ndarray, w: float) -> np.ndarray:
    out = (1 - w) * a + w * b
    q = out[..., 3:7]
    q /= np.maximum(np.linalg.norm(q, axis=-1, keepdims=True), 1e-12)
    return out


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


def _read_events(p: Path) -> list[dict]:
    if not p.exists():
        return []
    out = []
    for line in p.read_text().splitlines():
        if line.strip():
            out.append(json.loads(line))
    return out


def fault_windows(events: list[dict], t_end: float) -> list[tuple[str, float, float]]:
    """fault_start/fault_end pairs -> (name, t0, t1). An unclosed fault runs to the end of the log."""
    open_: dict[str, float] = {}
    wins = []
    for e in sorted(events, key=lambda e: (e.get("sim_t") or 0.0, e.get("id") or 0)):
        kind, det = e.get("kind"), e.get("detail") or {}
        name = det.get("name") or det.get("fault")
        if not name:
            continue
        if kind == "fault_start":
            open_[name] = float(e["sim_t"])
        elif kind == "fault_end" and name in open_:
            wins.append((name, open_.pop(name), float(e["sim_t"])))
    wins += [(n, t0, t_end) for n, t0 in open_.items()]
    return sorted(wins, key=lambda w: w[1])


def load_run(path: str | Path) -> Track:
    p = Path(path)
    if p.is_file() and p.suffix == ".jsonl":
        return load_frames_jsonl(p)
    if not p.is_dir():
        raise PlantlogError(f"{p}: not a run directory or .jsonl frames file")
    chunks = sorted((p / "plantlog").glob("plantlog_*.npz"))
    if not chunks:
        raise PlantlogError(f"{p}/plantlog/plantlog_*.npz: no chunks found")
    parts: dict[str, list[np.ndarray]] = {}
    inputs = []
    for c in chunks:
        with np.load(c, allow_pickle=False) as z:
            for k in z.files:
                parts.setdefault(k, []).append(z[k])
        inputs.append({"path": str(c), "sha256": _sha256(c)})
    missing = [k for k in PLANTLOG_KEYS["required"] if k not in parts]
    if missing:
        raise PlantlogError(f"plantlog missing required keys {missing}; found {sorted(parts)}")
    static = {"humans_names"}
    arr = {k: (v[0] if k in static else np.concatenate(v, axis=0)) for k, v in parts.items()}
    t = arr["t"].astype(np.float64)
    if t.ndim != 1 or len(t) < 2 or not np.all(np.diff(t) > 0):
        raise PlantlogError("plantlog 't' must be 1-D, strictly increasing, with at least 2 samples")
    twins: dict[str, dict] = {}
    for tw in ("P", "U"):
        ch = {k[2:]: arr[k] for k in arr if k.startswith(tw + "_")}
        if ch:
            twins[tw] = ch
    for tw, ch in twins.items():
        for k, v in ch.items():
            if len(v) != len(t):
                raise PlantlogError(f"{tw}_{k} has {len(v)} rows, t has {len(t)}")
            if k in CONT and not np.all(np.isfinite(v)):
                raise PlantlogError(f"{tw}_{k} contains non-finite values; refusing to render them")
    n = len(t)
    state = _names(arr["qnx_state"], STATE_NAMES) if "qnx_state" in arr else ["UNKNOWN"] * n
    role = _names(arr["qnx_role"], ROLE_NAMES) if "qnx_role" in arr else ["UNKNOWN"] * n
    manifest_p = p / "manifest.json"
    manifest = json.loads(manifest_p.read_text()) if manifest_p.exists() else {}
    if manifest_p.exists():
        inputs.append({"path": str(manifest_p), "sha256": _sha256(manifest_p)})
    events = _read_events(p / "events.jsonl")
    if (p / "events.jsonl").exists():
        inputs.append({"path": str(p / "events.jsonl"), "sha256": _sha256(p / "events.jsonl")})
    tr = Track(t=t, twins=twins, state=state, role=role,
               reasons=arr["qnx_reasons"].astype(np.uint64) if "qnx_reasons" in arr else None,
               clamp=arr["qnx_clamp"].astype(bool) if "qnx_clamp" in arr else None,
               epoch=arr["qnx_epoch"] if "qnx_epoch" in arr else None,
               humans_names=[str(x) for x in arr["humans_names"]] if "humans_names" in arr else [],
               humans_pose=arr["humans_pose"].astype(np.float64) if "humans_pose" in arr else None,
               events=events, manifest=manifest, run_id=str(manifest.get("run_id") or p.name), inputs=inputs,
               source_kind="plantlog")
    tr.fault_windows = fault_windows(events, tr.t1)
    return tr


def load_frames_jsonl(p: Path) -> Track:
    """§10.3 fixture: first line = world manifest, then pose/telem/event frames (any order by seq)."""
    lines = [json.loads(x) for x in p.read_text().splitlines() if x.strip()]
    if not lines:
        raise PlantlogError(f"{p}: empty")
    manifest = lines[0] if str(lines[0].get("schema", "")).startswith("aegis.world.manifest") else {}
    poses = [f for f in lines if f.get("schema") == "aegis.pose.v1"]
    telems = [f for f in lines if f.get("schema") == "aegis.telem.v2"]
    events = [f for f in lines if f.get("schema") == "aegis.event.v1"]
    if len(poses) < 2:
        raise PlantlogError(f"{p}: fewer than 2 aegis.pose.v1 frames")
    poses.sort(key=lambda f: f["sim_t"])
    telems.sort(key=lambda f: f["sim_t"])
    t = np.array([f["sim_t"] for f in poses], dtype=np.float64)
    keep = np.concatenate([[True], np.diff(t) > 0])
    poses = [f for f, k in zip(poses, keep) if k]
    t = t[keep]
    twins: dict[str, dict] = {}
    for tw in ("P", "U"):
        if all(tw in f.get("twins", {}) for f in poses):
            twins[tw] = {"q": np.array([f["twins"][tw]["q"] for f in poses], dtype=np.float64)}
            pf = [f["twins"][tw].get("probe_force_n") for f in poses]
            if all(isinstance(x, (int, float)) for x in pf):
                twins[tw]["probe_force_n"] = np.array(pf, dtype=np.float64)
    if "P" not in twins:
        raise PlantlogError(f"{p}: pose frames carry no P twin")
    # discrete QNX channels come from telem frames, held at the latest telem at or before each pose frame
    tt = [f["sim_t"] for f in telems]
    state, role, reasons = [], [], []
    for ts in t:
        k = bisect.bisect_right(tt, ts) - 1
        q = telems[k]["qnx"] if k >= 0 else {}
        state.append(q.get("state") or "UNKNOWN")
        role.append(q.get("role") or "UNKNOWN")
        m = 0
        for nm in q.get("reasons") or []:
            if nm in REASON_BITS:
                m |= 1 << REASON_BITS.index(nm)
        reasons.append(m)
    hn = sorted({b for f in poses for b in (f.get("humans") or {})})
    hp = None
    if hn and all(set(f.get("humans") or {}) == set(hn) for f in poses):
        hp = np.array([[f["humans"][b] for b in hn] for f in poses], dtype=np.float64)
    tr = Track(t=t, twins=twins, state=state, role=role, reasons=np.array(reasons, dtype=np.uint64),
               humans_names=hn if hp is not None else [], humans_pose=hp, events=events, manifest=manifest,
               run_id=str(manifest.get("run_id") or (poses[0].get("run_id")) or p.stem),
               inputs=[{"path": str(p), "sha256": _sha256(p)}], source_kind="frames_jsonl")
    tr.fault_windows = fault_windows(events, tr.t1)
    return tr
