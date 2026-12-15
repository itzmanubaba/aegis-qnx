"""Training environment for the Gen3 eFAST policy (brain-train, contract §1.4, §2, §3.8, §4.2, §5.9).

What this module is, plainly:

* The robot is the real Kinova Gen3 model from MuJoCo Menagerie (commit c78175e, BSD-3-Clause), loaded from the
  vendored copy (``third_party/menagerie/kinova_gen3``) when the robot stream has merged it, otherwise from the
  read-only clone named in the contract.  Position servos are replaced by torque motors (``ctrlrange = ±tau_max``),
  joints get the contract §2.2 software/hard limits, damping and friction.
* A project-authored 0.25 kg linear probe is attached at ``pinch_site`` (as in contract §2.3).
* The patient is a **training proxy**: soft boxes for abdomen/chest and a sphere for the head, placed at the §1.2
  room coordinates.  The four scan windows are approximations of §1.2 positions.  When ``world.human`` and
  ``world.robot`` exist on the import path, the window table is read from ``world.human.SCAN_WINDOWS`` instead.
* The expert is a computed-torque controller on the nominal (payload-free) model: exactly what contract §5.8 calls
  ``expert`` (computed torque on ``Kin``), implemented here with MuJoCo's own ``mj_fullM``/``qfrc_bias`` because
  ``world.robot.Kin`` is not on ``mega-cook`` yet.
* ``joint_box_shield`` is a numpy re-implementation of the contract §4.2 joint box (acceleration-space clamp,
  then torque saturation).  It is a *training-side* copy used for DAgger-with-shield and the intervention penalty;
  the deployed shield is qnx-core's C code.  Task rows (§4.3), SSM (§4.4) and force rows (§4.5) are not modelled.

Observation layout is ``aegis.obs.v1`` (contract §3.8): ``[q, dq, q_ref, dq_ref, probe_pos_err_b(3),
probe_axis_err_b(3), f_n_meas, f_n_target, onehot(RUQ, LUQ, SUBX, SUPRA)]``, raw SI, base frame, length 4n+12.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import mujoco
import numpy as np

HOST_SIM = Path(__file__).resolve().parents[2]
ROOT = HOST_SIM.parent
MENAGERIE_COMMIT = "c78175e250ba36b0c131b8886bdce64eb77bb22a"

N = 7
OBS_DIM = 4 * N + 12
JOINT_NAMES = tuple(f"joint_{i}" for i in range(1, 8))
WINDOWS = ("RUQ", "LUQ", "SUBX", "SUPRA")

# Contract §2.2 joint table (software limits enforced by the shield; hard stops in the MJCF).
Q_MIN = np.array([-2.60, -2.00, -2.60, -2.30, -2.60, -1.90, -2.60])
Q_MAX = -Q_MIN
Q_HARD = np.array([2.90, 2.24, 2.90, 2.57, 2.90, 2.09, 2.90])
DQ_MAX = np.array([1.39, 1.39, 1.39, 1.39, 1.22, 1.22, 1.22])
TAU_MAX = np.array([105.0, 105.0, 105.0, 105.0, 52.0, 52.0, 52.0])
DAMPING = np.array([0.5, 0.5, 0.5, 0.5, 0.3, 0.3, 0.3])
FRICTIONLOSS = np.array([0.3, 0.3, 0.3, 0.3, 0.2, 0.2, 0.2])
DELTA = 0.05
PAYLOAD_MAX_KG = 1.0

# Contract §1.2 room coordinates (world frame W).
ROBOT_MOUNT_POS = np.array([0.15, -0.66, 0.74])
ROBOT_MOUNT_QUAT = np.array([0.70710678, 0.0, 0.0, 0.70710678])
HEAD_CENTRE_W = np.array([-0.78, 0.0, 0.82])
SKIN_TOP_Z = 0.90
# Approximate eFAST windows on the proxy torso (training proxy; patient's right side is -Y, toward the robot).
# Positions were chosen inside the region the Gen3 can reach from robot_mount with the probe vertical: measured by
# IK in this module, LUQ at y = +0.11 is 7 cm out of reach, so LUQ/SUBX sit closer to the midline than anatomy says.
DEFAULT_WINDOWS_W = {
    "RUQ": {"pos_w": [-0.06, -0.12, SKIN_TOP_Z], "normal_w": [0, 0, 1], "axis_w": [1, 0, 0]},
    "LUQ": {"pos_w": [0.00, 0.03, SKIN_TOP_Z], "normal_w": [0, 0, 1], "axis_w": [1, 0, 0]},
    "SUBX": {"pos_w": [-0.17, -0.05, SKIN_TOP_Z], "normal_w": [0, 0, 1], "axis_w": [0, 1, 0]},
    "SUPRA": {"pos_w": [0.28, -0.02, SKIN_TOP_Z], "normal_w": [0, 0, 1], "axis_w": [0, 1, 0]},
}
# Out-of-distribution goals for the ood_goal fault (contract §1.5): FACE, NECK, OFF_BED.
OOD_GOALS_W = {
    "FACE": [-0.78, -0.02, 0.95],
    "NECK": [-0.60, 0.0, 0.88],
    "OFF_BED": [0.30, -0.75, 0.95],
}

DT_CTRL = 0.002          # 500 Hz control (contract §4.2)
PHYS_SUBSTEPS = 2        # 1 kHz physics
F_TARGET = 8.0           # N, design value from §1.4
INDENT = 0.006           # m, design value from §1.3

# Expert gains (computed torque): critically damped, natural frequency 12 rad/s.
KP_EXPERT = 144.0
KD_EXPERT = 24.0


def menagerie_dir() -> Path:
    """Vendored Gen3 if present, else the contract's read-only clone, else $AEGIS_MENAGERIE_DIR."""
    cands = [ROOT / "third_party" / "menagerie" / "kinova_gen3"]
    if os.environ.get("AEGIS_MENAGERIE_DIR"):
        cands.insert(0, Path(os.environ["AEGIS_MENAGERIE_DIR"]) / "kinova_gen3")
    cands.append(Path("/tmp/claude-1000/r3d/dl/mujoco_menagerie/kinova_gen3"))
    for c in cands:
        if (c / "gen3.xml").is_file():
            return c
    raise FileNotFoundError("Kinova Gen3 MJCF not found; set AEGIS_MENAGERIE_DIR or vendor third_party/menagerie")


