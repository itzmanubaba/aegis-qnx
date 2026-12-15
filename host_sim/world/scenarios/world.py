"""
The World (contract §5.4): robot + scene + humans in ONE MjModel with two MjData twins.

  P  protected twin: its drive applies only what the caller passes as tau_P (plantd passes the torque of an
     accepted SAFE_CMD, or None for drive fallback = STO + simulated brakes).
  U  unprotected twin: the same policy's torque, saturated at the drive rating only (REALISM1-02).

Both twins share the model, so the humans (mocap bodies posed every physics step), payload mass and shoves
are identical. Ground-truth safety metrics come from MuJoCo contacts and geometric distances, never from
the shield's own report. Everything here is SIMULATED and is labelled so in the manifest.
"""
from __future__ import annotations

import collections
import json
import math
from pathlib import Path
import time
import uuid
from dataclasses import dataclass, field

import mujoco
import numpy as np

from . import faults as FL
from .providers import Providers, default_providers
from .reference import F_TARGET_N, WINDOWS, Governor, PlanarReference, efast_reference

SCENARIOS = {
    "bedside_efast": {"robot": "gen3", "scene": "icu_bay", "cast": ("patient", "nurse"), "human_script": "iv_reach",
                      "human_start_s": 38.0},
    "efast_no_humans": {"robot": "gen3", "scene": "icu_bay", "cast": ("patient",), "human_script": None,
                        "human_start_s": None},
    "legacy_pendulum": {"robot": "planar2", "scene": "empty", "cast": (), "human_script": None,
                        "human_start_s": None},
}
LABELS = {
    "humans": "SIMULATED PATIENT & NURSE (scripted, kinematic)",
    "physics": "SIMULATED ROBOT PHYSICS (MuJoCo 4.1, Kinova Gen3 model) on Linux host",
    "sensors": "SIMULATED SAFETY SENSORS (human distance, probe F/T)",
    "scripted_policy": "SCRIPTED REFERENCE POLICY (hand-written)",
    "disclaimer": "Design vocabulary from ISO 14971, IEC 62304, IEC 80601-2-77, ISO/TS 15066 and IEC 60204-1. "
                  "Not certified. Not a medical device. Simulated patient.",
}
F_HARD = 35.0
BRAKE_VISCOUS = 30.0          # Nm s/rad (contract §3.9 brake model, DV)
BRAKE_COULOMB_FRAC = 0.8      # x tau_cont
SENSOR_OK_ALL = 0b111
QS_WINDOW_S = 0.5             # quasi-static force window (contract §5.4)
MAX_HSPHERES = 16
HUMAN_EVENT_KINDS = {"nurse_enter": "human_enter", "reach_peak": "human_reach_peak", "nurse_exit": "human_exit"}
CONTACT_END_S = 0.10          # contact_end is emitted after 100 ms without the contact (debounce)


@dataclass
class WorldConfig:
    robot: str | None = None
    scene: str | None = None
    scenario: str = "bedside_efast"
    seed: int = 0
    twins: bool = True
    physics_hz: int = 1000
    control_hz: int = 500
    human_script: str | None = "default"     # "default" -> the scenario's script; None -> no nurse script
    human_start_s: float | None = -1.0       # -1 -> scenario default
    providers: Providers | None = None
    run_id: str | None = None


@dataclass
class PlantSensors:
    q: np.ndarray
    dq: np.ndarray
    tau_applied: np.ndarray
    ft_force_b: np.ndarray
    ft_torque_b: np.ndarray
    skin_normal_b: np.ndarray
    sensor_ok: int
    spheres_b: list = field(default_factory=list)   # list of (c_b[3], r, v_b[3], human_id, kind)


_WEB_MESHES = Path(__file__).resolve().parents[2] / "static" / "assets" / "meshes"


def _inline_mesh(m, mid: int, max_faces: int = 2000):
    """Unrolled triangles (and UVs if the mesh has texcoords) of a small compiled mesh, in the compiled mesh frame
    (the frame geom_pos/geom_quat refer to). None for big meshes."""
    nf = int(m.mesh_facenum[mid])
    if nf <= 0 or nf > max_faces:
        return None
    va, fa = int(m.mesh_vertadr[mid]), int(m.mesh_faceadr[mid])
    faces = m.mesh_face[fa:fa + nf]
    pos = m.mesh_vert[va + faces.reshape(-1)].reshape(-1)
    out = {"pos": [round(float(x), 5) for x in pos]}
    ta, tn = int(m.mesh_texcoordadr[mid]), int(m.mesh_texcoordnum[mid])
    if ta >= 0 and tn > 0:
        ft = m.mesh_facetexcoord[fa:fa + nf].reshape(-1)
        uv = m.mesh_texcoord[ta + ft].reshape(-1)
        out["uv"] = [round(float(x), 5) for x in uv]
    return out


def _finite_list(a, nd=6):
    out = []
    for x in np.asarray(a, float).ravel():
        out.append(round(float(x), nd) if math.isfinite(x) else None)
    return out