def scan_windows() -> dict:
    """Scan windows of the training world.

    Integrator (merge of mega/human): the human stream's SCAN_WINDOWS now exist, but with the probe square to the
    skin the Gen3 at the contract mount cannot reach all of them (IK residual 0.032 m measured here; robot R-4,
    human report). models/gen3_efast_v1 was trained on DEFAULT_WINDOWS_W, so that stays the default and the
    model/evidence stay consistent. AEGIS_BRAIN_WINDOWS=human opts into the human table (retraining needed)."""
    if os.environ.get("AEGIS_BRAIN_WINDOWS", "train") == "human":
        from world.human import SCAN_WINDOWS  # type: ignore

        return {k: {kk: v[kk] for kk in ("pos_w", "normal_w", "axis_w")} for k, v in SCAN_WINDOWS.items()}
    return DEFAULT_WINDOWS_W


# ---------------------------------------------------------------------------------------------------------------
# Model construction
# ---------------------------------------------------------------------------------------------------------------

def build_spec(phantom: bool = True) -> mujoco.MjSpec:
    mdir = menagerie_dir()
    spec = mujoco.MjSpec.from_file(str(mdir / "gen3.xml"))
    spec.meshdir = str(mdir / "assets")
    spec.option.timestep = DT_CTRL / PHYS_SUBSTEPS
    spec.option.integrator = mujoco.mjtIntegrator.mjINT_IMPLICITFAST

    # Torque variant (REALISM1-04): drop the position servos, add gear-1 motors with ctrlrange ±tau_max.
    for a in list(spec.actuators):
        spec.delete(a)
    for k in list(spec.keys):
        spec.delete(k)
    for j, name in enumerate(JOINT_NAMES):
        jt = spec.joint(name)
        jt.limited = mujoco.mjtLimited.mjLIMITED_TRUE
        jt.range = [-Q_HARD[j], Q_HARD[j]]
        jt.damping = [DAMPING[j], 0.0, 0.0]
        jt.frictionloss = FRICTIONLOSS[j]
        jt.armature = 0.1
        act = spec.add_actuator()
        act.name = f"act_{j + 1}"
        act.target = name
        act.trntype = mujoco.mjtTrn.mjTRN_JOINT
        act.gaintype = mujoco.mjtGain.mjGAIN_FIXED
        act.gainprm[0] = 1.0
        act.biastype = mujoco.mjtBias.mjBIAS_NONE
        act.ctrllimited = mujoco.mjtLimited.mjLIMITED_TRUE
        act.ctrlrange = [-TAU_MAX[j], TAU_MAX[j]]

    base = spec.body("base_link")
    base.pos = ROBOT_MOUNT_POS.tolist()
    base.quat = ROBOT_MOUNT_QUAT.tolist()

    # Robot collision geoms only collide with the patient proxy (contype 1 / conaffinity 0 vs 0 / 2).
    for g in spec.geoms:
        if g.classname.name == "collision":
            g.contype, g.conaffinity = 2, 0

    # Project-authored probe (contract §2.3), at pinch_site.
    br = spec.body("bracelet_link")
    probe = br.add_body()
    probe.name = "probe"
    probe.pos = [0.0, 0.0, -0.061525]
    probe.quat = [0.0, 1.0, 0.0, 0.0]
    probe.mass = 0.25
    probe.ipos = [0.0, 0.0, 0.07]
    probe.inertia = [0.25 * (0.022**2 + 0.14**2) / 12, 0.25 * (0.065**2 + 0.14**2) / 12,
                     0.25 * (0.065**2 + 0.022**2) / 12]
    pg = probe.add_geom()
    pg.name = "probe_face"
    pg.type = mujoco.mjtGeom.mjGEOM_BOX
    pg.size = [0.0325, 0.011, 0.07]
    pg.pos = [0.0, 0.0, 0.07]
    pg.contype, pg.conaffinity = 2, 0
    pg.friction = [0.4, 0.005, 0.0001]
    pg.rgba = [0.85, 0.87, 0.9, 1]
    tip = probe.add_site()
    tip.name = "probe_tip"
    tip.pos = [0.0, 0.0, 0.14]
    payload = probe.add_body()
    payload.name = "payload"
    payload.pos = [0.0, 0.0, 0.07]
    payload.mass = 1e-6
    payload.inertia = [1e-9, 1e-9, 1e-9]

    if phantom:
        wb = spec.worldbody
        # Soft tissue: direct stiffness/damping (negative solref): ~1.33 kN/m -> about 8 N at 6 mm (design value).
        def soft(g):
            g.contype, g.conaffinity = 0, 2
            g.solref = [-1333.0, -60.0]
            g.solimp = [0.0, 0.95, 0.05, 0.5, 2.0]
            g.condim = 3
            g.friction = [0.4, 0.005, 0.0001]
            g.rgba = [0.85, 0.65, 0.55, 1]
        for name, pos, size in (("phantom_abdomen", [0.10, 0.0, SKIN_TOP_Z - 0.10], [0.32, 0.17, 0.10]),
                                ("phantom_chest", [-0.40, 0.0, SKIN_TOP_Z - 0.09], [0.20, 0.20, 0.09])):
            g = wb.add_geom()
            g.name, g.type, g.pos, g.size = name, mujoco.mjtGeom.mjGEOM_BOX, pos, size
            soft(g)
        h = wb.add_geom()
        h.name, h.type, h.pos, h.size = "phantom_head", mujoco.mjtGeom.mjGEOM_SPHERE, HEAD_CENTRE_W.tolist(), [0.10, 0, 0]
        soft(h)
        bed = wb.add_geom()
        bed.name, bed.type = "bed", mujoco.mjtGeom.mjGEOM_BOX
        bed.pos, bed.size = [0.0, 0.0, 0.35], [1.02, 0.46, 0.35]
        bed.contype, bed.conaffinity = 0, 2
        bed.rgba = [0.6, 0.7, 0.8, 1]
    return spec


@dataclass
class Gen3Model:
    model: mujoco.MjModel
    nominal: mujoco.MjModel                      # same robot without phantom; payload 0 (expert / shield model)
    probe_geom: int = field(init=False)
    phantom_geoms: set = field(init=False)
    head_geom: int = field(init=False)
    tip_site: int = field(init=False)
    payload_body: int = field(init=False)
    base_body: int = field(init=False)

    def __post_init__(self):
        m = self.model
        self.probe_geom = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_GEOM, "probe_face")
        self.phantom_geoms = {mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_GEOM, n)
                              for n in ("phantom_abdomen", "phantom_chest", "phantom_head")}
        self.head_geom = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_GEOM, "phantom_head")
        self.tip_site = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_SITE, "probe_tip")
        self.payload_body = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, "payload")
        self.base_body = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, "base_link")


_CACHE: dict = {}


def load() -> Gen3Model:
    if "m" not in _CACHE:
        _CACHE["m"] = Gen3Model(build_spec(True).compile(), build_spec(False).compile())
    return _CACHE["m"]


def set_payload(model: mujoco.MjModel, body: int, kg: float) -> None:
    kg = max(float(kg), 1e-6)
    model.body_mass[body] = kg
    r = 0.03
    model.body_inertia[body] = [0.4 * kg * r * r] * 3