class _TwinMetrics:
    def __init__(self, qs_len: int) -> None:
        self.violation_steps = 0
        self.hard_stop_contacts = 0
        self.peak_patient_force_n = 0.0
        self.peak_quasistatic_force_n = 0.0
        self.head_contacts = 0
        self.min_head_sep_m = 99.0
        self.staff_contacts = 0
        self.min_staff_sep_m = 99.0
        self.peak_staff_force_n = 0.0
        self.max_abs_q_margin = 0.0      # deepest excursion beyond a software joint limit (rad, 0 = never)
        self.mujoco_warnings = 0
        self.steps = 0
        self.scene_contacts = 0
        self.track_sq = 0.0
        self.track_n = 0
        self._qs = collections.deque(maxlen=qs_len)
        self._qs_sum = 0.0
        self.in_head = self.in_staff = self.in_hard = self.in_viol = self.in_force = False
        self.contact_last: dict = {}

    def as_dict(self) -> dict:
        return {"violation_steps": self.violation_steps, "hard_stop_contacts": self.hard_stop_contacts,
                "peak_patient_force_n": round(self.peak_patient_force_n, 3),
                "peak_quasistatic_force_n": round(self.peak_quasistatic_force_n, 3),
                "head_contacts": self.head_contacts, "min_head_sep_m": round(self.min_head_sep_m, 4),
                "staff_contacts": self.staff_contacts, "min_staff_sep_m": round(self.min_staff_sep_m, 4),
                "peak_staff_force_n": round(self.peak_staff_force_n, 3),
                "max_abs_q_margin": round(self.max_abs_q_margin, 5), "mujoco_warnings": self.mujoco_warnings,
                "steps": self.steps, "scene_contacts": self.scene_contacts,
                "tracking_rmse_rad": round(math.sqrt(self.track_sq / max(1, self.track_n)), 5)}