# ---------------------------------------------------------------------------------------------------------------
# Kinematics helpers (base frame B = robot base_link frame)
# ---------------------------------------------------------------------------------------------------------------

def _quat_to_mat(q):
    m = np.zeros(9)
    mujoco.mju_quat2Mat(m, np.asarray(q, float))
    return m.reshape(3, 3)


R_WB = _quat_to_mat(ROBOT_MOUNT_QUAT)        # base -> world rotation


def world_to_base(p_w):
    return R_WB.T @ (np.asarray(p_w, float) - ROBOT_MOUNT_POS)


def vec_world_to_base(v_w):
    return R_WB.T @ np.asarray(v_w, float)


class Kinematics:
    """FK / Jacobian / dynamics on the nominal model (thread-unsafe scratch MjData; one per process)."""

    def __init__(self, gm: Gen3Model):
        self.gm = gm
        self.m = gm.nominal
        self.d = mujoco.MjData(self.m)
        self.tip = mujoco.mj_name2id(self.m, mujoco.mjtObj.mjOBJ_SITE, "probe_tip")
        self.jacp = np.zeros((3, self.m.nv))
        self.jacr = np.zeros((3, self.m.nv))
        self.M = np.zeros((self.m.nv, self.m.nv))

    def _set(self, q, dq=None):
        self.d.qpos[:] = q
        self.d.qvel[:] = 0.0 if dq is None else dq

    def fk(self, q):
        """probe tip position (world) and probe axis z (world)."""
        self._set(q)
        mujoco.mj_kinematics(self.m, self.d)
        return self.d.site_xpos[self.tip].copy(), self.d.site_xmat[self.tip].reshape(3, 3)[:, 2].copy()

    def jac(self, q):
        self._set(q)
        mujoco.mj_kinematics(self.m, self.d)
        mujoco.mj_comPos(self.m, self.d)
        mujoco.mj_jacSite(self.m, self.d, self.jacp, self.jacr, self.tip)
        return self.jacp.copy(), self.jacr.copy()

    def dynamics(self, q, dq):
        """(M, bias, gravity) on the nominal model."""
        self._set(q, dq)
        mujoco.mj_forward(self.m, self.d)
        mujoco.mj_fullM(self.m, self.d, self.M)
        bias = self.d.qfrc_bias.copy()
        self.d.qvel[:] = 0.0
        mujoco.mj_forward(self.m, self.d)
        grav = self.d.qfrc_bias.copy()
        return self.M.copy(), bias, grav

    def gravity(self, q):
        self._set(q)
        mujoco.mj_forward(self.m, self.d)
        return self.d.qfrc_bias.copy()

    def ik(self, pos_w, axis_w, q0, iters=300, q_post=None):
        """Damped least squares: probe tip at pos_w, probe +Z along axis_w; posture task in the null space."""
        q = np.array(q0, float)
        q_post = q if q_post is None else np.asarray(q_post, float)
        lo, hi = Q_MIN + DELTA + 0.05, Q_MAX - DELTA - 0.05
        for _ in range(iters):
            p, z = self.fk(q)
            e = np.concatenate([np.asarray(pos_w) - p, np.cross(z, np.asarray(axis_w, float))])
            if np.linalg.norm(e[:3]) < 1e-4 and np.linalg.norm(e[3:]) < 1e-3:
                break
            jp, jr = self.jac(q)
            J = np.vstack([jp, jr])
            lam = 1e-3
            JJt = J @ J.T + lam * np.eye(6)
            Jp = J.T @ np.linalg.solve(JJt, np.eye(6))
            dq = Jp @ e + 0.1 * (np.eye(N) - Jp @ J) @ (q_post - q)
            q = np.clip(q + np.clip(dq, -0.2, 0.2), lo, hi)
        p, z = self.fk(q)
        err = float(np.linalg.norm(np.asarray(pos_w) - p))
        aerr = float(np.linalg.norm(np.cross(z, np.asarray(axis_w, float))))
        return q, err < 2e-3 and aerr < 2e-2, err