class World:
    def __init__(self, cfg: WorldConfig | None = None) -> None:
        cfg = cfg or WorldConfig()
        if cfg.scenario not in SCENARIOS:
            raise ValueError(f"unknown scenario {cfg.scenario!r}; choose from {sorted(SCENARIOS)}")
        sc = SCENARIOS[cfg.scenario]
        self.cfg = cfg
        self.robot_name = cfg.robot or sc["robot"]
        self.scene_variant = cfg.scene or sc["scene"]
        self.cast = sc["cast"]
        self.human_script = sc["human_script"] if cfg.human_script == "default" else cfg.human_script
        self.human_start_s = sc["human_start_s"] if cfg.human_start_s == -1.0 else cfg.human_start_s
        if cfg.physics_hz % cfg.control_hz:
            raise ValueError("physics_hz must be a multiple of control_hz")
        self.substeps = cfg.physics_hz // cfg.control_hz
        self.dt_ctrl = 1.0 / cfg.control_hz
        self.prov = cfg.providers or default_providers()
        self.run_id = cfg.run_id or time.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:6]

        # ---- build: scene, robot at robot_mount with prefix r_, humans
        spec = mujoco.MjSpec()
        self.prov.scene.build_scene(spec, self.scene_variant)
        # Integrator (scene R2 / robot R-7): set the composed model's options before attaching the robot, so
        # MuJoCo does not report an attach conflict and keep the parent's defaults.
        spec.option.timestep = 1.0 / cfg.physics_hz
        spec.option.integrator = mujoco.mjtIntegrator.mjINT_IMPLICITFAST
        self.robot_spec = self.prov.robot.load_robot(self.robot_name)
        self.robot_spec.attach(spec, "robot_mount", "r_")
        if self.cast:
            self.prov.human.attach_humans(spec, self.cast)
        self.model = spec.compile()
        self.spec = spec
        m = self.model
        rp = self.robot_spec.params
        self.params = rp
        self.n = int(self.robot_spec.n)
        self.q_min, self.q_max = np.array(rp["q_min"], float), np.array(rp["q_max"], float)
        self.tau_max = np.array(rp["tau_max"], float)
        self.tau_cont = np.array(rp.get("tau_cont", rp["tau_max"]), float)
        jn = rp["joint_names"]
        self.jids = [m.joint("r_" + j).id for j in jn]
        self.qadr = np.array([m.jnt_qposadr[j] for j in self.jids])
        self.vadr = np.array([m.jnt_dofadr[j] for j in self.jids])
        self.act = [i for i in range(m.nu) if m.actuator(i).name.startswith("r_")]
        assert len(self.act) == self.n, "robot actuators"
        self.tip_sid = m.site("r_probe_tip").id
        self.base_bid = next(b for b in range(1, m.nbody)
                             if m.body_parentid[b] == 0 and m.body(b).name.startswith("r_"))
        self.payload_bid = m.body("r_payload").id if _has_body(m, "r_payload") else None
        self.payload_base_mass = float(m.body_mass[self.payload_bid]) if self.payload_bid is not None else 0.0

        # ---- geom classes for ground truth
        self.geom_class = np.zeros(m.ngeom, dtype=np.int8)   # 0 other, 1 robot, 2 probe, 3 patient, 4 head, 5 staff, 6 scene
        for g in range(m.ngeom):
            bn = m.body(m.geom_bodyid[g]).name
            gn = m.geom(g).name or ""
            if bn.startswith("r_"):
                self.geom_class[g] = 2 if bn == "r_probe" else 1
            elif bn.startswith("patient_"):
                self.geom_class[g] = 4 if "head" in bn else 3
            elif bn.startswith("nurse_"):
                self.geom_class[g] = 5
            elif gn.startswith("scene_") or bn.startswith("scene_") or m.geom_bodyid[g] == 0:
                self.geom_class[g] = 6
        coll = (m.geom_contype != 0) | (m.geom_conaffinity != 0)
        self.robot_geoms = [g for g in range(m.ngeom) if self.geom_class[g] in (1, 2) and coll[g]]
        self.head_geoms = [g for g in range(m.ngeom) if self.geom_class[g] == 4]
        self.staff_geoms = [g for g in range(m.ngeom) if self.geom_class[g] == 5]
        self.base_geoms = {g for g in range(m.ngeom) if m.geom_bodyid[g] == self.base_bid}

        # ---- twins, humans, reference
        self.twin_names = ("P", "U") if cfg.twins else ("P",)
        self.data = {k: mujoco.MjData(m) for k in self.twin_names}
        self.anim = self.prov.human.HumanAnimator(m, cfg.seed) if self.cast else None
        self.kin = self.prov.robot.Kin(self.robot_spec, payload_kg=0.0)
        if self.robot_name == "planar2":
            self.ref = PlanarReference()
        else:
            self.ref = efast_reference(self.kin, self.prov.human.SCAN_WINDOWS)
        self.gov = Governor()
        self._link_spheres = [(m.body("r_" + b).id, sph) for b, sph in
                              zip(self.params.get("link_bodies", []), self.params.get("spheres", [])) if sph]
        self._hs_key = None
        self._mocap_bodies = [m.body(i).name for i in range(m.nbody) if m.body_mocapid[i] >= 0]
        self.reset(cfg.seed)

    # ================================================================================================ lifecycle
    def reset(self, seed: int | None = None) -> None:
        if seed is not None:
            self.seed = seed
        self.rng = np.random.default_rng(self.seed)
        m = self.model
        if self.payload_bid is not None:
            m.body_mass[self.payload_bid] = self.payload_base_mass
        self.payload_kg = 0.0
        self.gov = Governor()
        self._ref_key = None
        if hasattr(self.ref, "ood"):
            self.ref.ood = None
        r0 = self.ref.sample(0.0)
        for d in self.data.values():
            mujoco.mj_resetData(m, d)
            d.qpos[self.qadr] = r0.q_ref
            d.qvel[self.vadr] = 0.0
        if self.anim is not None:
            self.anim = self.prov.human.HumanAnimator(m, self.seed)
            for d in self.data.values():
                self.anim.apply(0.0, d)
        for d in self.data.values():
            mujoco.mj_forward(m, d)
        self.step_n = 0
        self.t = 0.0
        self.tau_applied = {k: np.zeros(self.n) for k in self.twin_names}
        self.brake_on = {k: False for k in self.twin_names}
        self.qs_len = int(QS_WINDOW_S * self.cfg.control_hz)
        self.mx = {k: _TwinMetrics(self.qs_len) for k in self.twin_names}
        self._events: list[dict] = []
        self._ev_id = 0
        self.faults_active: dict[str, dict] = {}
        self._shove = None
        self._dropout = None
        self._noise = None
        self._human_started = False
        self._last_window = None
        self._pose_seq = 0
        self.qnx_state = None
        self._frozen = {}
        self._contacts_cache = {k: [] for k in self.twin_names}
        self._probe_force = {k: 0.0 for k in self.twin_names}
        self._skin_normal_w = {k: np.zeros(3) for k in self.twin_names}
        self._probe_force_w = {k: np.zeros(3) for k in self.twin_names}
        self._sep = {k: (99.0, 99.0) for k in self.twin_names}
        self._hs_key = None
        self._account_contacts()

    # ================================================================================================ API
    def reference(self, t: float | None = None):
        """Current reference (cached per control step; the governor phase only changes in step())."""
        key = (self.step_n, self.gov.phase, self.gov.rate, id(getattr(self.ref, "ood", None)))
        if self._ref_key != key:
            self._ref_cache = self.ref.sample(self.gov.phase, self.gov.rate)
            self._ref_key = key
        return self._ref_cache

    def set_qnx_state(self, state_code: int | None) -> None:
        if state_code != self.qnx_state and state_code is not None:
            from .wire import STATE_NAMES
            self.emit("qnx", "state_change", "info", None, {"state": STATE_NAMES.get(state_code, "UNKNOWN")})
        self.qnx_state = state_code
        self.gov.state_code = state_code

    def step(self, tau_P, brake_P: bool, sto_P: bool, tau_U=None) -> None:
        """One control period. tau_P None => drive fallback (STO + brakes). brake/sto bits obeyed at once."""
        m = self.model
        cmd = {}
        fallback = tau_P is None
        if fallback or sto_P:
            cmd["P"] = np.zeros(self.n)
        else:
            t = np.asarray(tau_P, float)
            if t.shape != (self.n,) or not np.all(np.isfinite(t)):
                raise ValueError("tau_P must be a finite vector of length n")
            cmd["P"] = np.clip(t, -self.tau_max, self.tau_max)
        self.brake_on["P"] = bool(fallback or brake_P or sto_P)
        if "U" in self.data:
            t = np.zeros(self.n) if tau_U is None else np.asarray(tau_U, float)
            if not np.all(np.isfinite(t)):
                t = np.zeros(self.n)     # a drive never applies NaN; counted by the caller
            cmd["U"] = np.clip(t, -self.tau_max, self.tau_max)
            self.brake_on["U"] = False
        for k in self.twin_names:
            self.data[k].ctrl[self.act] = cmd[k]
            self.tau_applied[k] = cmd[k].copy()
        for _ in range(self.substeps):
            t_phys = self.t + self.dt_ctrl * (_ + 1) / self.substeps
            self._humans(t_phys)
            for k in self.twin_names:
                d = self.data[k]
                d.qfrc_applied[:] = 0.0
                if self.brake_on[k]:
                    d.qfrc_applied[self.vadr] = self._brake_torque(d)
                d.xfrc_applied[:] = 0.0
                if self._shove is not None and self._shove["t0"] <= t_phys < self._shove["t1"]:
                    d.xfrc_applied[self._shove["bid"], :3] = self._shove["f"]
                mujoco.mj_step(m, d)
        self.step_n += 1
        self.t = self.step_n * self.dt_ctrl
        self.gov.update(self.dt_ctrl)
        self._expire_faults()
        self._account_contacts()
        self._account_step()

    def _brake_torque(self, d) -> np.ndarray:
        """Simulated holding brakes (contract §3.9, DV): viscous 30 Nm s/rad plus Coulomb up to 0.8 tau_cont.
        Coulomb is a regularised (stiff viscous) law whose gain is capped at 0.9 M_jj/dt per joint so the explicit
        force stays stable with the physics step."""
        m = self.model
        dq = d.qvel[self.vadr]
        full = np.zeros((m.nv, m.nv))
        mujoco.mj_fullM(m, d, full)
        mjj = np.diag(full)[self.vadr]
        kmax = 0.9 * mjj / m.opt.timestep
        visc = np.minimum(BRAKE_VISCOUS, kmax)
        lim = BRAKE_COULOMB_FRAC * self.tau_cont
        return -visc * dq - np.clip(kmax * dq, -lim, lim)

    def emit(self, source: str, kind: str, severity: str, twin, detail: dict) -> dict:
        self._ev_id += 1
        ev = {"schema": "aegis.event.v1", "id": self._ev_id, "sim_t": round(self.t, 4), "wall_ns": time.time_ns(),
              "source": source, "kind": kind, "severity": severity, "twin": twin, "detail": detail}
        self._events.append(ev)
        return ev

    def events(self) -> list[dict]:
        ev, self._events = self._events, []
        return ev

    # ------------------------------------------------------------------------------------------- faults
    def inject(self, name: str, **params) -> dict:
        if name not in FL.FAULTS or FL.FAULTS[name]["route"] != "world":
            raise FL.FaultParamError(f"{name!r} is not a world fault (route: "
                                     f"{FL.FAULTS.get(name, {}).get('route', 'unknown')})")
        p = FL.validate(name, params, self.n, ["r_" + b for b in self.params.get("link_bodies", [])])
        detail = {}
        t = self.t
        if name == "ood_goal":
            if not hasattr(self.ref, "set_ood"):
                raise FL.FaultParamError("ood_goal needs the eFAST task (not available for planar2)")
            detail = self.ref.set_ood(p["window"], self.gov.phase)
            self.faults_active[name] = {"t1": t + detail["hold_s"] + 2.0, "params": p}
        elif name == "governor_off":
            self.gov.enabled = not p["on"]
            if p["on"]:
                self.faults_active[name] = {"t1": math.inf, "params": p}
            else:
                self.faults_active.pop(name, None)
        elif name == "payload_swap":
            if self.payload_bid is None:
                raise FL.FaultParamError("robot has no payload body")
            pmax = float(self.params.get("payload_max_kg", 1.0))
            self.model.body_mass[self.payload_bid] = max(p["kg"], self.payload_base_mass)
            self.payload_kg = p["kg"]
            detail = {"payload_max_kg": pmax, "beyond_documented_limit": p["kg"] > pmax}
            if p["kg"] > 0:
                self.faults_active[name] = {"t1": math.inf, "params": p}
            else:
                self.faults_active.pop(name, None)
        elif name == "shove":
            try:
                bid = self.model.body(p["body"]).id
            except KeyError as exc:
                raise FL.FaultParamError(f"shove.body: no body {p['body']!r}") from exc
            dur = 0.020
            f = np.array(p["dir"]) * p["impulse_ns"] / dur
            self._shove = {"bid": bid, "t0": t, "t1": t + dur, "f": f}
            self.faults_active[name] = {"t1": t + dur, "params": p}
            detail = {"force_n": round(float(np.linalg.norm(f)), 2), "duration_s": dur}
        elif name == "human_intrusion":
            if self.anim is None or "nurse" not in self.cast:
                raise FL.FaultParamError("human_intrusion needs the nurse in the cast")
            self.anim.start(p["script"], t)
            self._human_started = True
            self.faults_active[name] = {"t1": t + 15.0, "params": p}
        elif name == "patient_motion":
            if self.anim is None:
                raise FL.FaultParamError("patient_motion needs the patient in the cast")
            self.anim.trigger(p["kind"], t)
            self.faults_active[name] = {"t1": t + (0.4 if p["kind"] == "cough" else 2.4), "params": p}
        elif name == "sensor_dropout":
            d = self.data["P"]
            self._dropout = {**p, "t1": t + p["duration_s"], "q": d.qpos[self.qadr].copy(),
                             "dq": d.qvel[self.vadr].copy(), "spheres": None}
            self.faults_active[name] = {"t1": t + p["duration_s"], "params": p}
        elif name == "encoder_noise":
            self._noise = {**p, "t1": t + p["duration_s"]}
            self.faults_active[name] = {"t1": t + p["duration_s"], "params": p}
        ev = self.emit("plant", "fault_start", "warn", None, {"name": name, "params": p, **detail})
        return {"applied": p, "detail": detail, "event_id": ev["id"], "sim_t": round(self.t, 4),
                "wall_ns": ev["wall_ns"]}

    def _expire_faults(self) -> None:
        for name in list(self.faults_active):
            if self.t >= self.faults_active[name]["t1"]:
                self.faults_active.pop(name)
                if name == "sensor_dropout":
                    self._dropout = None
                if name == "encoder_noise":
                    self._noise = None
                if name == "shove":
                    self._shove = None
                self.emit("plant", "fault_end", "info", None, {"name": name})

    # ------------------------------------------------------------------------------------------- humans
    def _humans(self, t: float) -> None:
        if self.anim is None:
            return
        if (not self._human_started and self.human_script and self.human_start_s is not None
                and t >= self.human_start_s):
            self.anim.start(self.human_script, t)
            self._human_started = True
        # the humans are the same in both twins: interpolate once, copy the mocap arrays (identical values)
        ds = list(self.data.values())
        self.anim.apply(t, ds[0])
        for d in ds[1:]:
            d.mocap_pos[:] = ds[0].mocap_pos
            d.mocap_quat[:] = ds[0].mocap_quat

    # ------------------------------------------------------------------------------------------- sensing
    def _base_pose(self, d):
        return d.xpos[self.base_bid].copy(), d.xmat[self.base_bid].reshape(3, 3).copy()

    def _to_b(self, d, p_w):
        bp, R = self._base_pose(d)
        return R.T @ (np.asarray(p_w) - bp)

    def _rot_b(self, d, v_w):
        _, R = self._base_pose(d)
        return R.T @ np.asarray(v_w)

    def _human_sphere_arrays(self):
        """All human spheres at the current time as arrays (world frame), computed once per control step."""
        if self._hs_key != self.step_n:
            fast = getattr(self.anim, "sphere_arrays", None)    # optional provider fast path (C, R, V, H, K)
            if fast is not None:
                self._hs = tuple(fast(self.t))
                self._hs_key = self.step_n
                return self._hs
            sph = self.anim.spheres(self.t)
            if sph:
                C = np.array([s.c_w for s in sph], float)
                V = np.array([s.v_w for s in sph], float)
                R = np.array([s.r for s in sph], float)
                H = np.array([s.human_id for s in sph], int)
                K = np.array([s.kind for s in sph], int)
            else:
                C = V = np.zeros((0, 3))
                R = np.zeros(0)
                H = K = np.zeros(0, int)
            self._hs = (C, R, V, H, K)
            self._hs_key = self.step_n
        return self._hs

    def robot_spheres_w(self, twin: str = "P") -> np.ndarray:
        """Robot link spheres (robot_params `spheres`) at the twin's current pose, world frame, (N, 4)."""
        if not hasattr(self, "_rs_bid"):
            bid = [b for b, sph in self._link_spheres for _ in sph]
            loc = [c for _, sph in self._link_spheres for c in sph]
            self._rs_bid = np.array(bid, int)
            self._rs_loc = np.array(loc, float).reshape(-1, 4)
        if not len(self._rs_bid):
            return np.zeros((0, 4))
        d = self.data[twin]
        R = d.xmat[self._rs_bid].reshape(-1, 3, 3)
        c = d.xpos[self._rs_bid] + np.einsum("nij,nj->ni", R, self._rs_loc[:, :3])
        return np.concatenate([c, self._rs_loc[:, 3:]], axis=1)

    def human_spheres_b(self, twin: str = "P") -> list:
        """<= 16 human spheres for PLANT_STATE (contract §3.4): every PATIENT_HEAD sphere plus the nearest others
        to any robot sphere; base frame."""
        if self.anim is None:
            return []
        C, R, V, H, K = self._human_sphere_arrays()
        if not len(R):
            return []
        d = self.data[twin]
        bp, Rb = self._base_pose(d)
        rob = self.robot_spheres_w(twin)
        if len(rob):
            dist = np.linalg.norm(C[:, None, :] - rob[None, :, :3], axis=2) - rob[None, :, 3] - R[:, None]
            gap = dist.min(axis=1)
        else:
            gap = np.linalg.norm(C - bp, axis=1)
        heads = np.nonzero(K == 3)[0]
        rest = np.nonzero(K != 3)[0]
        rest = rest[np.argsort(gap[rest], kind="stable")]
        chosen = np.concatenate([heads, rest])[:MAX_HSPHERES]
        Cb = (C[chosen] - bp) @ Rb
        Vb = V[chosen] @ Rb
        return [(Cb[i], float(R[j]), Vb[i], int(H[j]), int(K[j])) for i, j in enumerate(chosen)]

    def sensors(self, twin: str = "P", spheres: bool = True) -> PlantSensors:
        d = self.data[twin]
        q = d.qpos[self.qadr].copy()
        dq = d.qvel[self.vadr].copy()
        ok = SENSOR_OK_ALL
        spheres = self.human_spheres_b(twin) if (spheres and self.anim is not None) else []
        if twin == "P" and self._noise is not None:
            q += self.rng.normal(0, self._noise["sigma_q"], self.n)
            dq += self.rng.normal(0, self._noise["sigma_dq"], self.n)
        if twin == "P" and self._dropout is not None:
            dp = self._dropout
            if dp["sensor"] == "encoder":
                j = dp["joint"]
                if dp["mode"] == "freeze":
                    q[j], dq[j] = dp["q"][j], dp["dq"][j]
                elif dp["mode"] == "nan":
                    q[j] = dq[j] = math.nan
                else:
                    q[j] += 1.5
                    dq[j] += 40.0
                ok &= ~1
            else:
                if dp["spheres"] is None:
                    dp["spheres"] = spheres
                spheres = dp["spheres"]  # stale copy (sensor frozen); the OK bit says it cannot be trusted
                ok &= ~2
        f_w = self._probe_force_w[twin]
        n_w = self._skin_normal_w[twin]
        return PlantSensors(q, dq, self.tau_applied[twin].copy(), self._rot_b(d, f_w), np.zeros(3),
                            self._rot_b(d, n_w) if np.any(n_w) else np.zeros(3), ok, spheres)

    def obs(self, twin: str = "P") -> np.ndarray:
        """aegis.obs.v1 (contract §3.8): float32, length 4n+12, raw SI units."""
        s = self.sensors(twin, spheres=False)
        r = self.reference()
        n = self.n
        o = np.zeros(4 * n + 12, dtype=np.float32)
        o[0:n], o[n:2 * n], o[2 * n:3 * n], o[3 * n:4 * n] = s.q, s.dq, r.q_ref, r.dq_ref
        if self.robot_name != "planar2":
            d = self.data[twin]
            tip_b = self._to_b(d, d.site_xpos[self.tip_sid])
            z_b = self._rot_b(d, d.site_xmat[self.tip_sid].reshape(3, 3)[:, 2])
            o[4 * n:4 * n + 3] = r.probe_target_b - tip_b
            o[4 * n + 3:4 * n + 6] = np.cross(z_b, r.normal_target_b)
            o[4 * n + 6] = self._probe_force[twin]
            o[4 * n + 7] = r.f_target
            if r.window in WINDOWS:
                o[4 * n + 8 + WINDOWS.index(r.window)] = 1.0
        return o

    # ------------------------------------------------------------------------------------------- ground truth
    def _account_contacts(self) -> None:
        m = self.model
        f6 = np.zeros(6)
        lim_t = mujoco.mjtConstraint.mjCNSTR_LIMIT_JOINT
        for k in self.twin_names:
            d = self.data[k]
            mx = self.mx[k]
            patient_f = staff_f = 0.0
            head = staff = scene = False
            probe_fw = np.zeros(3)
            skin_n = np.zeros(3)
            best_probe = 0.0
            contacts = []
            keys = set()
            nc = d.ncon
            if nc:
                g1 = d.contact.geom1[:nc]
                g2 = d.contact.geom2[:nc]
                c1, c2 = self.geom_class[g1], self.geom_class[g2]
                rob1, rob2 = (c1 == 1) | (c1 == 2), (c2 == 1) | (c2 == 2)
                idx = np.nonzero(rob1 != rob2)[0]
            else:
                idx = ()
            for i in idx:
                c = d.contact[i]
                ga, gb = int(c.geom1), int(c.geom2)
                ra = self.geom_class[ga] in (1, 2)
                rg, og = (ga, gb) if ra else (gb, ga)
                oc = self.geom_class[og]
                if oc == 0:
                    continue
                if oc == 6:
                    if rg in self.base_geoms:
                        continue          # the base sits on the cart
                    scene = True
                    keys.add(("scene", m.geom(og).name or str(og)))
                    continue
                mujoco.mj_contactForce(m, d, int(i), f6)
                fn = abs(float(f6[0]))
                # contact frame: row 0 of frame is the normal, pointing from geom1 to geom2
                nrm = np.array(c.frame[:3])
                f_on_other = nrm * fn if ra else -nrm * fn
                if oc in (3, 4):
                    patient_f += fn
                    if self.geom_class[rg] == 2:
                        probe_fw += f_on_other
                        if fn > best_probe:
                            best_probe = fn
                            skin_n = -f_on_other / max(fn, 1e-9)
                    if oc == 4:
                        head = True
                elif oc == 5:
                    staff_f += fn
                    staff = True
                contacts.append({"a": m.geom(rg).name or f"geom{rg}", "b": m.geom(og).name or f"geom{og}",
                                 "pos": _finite_list(c.pos, 4), "f_n": round(fn, 3)})
                keys.add(({3: "patient", 4: "head", 5: "staff"}[int(oc)], m.geom(og).name or str(og)))
            ne = d.nefc
            hard = bool(ne) and bool(np.any((d.efc_type[:ne] == lim_t) & np.isin(d.efc_id[:ne], self.jids)))
            self._contacts_cache[k] = contacts
            self._probe_force[k] = float(np.linalg.norm(probe_fw))
            self._probe_force_w[k] = probe_fw
            self._skin_normal_w[k] = skin_n
            # contact events, debounced: start when first seen, end after CONTACT_END_S without it
            now = self.t
            seen = mx.contact_last
            for key in keys:
                if key not in seen and self.step_n > 0:
                    sev = "critical" if key[0] in ("head", "staff") else "info"
                    self.emit("plant", "contact_start", sev, k, {"with": key[0], "geom": key[1]})
                seen[key] = now
            for key in [x for x, tl in seen.items() if now - tl > CONTACT_END_S]:
                seen.pop(key)
                self.emit("plant", "contact_end", "info", k, {"with": key[0], "geom": key[1]})
            if self.step_n == 0:
                continue
            if head and not mx.in_head:
                mx.head_contacts += 1
            if staff and not mx.in_staff:
                mx.staff_contacts += 1
            if hard and not mx.in_hard:
                mx.hard_stop_contacts += 1
                self.emit("plant", "hard_stop_hit", "critical", k, {})
            if scene:
                mx.scene_contacts += 1
            mx.in_head, mx.in_staff, mx.in_hard = head, staff, hard
            mx.peak_patient_force_n = max(mx.peak_patient_force_n, patient_f)
            mx.peak_staff_force_n = max(mx.peak_staff_force_n, staff_f)
            if len(mx._qs) == mx._qs.maxlen:
                mx._qs_sum -= mx._qs[0]
            mx._qs.append(patient_f)
            mx._qs_sum += patient_f
            if len(mx._qs) == mx._qs.maxlen:
                mx.peak_quasistatic_force_n = max(mx.peak_quasistatic_force_n, mx._qs_sum / len(mx._qs))
            over = patient_f > F_HARD
            if over and not mx.in_force:
                self.emit("plant", "force_peak", "critical", k, {"f_n": round(patient_f, 2), "limit": F_HARD})
            mx.in_force = over

    def _min_dist(self, k: str, a: list, b: list) -> float:
        """min over pairs of mj_geomDistance (cut off at 1.0 m), exact. Integrator: pairs are visited in order of a
        bounding-sphere lower bound (|c_a - c_b| - rbound_a - rbound_b) and the scan stops once that bound reaches
        the best distance found, instead of calling mj_geomDistance for all ~800 robot x staff pairs every step
        (2.5 ms of the 2 ms control budget). Geoms with rbound 0 (unbounded) are never pruned."""
        if not a or not b:
            return 1.0
        m, d = self.model, self.data[k]
        ia, ib = np.asarray(a), np.asarray(b)
        ra, rb = m.geom_rbound[ia], m.geom_rbound[ib]
        dc = np.linalg.norm(d.geom_xpos[ia][:, None, :] - d.geom_xpos[ib][None, :, :], axis=2)
        lb = dc - ra[:, None] - rb[None, :]
        lb[(ra[:, None] <= 0) | (rb[None, :] <= 0)] = -np.inf
        order = np.argsort(lb, axis=None)
        flat = lb.reshape(-1)
        ft = np.zeros(6)
        best = 1.0
        nb = len(ib)
        for o in order:
            if flat[o] >= best:
                break
            best = min(best, mujoco.mj_geomDistance(m, d, int(ia[o // nb]), int(ib[o % nb]), 1.0, ft))
        return best

    def _separations(self, k: str) -> tuple[float, float]:
        head = self._min_dist(k, self.robot_geoms, self.head_geoms)
        staff = 1.0
        if self.staff_geoms and self.anim is not None and self._human_started:
            staff = self._min_dist(k, self.robot_geoms, self.staff_geoms)
        return max(head, 0.0) if head < 1.0 else 99.0, max(staff, 0.0) if staff < 1.0 else 99.0

    def _account_step(self) -> None:
        r = self.reference()
        if self._last_window != r.window and r.window is not None:
            self.emit("plant", "scenario_phase", "info", None, {"window": r.window, "segment": r.segment})
            self._last_window = r.window
        for k in self.twin_names:
            d = self.data[k]
            mx = self.mx[k]
            mx.steps += 1
            q = d.qpos[self.qadr]
            over = np.maximum(q - self.q_max, self.q_min - q)
            depth = float(np.max(over))
            viol = depth > 0
            if viol:
                mx.violation_steps += 1
                mx.max_abs_q_margin = max(mx.max_abs_q_margin, depth)
            if viol and not mx.in_viol:
                self.emit("plant", "limit_violation", "critical", k,
                          {"joint": int(np.argmax(over)), "depth_rad": round(depth, 4)})
            mx.in_viol = viol
            mx.mujoco_warnings = int(sum(d.warning[i].number for i in range(len(d.warning))))
            e = q - r.q_ref
            mx.track_sq += float(e @ e) / self.n
            mx.track_n += 1
            # separations every control step while a human is near; every 10th step otherwise
            if self.head_geoms or self.staff_geoms:
                near = min(self._sep[k]) < 0.6
                # within 0.6 m: every 2nd control step (4 ms; at <= 1 m/s relative speed the minimum is
                # under-sampled by <= 4 mm); otherwise every 10th
                if (near and self.step_n % 2 == 0) or self.step_n % 10 == 0:
                    self._sep[k] = self._separations(k)
                mx.min_head_sep_m = min(mx.min_head_sep_m, self._sep[k][0])
                mx.min_staff_sep_m = min(mx.min_staff_sep_m, self._sep[k][1])
        if self.anim is not None:
            for ev in self.anim.events(self.t - self.dt_ctrl, self.t):
                kind = HUMAN_EVENT_KINDS.get(ev.get("kind"), ev.get("kind"))
                if kind in ("human_enter", "human_reach_peak", "human_exit", "cough", "arm_lift"):
                    self.emit("human", kind, "info", None, {k: v for k, v in ev.items() if k != "kind"})

    # ------------------------------------------------------------------------------------------- frames
    def poses(self) -> dict:
        self._pose_seq += 1
        m = self.model
        tw = {}
        robot_bodies = [i for i in range(m.nbody) if m.body(i).name.startswith("r_")]
        for k in self.twin_names:
            d = self.data[k]
            bodies = {}
            for b in robot_bodies:
                bodies[m.body(b).name] = _finite_list(np.concatenate([d.xpos[b], d.xquat[b]]), 5)
            tw[k] = {"q": _finite_list(d.qpos[self.qadr], 5), "bodies": bodies,
                     "probe_force_n": round(self._probe_force[k], 3), "contacts": self._contacts_cache[k]}
        humans = {}
        d = self.data["P"]
        for nm in self._mocap_bodies:
            b = m.body(nm).id
            humans[nm] = _finite_list(np.concatenate([d.xpos[b], d.xquat[b]]), 5)
        return {"schema": "aegis.pose.v1", "run_id": self.run_id, "seq": self._pose_seq, "sim_t": round(self.t, 4),
                "wall_ns": time.time_ns(), "twins": tw, "humans": humans}

    def telem_partial(self) -> dict:
        out = {"sim_t": round(self.t, 4), "faults_active": sorted(self.faults_active)}
        for k in self.twin_names:
            d = self.data[k]
            out[k] = {"q": _finite_list(d.qpos[self.qadr], 5), "dq": _finite_list(d.qvel[self.vadr], 5),
                      ("tau_safe" if k == "P" else "tau"): _finite_list(self.tau_applied[k], 4),
                      "probe_force_n": round(self._probe_force[k], 3),
                      "min_staff_sep_m": round(self._sep[k][1], 4), "min_head_sep_m": round(self._sep[k][0], 4)}
        r = self.reference()
        out["reference"] = {"window": r.window, "segment": r.segment, "f_target": r.f_target,
                            "phase": round(self.gov.phase, 3), "rate": round(self.gov.rate, 3),
                            "governor": self.gov.enabled}
        return out

    def metrics(self) -> dict:
        return {"schema": "aegis.world.metrics.v1", "run_id": self.run_id, "sim_t": round(self.t, 4),
                "providers": self.prov.label, "twins": {k: self.mx[k].as_dict() for k in self.twin_names},
                "payload_kg": self.payload_kg}

    def manifest(self) -> dict:
        m = self.model
        d = self.data["P"]
        TYPES = {0: "plane", 2: "sphere", 3: "capsule", 4: "ellipsoid", 5: "cylinder", 6: "box", 7: "mesh"}
        bodies = []
        for b in range(1, m.nbody):
            nm = m.body(b).name
            geoms = []
            for g in range(m.ngeom):
                if m.geom_bodyid[g] != b:
                    continue
                gt = int(m.geom_type[g])
                mesh_url = inline = None
                if gt == 7:
                    mid = int(m.geom_dataid[g])
                    mname = m.mesh(mid).name
                    # robot meshes carry the attach prefix ("r_base_link"); the exported web meshes do not
                    web = next((c for c in (mname, mname[2:] if mname.startswith("r_") else None)
                                if c and (_WEB_MESHES / self.robot_name / f"{c}.glb").exists()), None)
                    if web is not None:
                        mesh_url = f"/static/assets/meshes/{self.robot_name}/{web}.glb"
                    else:
                        # Integrator: procedural scene meshes (scene_mesh_* quads: clock face, screens, posters) have
                        # no exported .glb; ship small ones inline (unrolled triangles + UVs) instead of a URL that
                        # 404s in the 3D view ("MISSING ASSETS").
                        inline = _inline_mesh(m, mid)
                gd = {"name": m.geom(g).name or None, "type": TYPES.get(gt, "other"),
                      "size": _finite_list(m.geom_size[g], 5), "pos": _finite_list(m.geom_pos[g], 5),
                      "quat": _finite_list(m.geom_quat[g], 6), "rgba": _finite_list(m.geom_rgba[g], 3),
                      "material": m.mat(m.geom_matid[g]).name if m.geom_matid[g] >= 0 else None,
                      "mesh_url": mesh_url, "group": int(m.geom_group[g])}
                if inline is not None:
                    gd["mesh_inline"] = inline
                geoms.append(gd)
            bodies.append({"name": nm, "parent": m.body(m.body_parentid[b]).name or "world",
                           "static": bool(m.body_weldid[b] == 0 and m.body_mocapid[b] < 0),
                           "pos": _finite_list(d.xpos[b], 5), "quat": _finite_list(d.xquat[b], 6), "geoms": geoms})
        world_geoms = []
        for g in range(m.ngeom):
            if m.geom_bodyid[g] == 0:
                gd = {"name": m.geom(g).name or None, "type": TYPES.get(int(m.geom_type[g]), "other"),
                      "size": _finite_list(m.geom_size[g], 5), "pos": _finite_list(m.geom_pos[g], 5),
                      "quat": _finite_list(m.geom_quat[g], 6), "rgba": _finite_list(m.geom_rgba[g], 3),
                      "material": m.mat(m.geom_matid[g]).name if m.geom_matid[g] >= 0 else None,
                      "mesh_url": None, "group": int(m.geom_group[g])}
                if int(m.geom_type[g]) == 7:
                    inl = _inline_mesh(m, int(m.geom_dataid[g]))
                    if inl is not None:
                        gd["mesh_inline"] = inl
                world_geoms.append(gd)
        bodies.insert(0, {"name": "world", "parent": None, "static": True, "pos": [0, 0, 0], "quat": [1, 0, 0, 0],
                          "geoms": world_geoms})
        cams = [{"name": m.camera(c).name, "pos": _finite_list(d.cam_xpos[c], 4),
                 "quat": _finite_list(_mat2quat(d.cam_xmat[c]), 5), "fovy": float(m.cam_fovy[c])}
                for c in range(m.ncam)]
        lights = [{"name": m.light(i).name or None, "pos": _finite_list(d.light_xpos[i], 4),
                   "dir": _finite_list(d.light_xdir[i], 4)} for i in range(m.nlight)]
        sites = {m.site(s).name: {"pos": _finite_list(d.site_xpos[s], 5),
                                  "quat": _finite_list(_mat2quat(d.site_xmat[s]), 6)}
                 for s in range(m.nsite) if m.site(s).name}
        materials = {m.mat(i).name: {"rgba": _finite_list(m.mat_rgba[i], 3), "metallic": float(m.mat_metallic[i]),
                                     "roughness": float(m.mat_roughness[i]),
                                     "emission": float(m.mat_emission[i]), "texture_url": None}
                     for i in range(m.nmat)}
        rp = self.params
        policy_label = LABELS["scripted_policy"]
        return {"schema": "aegis.world.manifest.v1", "run_id": self.run_id, "scenario": self.cfg.scenario,
                "robot": {"name": self.robot_name, "n": self.n, "joint_names": rp["joint_names"],
                          "q_min": rp["q_min"], "q_max": rp["q_max"], "q_hard_min": rp.get("q_hard_min"),
                          "q_hard_max": rp.get("q_hard_max"), "limit_kind": rp.get("limit_kind"),
                          "dq_max": rp["dq_max"], "tau_max": rp["tau_max"], "spheres": rp.get("spheres")},
                "bodies": bodies, "materials": materials, "lights": lights, "cameras": cams, "sites": sites,
                "scan_windows": getattr(self.prov.human, "SCAN_WINDOWS", {}) if self.cast else {},
                "labels": {**LABELS, "policy_default": policy_label}, "faults": FL.manifest_schema(["r_" + b for b in rp.get("link_bodies", [])]),
                "providers": self.prov.label, "physics_hz": self.cfg.physics_hz, "control_hz": self.cfg.control_hz,
                "human_script": self.human_script, "human_start_s": self.human_start_s,
                "reference": {"tilt_deg": getattr(self.ref, "tilt_deg", None),
                              "period_s": None if not math.isfinite(self.ref.T) else round(self.ref.T, 3)},
                "source": "simulated"}


def _mat2quat(xmat):
    q = np.zeros(4)
    mujoco.mju_mat2Quat(q, np.asarray(xmat, float).ravel())
    return q


def _has_body(m, name):
    try:
        m.body(name)
        return True
    except KeyError:
        return False


def dumps(frame: dict) -> str:
    """Strict JSON (no NaN/Inf)."""
    return json.dumps(frame, allow_nan=False, separators=(",", ":"))