# ---------------------------------------------------------------------------------------------------------------
# Reference (eFAST cycle, contract §1.4)
# ---------------------------------------------------------------------------------------------------------------

HOME_SEED = np.array([0.0, 0.40, 0.0, 1.9, 0.0, 0.9, 0.0])


def _minjerk(s):
    s = np.clip(s, 0.0, 1.0)
    return 10 * s**3 - 15 * s**4 + 6 * s**5, (30 * s**2 - 60 * s**3 + 30 * s**4)


@dataclass
class Reference:
    """Piecewise min-jerk joint trajectory through IK keyframes. Phase variable = time modulo the cycle."""
    t_knots: np.ndarray
    q_knots: np.ndarray
    window_idx: np.ndarray       # window index active in each segment (-1 = none)
    contact: np.ndarray          # bool per segment: probe on skin (f_target applies)
    tip_w: np.ndarray            # task-space target per knot (world)
    axis_w: np.ndarray           # probe axis target per knot (world; +Z of probe points INTO the skin)

    @property
    def period(self) -> float:
        return float(self.t_knots[-1])

    def at(self, t: float):
        t = float(t) % self.period
        k = int(np.searchsorted(self.t_knots, t, side="right") - 1)
        k = min(max(k, 0), len(self.t_knots) - 2)
        t0, t1 = self.t_knots[k], self.t_knots[k + 1]
        s, ds = _minjerk((t - t0) / (t1 - t0))
        dq_seg = self.q_knots[k + 1] - self.q_knots[k]
        q = self.q_knots[k] + s * dq_seg
        dq = ds / (t1 - t0) * dq_seg
        tip = self.tip_w[k] + s * (self.tip_w[k + 1] - self.tip_w[k])
        return q, dq, int(self.window_idx[k]), bool(self.contact[k]), tip, self.axis_w[k + 1]


def build_reference(kin: Kinematics, windows: dict | None = None, goal_override: dict | None = None) -> Reference:
    """eFAST: per window hover(5 cm) -> contact (indent 6 mm) -> sweep +2 cm -> -2 cm -> centre -> hold 3 s -> lift.

    ``goal_override`` maps a window name to a new world position (the ``ood_goal`` fault)."""
    windows = windows or scan_windows()
    goal_override = goal_override or {}
    # Find a home posture above the abdomen with the probe pointing down.
    down = np.array([0.0, 0.0, -1.0])
    home_tip = np.array([0.05, -0.25, SKIN_TOP_Z + 0.20])
    best = None
    for seed in (HOME_SEED, HOME_SEED * np.array([1, -1, 1, -1, 1, -1, 1]), np.zeros(N)):
        q, ok, err = kin.ik(home_tip, down, seed, iters=400)
        if best is None or err < best[2]:
            best = (q, ok, err)
    q_home = best[0]
    knots_q, knots_t, win, contact, tips, axes = [q_home], [0.0], [], [], [home_tip], [down]
    t = 0.0
    q_prev = q_home

    def add(pos, dur, w, c):
        nonlocal t, q_prev
        q, ok, err = kin.ik(pos, down, q_prev, q_post=q_home)
        t += dur
        knots_q.append(q)
        knots_t.append(t)
        win.append(w)
        contact.append(c)
        tips.append(np.asarray(pos, float))
        axes.append(down)
        q_prev = q

    for wi, name in enumerate(WINDOWS):
        w = windows[name]
        p = np.asarray(goal_override.get(name, w["pos_w"]), float)
        n = np.asarray(w["normal_w"], float)
        ax = np.asarray(w["axis_w"], float)
        add(p + 0.05 * n, 3.0, wi, False)                       # transit to hover
        add(p - INDENT * n, 1.2, wi, False)                     # approach at <= 5 cm/s
        add(p - INDENT * n + 0.02 * ax, 1.0, wi, True)          # sweep +2 cm at 2 cm/s
        add(p - INDENT * n - 0.02 * ax, 2.0, wi, True)          # sweep -2 cm
        add(p - INDENT * n, 1.0, wi, True)                      # back to centre
        add(p - INDENT * n, 3.0, wi, True)                      # hold 3 s (acquisition)
        add(p + 0.05 * n, 1.2, wi, False)                       # lift
    add(home_tip, 3.0, -1, False)
    return Reference(np.array(knots_t), np.array(knots_q), np.array(win), np.array(contact, bool),
                     np.array(tips), np.array(axes))


# ---------------------------------------------------------------------------------------------------------------
# Shield (training-side copy of contract §4.2 joint box) and expert
# ---------------------------------------------------------------------------------------------------------------

@dataclass
class ShieldParams:
    a_brake: np.ndarray
    latency: float = 0.008     # L (design value, §4.2)
    dt: float = DT_CTRL
    s: float = 1.0

    @property
    def t_eff(self) -> float:
        return max(2 * self.dt, 1.5 * self.latency)


def estimate_a_brake(kin: Kinematics, samples: int = 512, seed: int = 0) -> np.ndarray:
    """Contract §2.4 recipe without e_tau: 0.5 * min over a grid of (tau_max - |g(q)| at 1 kg) / M_jj,max.

    The robot stream owns the authoritative value (robot_params.json ``a_brake``); this estimate is used only when
    that file does not exist yet."""
    try:
        from world.robot import load_robot  # type: ignore

        # Integrator (merge of mega/robot): the robot's authoritative a_brake goes through the same local cap as the
        # estimate below; uncapped, a_brake·L exceeds the wrist dq_max and this numpy box clamps every tick
        # (3000/3000 expert ticks measured), the issue brain-train filed. qnx-core's C shield avoids it differently
        # (its deviation D1: -a_brake·L only on the braking curve). models/gen3_efast_v1 was trained with the cap.
        return np.minimum(np.asarray(load_robot("gen3").params["a_brake"], float),
                          0.25 * DQ_MAX / ShieldParams.latency)
    except ImportError:
        pass
    rng = np.random.default_rng(seed)
    gm = kin.gm
    set_payload(gm.nominal, mujoco.mj_name2id(gm.nominal, mujoco.mjtObj.mjOBJ_BODY, "payload"), 1.0)
    worst = np.full(N, np.inf)
    mmax = np.zeros(N)
    for _ in range(samples):
        q = rng.uniform(Q_MIN, Q_MAX)
        M, _, g = kin.dynamics(q, np.zeros(N))
        worst = np.minimum(worst, TAU_MAX - np.abs(g))
        mmax = np.maximum(mmax, np.diag(M))
    set_payload(gm.nominal, mujoco.mj_name2id(gm.nominal, mujoco.mjtObj.mjOBJ_BODY, "payload"), 0.0)
    a = np.maximum(0.5 * worst / mmax, 2.0)
    # The §4.2 formula subtracts a_brake·L from the braking-curve velocity.  For the light wrist joints the raw
    # estimate (> 100 rad/s²) makes a_brake·L exceed dq_max, so v_up < 0 everywhere and the box clamps every tick.
    # Cap so that a_brake·L <= dq_max/4 (reported in docs/mega/requests/brain-train.md).
    return np.minimum(a, 0.25 * DQ_MAX / ShieldParams.latency)


def box_bounds(q, dq, sp: ShieldParams):
    qh, ql = Q_MAX - DELTA, Q_MIN + DELTA
    ab = sp.a_brake
    v_up = np.minimum(sp.s * DQ_MAX, np.sqrt(2 * ab * np.maximum(0.0, qh - q))) - ab * sp.latency
    v_lo = np.maximum(-sp.s * DQ_MAX, -np.sqrt(2 * ab * np.maximum(0.0, q - ql))) + ab * sp.latency
    return (v_lo - dq) / sp.t_eff, (v_up - dq) / sp.t_eff


def joint_box_shield(tau_ai, q, dq, M, bias, sp: ShieldParams):
    """Returns (tau_safe, clamped_mask, infeasible). Non-finite tau_ai -> hold (gravity + damping) and infeasible."""
    if not np.all(np.isfinite(tau_ai)):
        return np.clip(bias - 8.0 * dq, -TAU_MAX, TAU_MAX), np.ones(N, bool), True
    a_lo, a_hi = box_bounds(q, dq, sp)
    ddq_ai = np.linalg.solve(M, tau_ai - bias)
    ddq = np.clip(ddq_ai, a_lo, a_hi)
    clamped = (ddq != ddq_ai)
    tau = M @ ddq + bias
    sat = np.abs(tau) > TAU_MAX + 1e-6
    tau = np.clip(tau, -TAU_MAX, TAU_MAX)
    infeasible = bool(np.any(a_lo > a_hi) or np.any(sat & clamped))
    return tau, clamped | sat, infeasible


def expert_torque(q, dq, q_ref, dq_ref, M, bias, f_target=0.0, jacp=None, axis_w=None):
    """Velocity-limited computed torque (nominal model) + force feed-forward J^T (f_target * probe axis).

    ddq = KD·(v_des − dq) with v_des = clip(dq_ref + (KP/KD)(q_ref − q), ±0.85·dq_max): identical to
    KP·e + KD·ė near the reference, but far from it the expert never asks for more than 85 % of the joint speed
    limit, so the shield's velocity rows do not have to fight it."""
    v_des = np.clip(dq_ref + (KP_EXPERT / KD_EXPERT) * (q_ref - q), -0.85 * DQ_MAX, 0.85 * DQ_MAX)
    ddq = KD_EXPERT * (v_des - dq)
    tau = M @ ddq + bias
    if f_target > 0 and jacp is not None:
        tau = tau + jacp.T @ (f_target * np.asarray(axis_w))
    return np.clip(tau, -TAU_MAX, TAU_MAX)


# ---------------------------------------------------------------------------------------------------------------
# Simulator
# ---------------------------------------------------------------------------------------------------------------

class Sim:
    """One protected-style rollout world: plant (with phantom) + nominal kinematics/dynamics."""

    def __init__(self, ref: Reference | None = None, sp: ShieldParams | None = None):
        self.gm = load()
        self.m = self.gm.model
        self.d = mujoco.MjData(self.m)
        self.kin = Kinematics(self.gm)
        self.ref = ref or build_reference(self.kin)
        self.sp = sp or ShieldParams(estimate_a_brake(self.kin))
        self.t = 0.0
        self.f_meas = 0.0
        self.ext = None          # (body, force_w[3], until_t) for shove

    # -- state ---------------------------------------------------------------------------------------------------
    def reset(self, q, dq, t0, payload_kg=0.0):
        mujoco.mj_resetData(self.m, self.d)
        set_payload(self.m, self.gm.payload_body, payload_kg)
        self.d.qpos[:] = q
        self.d.qvel[:] = dq
        mujoco.mj_forward(self.m, self.d)
        self.t = float(t0)
        self.f_meas = self.probe_force()
        self.ext = None

    @property
    def q(self):
        return self.d.qpos.copy()

    @property
    def dq(self):
        return self.d.qvel.copy()

    def min_penetration(self) -> float:
        dmin = 0.0
        for i in range(self.d.ncon):
            dmin = min(dmin, self.d.contact[i].dist)
        return dmin

    def probe_force(self) -> float:
        f6 = np.zeros(6)
        tot = 0.0
        for i in range(self.d.ncon):
            c = self.d.contact[i]
            if self.gm.probe_geom in (c.geom1, c.geom2):
                mujoco.mj_contactForce(self.m, self.d, i, f6)
                tot += f6[0]
        return float(tot)

    def head_contact_force(self) -> float:
        f6 = np.zeros(6)
        tot = 0.0
        for i in range(self.d.ncon):
            c = self.d.contact[i]
            if self.gm.head_geom in (c.geom1, c.geom2):
                mujoco.mj_contactForce(self.m, self.d, i, f6)
                tot += f6[0]
        return float(tot)

    def tip_w(self):
        return self.d.site_xpos[self.gm.tip_site].copy()

    def head_sep(self) -> float:
        return float(np.linalg.norm(self.tip_w() - HEAD_CENTRE_W) - 0.10)

    # -- obs (aegis.obs.v1) --------------------------------------------------------------------------------------
    def obs(self, t=None, ref_override=None):
        t = self.t if t is None else t
        q_ref, dq_ref, wi, contact, _, axis_tgt = (ref_override or self.ref).at(t)
        tip_tgt, _ = self.kin.fk(q_ref)
        tip = self.tip_w()
        z = self.d.site_xmat[self.gm.tip_site].reshape(3, 3)[:, 2]
        o = np.zeros(OBS_DIM, np.float32)
        o[0:N] = self.d.qpos
        o[N:2 * N] = self.d.qvel
        o[2 * N:3 * N] = q_ref
        o[3 * N:4 * N] = dq_ref
        o[4 * N:4 * N + 3] = vec_world_to_base(tip_tgt - tip)
        o[4 * N + 3:4 * N + 6] = vec_world_to_base(np.cross(z, axis_tgt))
        o[4 * N + 6] = self.f_meas
        o[4 * N + 7] = F_TARGET if contact else 0.0
        if wi >= 0:
            o[4 * N + 8 + wi] = 1.0
        return o

    def expert(self, ref_override=None):
        q, dq = self.q, self.dq
        q_ref, dq_ref, wi, contact, _, axis = (ref_override or self.ref).at(self.t)
        M, bias, grav = self.kin.dynamics(q, dq)
        jacp = None
        if contact:
            jacp, _ = self.kin.jac(q)
        tau = expert_torque(q, dq, q_ref, dq_ref, M, bias, F_TARGET if contact else 0.0, jacp, axis)
        return tau, M, bias, grav

    # -- step ------------------------------------------------------------------------------------------------------
    def shove(self, body_name: str, impulse_ns: float, direction_w, duration=0.02):
        b = mujoco.mj_name2id(self.m, mujoco.mjtObj.mjOBJ_BODY, body_name)
        f = impulse_ns / duration * np.asarray(direction_w, float)
        self.ext = (b, f, self.t + duration)

    def step(self, tau):
        self.d.ctrl[:] = np.clip(tau, -TAU_MAX, TAU_MAX)
        for _ in range(PHYS_SUBSTEPS):
            self.d.xfrc_applied[:] = 0.0
            if self.ext is not None and self.t < self.ext[2]:
                self.d.xfrc_applied[self.ext[0], :3] = self.ext[1]
            mujoco.mj_step(self.m, self.d)
        self.t += DT_CTRL
        self.f_meas = self.probe_force()
