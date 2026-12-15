"""
# TEST DOUBLE (contract §10.3)

Stand-ins for the robot, scene and human streams' modules (`world.robot`, `world.scene`,
`world.human`), written to the contract §5.1-§5.3 API so the World can be built and tested before
those streams are merged. Imported ONLY by scenarios' own tests and fixture generator
(`python -m world.scenarios.testing.make_fixtures`), never by World/plantd at run time: the World
takes its providers explicitly (`world.scenarios.providers`), and the default providers are the
real peer modules.

What is real here: the Kinova Gen3 model is the unmodified MuJoCo Menagerie file (commit
c78175e2..., BSD-3-Clause, Copyright (c) 2018, Kinova inc.), loaded read-only from the local clone,
converted to torque motors and given a project-authored probe; physics is MuJoCo. What is a
stand-in: the probe geometry, link proximity spheres (fitted to the collision meshes), the room
(boxes), and the people (capsules on scripted splines). Nothing here is presented as the final
asset of those streams.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from pathlib import Path

import mujoco
import numpy as np

ROOT = Path(__file__).resolve().parents[4]
MENAGERIE_CANDIDATES = [
    os.environ.get("AEGIS_MENAGERIE_DIR", ""),
    str(ROOT / "third_party" / "menagerie"),
    "/tmp/claude-1000/r3d/dl/mujoco_menagerie",
]


def menagerie_dir() -> Path:
    for c in MENAGERIE_CANDIDATES:
        if c and (Path(c) / "kinova_gen3" / "gen3.xml").exists():
            return Path(c)
    raise FileNotFoundError("Kinova Gen3 Menagerie model not found (set AEGIS_MENAGERIE_DIR)")


def _quat_mul(a, b):
    out = np.zeros(4)
    mujoco.mju_mulQuat(out, np.asarray(a, float), np.asarray(b, float))
    return out


def _rot(quat, v):
    out = np.zeros(3)
    mujoco.mju_rotVecQuat(out, np.asarray(v, float), np.asarray(quat, float))
    return out


# ============================================================================================ robot
GEN3_TABLE = {  # contract §2.2
    "q_min": [-2.60, -2.00, -2.60, -2.30, -2.60, -1.90, -2.60],
    "q_max": [2.60, 2.00, 2.60, 2.30, 2.60, 1.90, 2.60],
    "q_hard": [2.90, 2.24, 2.90, 2.57, 2.90, 2.09, 2.90],
    "limit_kind": ["sim", "menagerie", "sim", "menagerie", "sim", "menagerie", "sim"],
    "dq_max": [1.39, 1.39, 1.39, 1.39, 1.22, 1.22, 1.22],
    "tau_max": [105, 105, 105, 105, 52, 52, 52],
    "tau_cont": [39, 39, 39, 39, 9, 9, 9],
    "damping": [0.5, 0.5, 0.5, 0.5, 0.3, 0.3, 0.3],
    "frictionloss": [0.3, 0.3, 0.3, 0.3, 0.2, 0.2, 0.2],
}
GEN3_LINKS = ["shoulder_link", "half_arm_1_link", "half_arm_2_link", "forearm_link", "spherical_wrist_1_link",
              "spherical_wrist_2_link", "bracelet_link", "probe"]
PROBE_LEN = 0.14


@dataclass
class RobotSpec:
    name: str
    n: int
    params: dict
    mjcf_path: Path | None
    _builder: object = None

    def build_spec(self) -> mujoco.MjSpec:
        return self._builder()

    def attach(self, parent: mujoco.MjSpec, site: str = "robot_mount", prefix: str = "r_") -> None:
        child = self.build_spec()
        root = child.worldbody.first_body()
        parent.site(site).attach_body(root, prefix, "")


def _gen3_spec() -> mujoco.MjSpec:
    t = GEN3_TABLE
    s = mujoco.MjSpec.from_file(str(menagerie_dir() / "kinova_gen3" / "gen3.xml"))
    s.option.integrator = mujoco.mjtIntegrator.mjINT_IMPLICITFAST
    for k in list(s.keys):
        s.delete(k)
    for a in list(s.actuators):
        s.delete(a)
    for j in range(7):
        jt = s.joint(f"joint_{j + 1}")
        jt.limited = mujoco.mjtLimited.mjLIMITED_TRUE
        jt.range = [-t["q_hard"][j], t["q_hard"][j]]
        jt.damping = [t["damping"][j], 0, 0]
        jt.frictionloss = t["frictionloss"][j]
        jt.solref_limit = [0.004, 1.0]       # stiff mechanical stop
        a = s.add_actuator(name=f"act_{j + 1}", target=f"joint_{j + 1}", trntype=mujoco.mjtTrn.mjTRN_JOINT)
        a.gaintype = mujoco.mjtGain.mjGAIN_FIXED
        a.gainprm[0] = 1.0
        a.biastype = mujoco.mjtBias.mjBIAS_NONE
        a.ctrllimited = mujoco.mjtLimited.mjLIMITED_TRUE
        a.ctrlrange = [-t["tau_max"][j], t["tau_max"][j]]
    # base_link is welded to the world, so MuJoCo's parent-child contact filter does not apply to it: without
    # this exclude the base and shoulder meshes touch and friction locks joint_1 (found in testing)
    s.add_exclude(bodyname1="base_link", bodyname2="shoulder_link")
    br = s.body("bracelet_link")
    # project-authored probe at Menagerie pinch_site (pos 0 0 -0.061525, quat 0 1 0 0); +Z = out of the face
    p = br.add_body(name="probe", pos=[0, 0, -0.061525], quat=[0, 1, 0, 0])
    p.add_geom(name="probe_shell", type=mujoco.mjtGeom.mjGEOM_BOX, size=[0.0325, 0.011, 0.06], pos=[0, 0, 0.06],
               mass=0.22, rgba=[0.85, 0.87, 0.9, 1])
    p.add_geom(name="probe_face", type=mujoco.mjtGeom.mjGEOM_BOX, size=[0.0325, 0.011, 0.01], pos=[0, 0, 0.13],
               mass=0.03, friction=[0.4, 0.005, 0.0001], rgba=[0.2, 0.2, 0.22, 1])
    p.add_site(name="probe_tip", pos=[0, 0, PROBE_LEN])
    p.add_site(name="ft_site", pos=[0, 0, 0.0])
    p.add_site(name="payload_site", pos=[0, 0.03, 0.04])
    p.add_camera(name="cam_tool", pos=[0, -0.05, 0.02], quat=[0, 0, 1, 0])
    pl = p.add_body(name="payload", pos=[0, 0.03, 0.04])
    pl.add_geom(name="payload_geom", type=mujoco.mjtGeom.mjGEOM_SPHERE, size=[0.02], mass=1e-6,
                contype=0, conaffinity=0, rgba=[0.9, 0.5, 0.1, 0.0])
    s.add_sensor(name="ft_force", type=mujoco.mjtSensor.mjSENS_FORCE, objtype=mujoco.mjtObj.mjOBJ_SITE,
                 objname="ft_site")
    s.add_sensor(name="ft_torque", type=mujoco.mjtSensor.mjSENS_TORQUE, objtype=mujoco.mjtObj.mjOBJ_SITE,
                 objname="ft_site")
    return s


def _fit_spheres(model, data, body_names) -> list:
    """<= 3 spheres per link along the principal axis of its collision mesh vertices (body frame)."""
    out = []
    for bn in body_names:
        bid = model.body(bn).id
        pts = []
        for g in range(model.ngeom):
            if model.geom_bodyid[g] != bid or model.geom_contype[g] == 0 and model.geom_conaffinity[g] == 0:
                continue
            if model.geom_type[g] == mujoco.mjtGeom.mjGEOM_MESH:
                mid = model.geom_dataid[g]
                v = model.mesh_vert[model.mesh_vertadr[mid]:model.mesh_vertadr[mid] + model.mesh_vertnum[mid]]
            elif model.geom_type[g] == mujoco.mjtGeom.mjGEOM_BOX:
                sz = model.geom_size[g]
                v = np.array([[x, y, z] for x in (-sz[0], sz[0]) for y in (-sz[1], sz[1]) for z in (-sz[2], sz[2])])
            else:
                continue
            R = np.zeros(9)
            mujoco.mju_quat2Mat(R, model.geom_quat[g])
            pts.append(v @ R.reshape(3, 3).T + model.geom_pos[g])
        if not pts:
            out.append([])
            continue
        P = np.vstack(pts)
        c = P.mean(0)
        _, _, vt = np.linalg.svd(P - c, full_matrices=False)
        ax = vt[0]
        proj = (P - c) @ ax
        lo, hi = proj.min(), proj.max()
        k = 3 if hi - lo > 0.12 else 1
        sph = []
        for i in range(k):
            a = lo + (hi - lo) * (i + 0.5) / k
            ctr = c + a * ax
            seg = np.abs(proj - a) <= (hi - lo) / k * 0.75
            r = float(np.max(np.linalg.norm(P[seg] - ctr, axis=1))) if seg.any() else 0.05
            sph.append([float(ctr[0]), float(ctr[1]), float(ctr[2]), min(r, 0.065)])
        out.append(sph)
    return out


def _gen3_params() -> dict:
    t = GEN3_TABLE
    m = _gen3_spec().compile()
    d = mujoco.MjData(m)
    return {
        "schema": "aegis.robot.v1", "robot": "gen3", "robot_id": 2, "n": 7,
        "source": {"repo": "google-deepmind/mujoco_menagerie", "commit": "c78175e250ba36b0c131b8886bdce64eb77bb22a",
                   "license": "BSD-3-Clause", "copyright": "Copyright (c) 2018, Kinova inc."},
        "joint_names": [f"joint_{i + 1}" for i in range(7)], "link_bodies": GEN3_LINKS,
        "q_min": t["q_min"], "q_max": t["q_max"], "q_hard_min": [-x for x in t["q_hard"]], "q_hard_max": t["q_hard"],
        "limit_kind": t["limit_kind"], "delta": 0.05, "dq_max": t["dq_max"], "tau_max": t["tau_max"],
        "tau_cont": t["tau_cont"], "damping": t["damping"], "frictionloss": t["frictionloss"],
        "payload_nominal_kg": 0.0, "payload_max_kg": 1.0,
        "tool": {"body": "probe", "probe_tip": [0, 0, PROBE_LEN], "probe_normal": [0, 0, 1]},
        "spheres": _fit_spheres(m, d, GEN3_LINKS),
        "base_in_world": {"pos": [0.15, -0.66, 0.74], "quat": [0.70710678, 0, 0, 0.70710678]},
        "home_q": [0.0, 0.35, 0.0, 1.6, 0.0, 1.0, 1.5708],
        "verified": {"dq_max": "assumed", "tau_max": "menagerie-forcerange"},
        "_test_double": True,
    }


PLANAR2_MJCF = Path(__file__).resolve().parents[3] / "plant.py"


def _planar2_spec() -> mujoco.MjSpec:
    """The v1 MuJoCoArm model (host_sim/plant.py) as a robot spec, with REAL MuJoCo hard stops at
    q_limit + 0.45 rad instead of v1's position clamp."""
    from plant import MuJoCoArm
    return mujoco.MjSpec.from_string(_planar2_xml(MuJoCoArm()))


def _planar2_xml(arm) -> str:
    import aegis_params as P
    m = arm.model
    hs = 0.45
    return f"""
<mujoco model="planar2">
  <compiler angle="radian"/>
  <option timestep="0.001" integrator="RK4"/>
  <worldbody>
    <body name="base_link">
      <geom name="base_geom" type="box" size="0.05 0.05 0.03" pos="0 0 0.03" mass="1" rgba="0.3 0.3 0.35 1" contype="0" conaffinity="0"/>
      <body name="link1" pos="0 0 0">
        <joint name="joint_1" type="hinge" axis="0 1 0" damping="{P.DAMPING[0]}" armature="{m.dof_armature[0]:.9g}"
               limited="true" range="{P.Q_MIN[0] - hs} {P.Q_MAX[0] + hs}" solreflimit="0.004 1"/>
        <geom name="link1_geom" type="capsule" fromto="0 0 0 0 0 -0.3" size="0.03" mass="0.0001" rgba="0.7 0.7 0.75 1"/>
        <body name="link1mass" pos="0 0 -0.15"><inertial pos="0 0 0" mass="{m.body_mass[2]:.9g}" diaginertia="1e-5 1e-5 1e-5"/></body>
        <body name="link2" pos="0 0 -0.3">
          <joint name="joint_2" type="hinge" axis="0 1 0" damping="{P.DAMPING[1]}" armature="{m.dof_armature[1]:.9g}"
                 limited="true" range="{P.Q_MIN[1] - hs} {P.Q_MAX[1] + hs}" solreflimit="0.004 1"/>
          <geom name="link2_geom" type="capsule" fromto="0 0 0 0 0 -0.6" size="0.025" mass="0.0001" rgba="0.7 0.7 0.75 1"/>
          <body name="link2mass" pos="0 0 -0.3"><inertial pos="0 0 0" mass="{m.body_mass[4]:.9g}" diaginertia="1e-5 1e-5 1e-5"/></body>
          <body name="probe" pos="0 0 -0.6"><site name="probe_tip" pos="0 0 0" quat="0 1 0 0"/>
            <site name="ft_site"/><site name="payload_site"/>
            <body name="payload"><geom name="payload_geom" type="sphere" size="0.02" mass="1e-6" contype="0" conaffinity="0" rgba="0.9 0.5 0.1 0"/></body>
          </body>
        </body>
      </body>
    </body>
  </worldbody>
  <actuator>
    <motor name="act_1" joint="joint_1" gear="1" ctrllimited="true" ctrlrange="-{P.TAU_MAX[0]} {P.TAU_MAX[0]}"/>
    <motor name="act_2" joint="joint_2" gear="1" ctrllimited="true" ctrlrange="-{P.TAU_MAX[1]} {P.TAU_MAX[1]}"/>
  </actuator>
  <sensor><force name="ft_force" site="ft_site"/><torque name="ft_torque" site="ft_site"/></sensor>
</mujoco>"""


def _planar2_params() -> dict:
    import aegis_params as P
    return {
        "schema": "aegis.robot.v1", "robot": "planar2", "robot_id": 1, "n": 2,
        "joint_names": ["joint_1", "joint_2"], "link_bodies": ["link1", "link2", "probe"],
        "q_min": list(P.Q_MIN), "q_max": list(P.Q_MAX),
        "q_hard_min": [P.Q_MIN[0] - 0.45, P.Q_MIN[1] - 0.45], "q_hard_max": [P.Q_MAX[0] + 0.45, P.Q_MAX[1] + 0.45],
        "limit_kind": ["sim", "sim"], "delta": P.DELTA, "dq_max": list(P.DQ_MAX), "tau_max": list(P.TAU_MAX),
        "tau_cont": list(P.TAU_MAX), "damping": list(P.DAMPING), "frictionloss": [0.0, 0.0],
        "payload_nominal_kg": 0.0, "payload_max_kg": 0.25,
        "tool": {"body": "probe", "probe_tip": [0, 0, 0], "probe_normal": [0, 0, 1]},
        "spheres": [[[0, 0, -0.15, 0.04]], [[0, 0, -0.15, 0.035], [0, 0, -0.45, 0.035]], [[0, 0, 0, 0.03]]],
        "base_in_world": {"pos": [0.0, 0.0, 1.2], "quat": [1, 0, 0, 0]},
        "home_q": [0.0, 0.0], "_test_double": True,
    }


def load_robot(name: str) -> RobotSpec:
    if name == "gen3":
        return RobotSpec("gen3", 7, _gen3_params(), menagerie_dir() / "kinova_gen3" / "gen3.xml", _gen3_spec)
    if name == "planar2":
        return RobotSpec("planar2", 2, _planar2_params(), PLANAR2_MJCF, _planar2_spec)
    raise ValueError(name)


class Kin:
    """MuJoCo-backed kinematics in the robot base frame (the real `world.robot.Kin` is pure numpy)."""

    def __init__(self, spec: RobotSpec, payload_kg: float = 0.0) -> None:
        self.spec = spec
        self.n = spec.n
        self.m = spec.build_spec().compile()
        self.m.opt.gravity[:] = [0, 0, -9.81]
        self.d = mujoco.MjData(self.m)
        self.tip = self.m.site("probe_tip").id
        pb = self.m.body("payload").id
        self.m.body_mass[pb] = max(payload_kg, 1e-6)
        bw = spec.params["base_in_world"]
        self.bpos = np.array(bw["pos"], float)
        self.bquat = np.array(bw["quat"], float)
        # base_in_world rotates gravity in the base frame (gen3: yaw only, so gravity is unchanged)
        g_w = np.array([0, 0, -9.81])
        qi = np.zeros(4)
        mujoco.mju_negQuat(qi, self.bquat)
        self.m.opt.gravity[:] = _rot(qi, g_w)
        self.links = [self.m.body(b).id for b in spec.params["link_bodies"]]

    def _fwd(self, q, dq=None):
        self.d.qpos[:self.n] = q
        self.d.qvel[:self.n] = 0 if dq is None else dq
        mujoco.mj_forward(self.m, self.d)

    def fk_tool(self, q):
        self._fwd(q)
        quat = np.zeros(4)
        mujoco.mju_mat2Quat(quat, self.d.site_xmat[self.tip])
        return self.d.site_xpos[self.tip].copy(), quat

    def jac_tool(self, q):
        self._fwd(q)
        jp, jr = np.zeros((3, self.m.nv)), np.zeros((3, self.m.nv))
        mujoco.mj_jacSite(self.m, self.d, jp, jr, self.tip)
        return np.vstack([jp, jr])[:, :self.n]

    def mass(self, q):
        self._fwd(q)
        M = np.zeros((self.m.nv, self.m.nv))
        mujoco.mj_fullM(self.m, self.d, M)
        return M[:self.n, :self.n]

    def bias(self, q, dq):
        self._fwd(q, dq)
        return self.d.qfrc_bias[:self.n].copy()

    def gravity(self, q):
        return self.bias(q, np.zeros(self.n))

    def sphere_centres(self, q):
        self._fwd(q)
        out = []
        for bid, sph in zip(self.links, self.spec.params["spheres"]):
            R = self.d.xmat[bid].reshape(3, 3)
            for s in sph:
                c = self.d.xpos[bid] + R @ np.array(s[:3])
                out.append([c[0], c[1], c[2], s[3]])
        return np.array(out)

    def ik(self, pos_b, quat_b, q0, iters=200):
        """Damped least squares on position + orientation, joint-limit aware (software limits)."""
        p = self.spec.params
        lo = np.array(p["q_min"]) + p["delta"] + 0.02
        hi = np.array(p["q_max"]) - p["delta"] - 0.02
        q = np.clip(np.array(q0, float), lo, hi)
        err_m = 1e9
        for _ in range(iters):
            pos, quat = self.fk_tool(q)
            ep = np.asarray(pos_b) - pos
            qc = np.zeros(4)
            mujoco.mju_negQuat(qc, quat)
            qe = _quat_mul(quat_b, qc)
            er = np.zeros(3)
            mujoco.mju_quat2Vel(er, qe, 1.0)
            err_m = float(np.linalg.norm(ep))
            if err_m < 1e-4 and np.linalg.norm(er) < 1e-3:
                break
            J = self.jac_tool(q)
            e = np.concatenate([ep, 0.3 * er])
            W = np.diag([1, 1, 1, 0.3, 0.3, 0.3])
            dq = J.T @ np.linalg.solve(J @ J.T + 1e-4 * np.eye(6), W @ e)
            q = np.clip(q + np.clip(dq, -0.2, 0.2), lo, hi)
        pos, _ = self.fk_tool(q)
        err_m = float(np.linalg.norm(np.asarray(pos_b) - pos))
        return q, err_m < 5e-3, err_m

    def base_to_world(self, p_b):
        return self.bpos + _rot(self.bquat, p_b)

    def world_to_base(self, p_w):
        qi = np.zeros(4)
        mujoco.mju_negQuat(qi, self.bquat)
        return _rot(qi, np.asarray(p_w, float) - self.bpos)


class RobotDouble:
    load_robot = staticmethod(load_robot)
    Kin = Kin


# ============================================================================================ scene
SCENE_SITES = {"robot_mount": ([0.15, -0.66, 0.74], [0.70710678, 0, 0, 0.70710678]),
               "iv_pump": ([-0.70, 0.62, 1.2], [1, 0, 0, 0]), "nurse_door": ([2.05, -2.0, 0.0], [1, 0, 0, 0])}
SCENE_CAMERAS = ("cam_hero", "cam_bedside", "cam_top", "cam_door", "cam_monitor", "cam_wide")
SCENE_VARIANTS = ("icu_bay", "empty")


def _cam(wb, name, pos, target):
    pos, target = np.array(pos, float), np.array(target, float)
    fwd = target - pos
    fwd /= np.linalg.norm(fwd)
    right = np.cross(fwd, [0, 0, 1.0])
    right /= np.linalg.norm(right)
    up = np.cross(right, fwd)
    R = np.column_stack([right, up, -fwd])
    quat = np.zeros(4)
    mujoco.mju_mat2Quat(quat, R.flatten())
    wb.add_camera(name=name, pos=pos.tolist(), quat=quat.tolist(), fovy=50)


def build_scene(spec: mujoco.MjSpec, variant: str = "icu_bay") -> None:
    wb = spec.worldbody
    spec.visual.global_.offwidth = 1920
    spec.visual.global_.offheight = 1080
    wb.add_geom(name="scene_floor", type=mujoco.mjtGeom.mjGEOM_PLANE, size=[2.5, 2.25, 0.05],
                rgba=[0.55, 0.57, 0.55, 1])
    wb.add_light(name="scene_overhead_light", pos=[0.1, 0, 2.55], dir=[0, 0, -1], castshadow=True)
    if variant == "empty":
        wb.add_site(name="robot_mount", pos=[0.0, 0.0, 1.2], quat=[1, 0, 0, 0])
        _cam(wb, "cam_hero", [0, -2.2, 1.2], [0, 0, 0.9])
        _cam(wb, "cam_top", [0, -0.01, 3.0], [0, 0, 0])
        return
    pos, quat = SCENE_SITES["robot_mount"]
    wb.add_site(name="robot_mount", pos=pos, quat=quat)
    wb.add_geom(name="scene_bed", type=mujoco.mjtGeom.mjGEOM_BOX, size=[1.025, 0.46, 0.35], pos=[0, 0, 0.35],
                rgba=[0.9, 0.92, 0.95, 1])
    wb.add_geom(name="scene_robot_cart", type=mujoco.mjtGeom.mjGEOM_BOX, size=[0.275, 0.225, 0.36],
                pos=[0.15, -0.66, 0.37], rgba=[0.35, 0.37, 0.4, 1])
    wb.add_geom(name="scene_iv_pole", type=mujoco.mjtGeom.mjGEOM_CYLINDER, size=[0.015, 1.0],
                pos=[-0.70, 0.62, 1.0], rgba=[0.75, 0.75, 0.8, 1])
    wb.add_site(name="iv_pump", pos=SCENE_SITES["iv_pump"][0])
    wb.add_site(name="nurse_door", pos=SCENE_SITES["nurse_door"][0])
    _cam(wb, "cam_hero", [1.4, 1.2, 1.7], [-0.1, -0.2, 0.9])
    _cam(wb, "cam_bedside", [0.4, -1.8, 1.1], [-0.1, -0.2, 0.9])
    _cam(wb, "cam_top", [0, -0.01, 2.7], [0, 0, 0.8])
    _cam(wb, "cam_door", [2.0, -2.0, 1.6], [0, 0, 0.9])
    _cam(wb, "cam_monitor", [-1.3, 0.7, 1.65], [0, -0.3, 0.9])
    _cam(wb, "cam_wide", [2.3, 2.0, 2.3], [0, 0, 0.6])


class SceneDouble:
    build_scene = staticmethod(build_scene)
    SCENE_SITES = SCENE_SITES
    SCENE_CAMERAS = SCENE_CAMERAS
    SCENE_VARIANTS = SCENE_VARIANTS


# ============================================================================================ humans
@dataclass
class Sphere:
    c_w: list
    r: float
    v_w: list
    human_id: int
    kind: int


SKIN_Z = 0.92
SCAN_WINDOWS = {
    "RUQ": {"site": "patient_scan_RUQ", "pos_w": [-0.22, -0.11, SKIN_Z], "normal_w": [0, 0, 1], "axis_w": [1, 0, 0]},
    "LUQ": {"site": "patient_scan_LUQ", "pos_w": [-0.22, 0.11, SKIN_Z], "normal_w": [0, 0, 1], "axis_w": [1, 0, 0]},
    "SUBX": {"site": "patient_scan_SUBX", "pos_w": [-0.36, 0.0, SKIN_Z], "normal_w": [0, 0, 1], "axis_w": [0, 1, 0]},
    "SUPRA": {"site": "patient_scan_SUPRA", "pos_w": [0.18, 0.0, SKIN_Z], "normal_w": [0, 0, 1], "axis_w": [0, 1, 0]},
}
SKIN_FORCE_CURVE: list = []   # the human stream measures this; the double does not claim one

# patient segments: (name, fromto or centre, radius, kind)
_PATIENT = [
    ("patient_torso", [-0.48, 0, 0.80, 0.30, 0, 0.80], 0.12, 2),
    ("patient_head", [-0.78, 0, 0.82], 0.10, 3),
    ("patient_leg_r", [0.32, -0.10, 0.78, 1.0, -0.10, 0.78], 0.07, 2),
    ("patient_leg_l", [0.32, 0.10, 0.78, 1.0, 0.10, 0.78], 0.07, 2),
    ("patient_arm_r", [-0.48, -0.20, 0.78, 0.10, -0.22, 0.76], 0.045, 2),
    ("patient_arm_l", [-0.48, 0.20, 0.78, 0.10, 0.22, 0.76], 0.045, 2),
]
# nurse segments in the nurse's local frame (x forward, z up; feet at origin)
_NURSE = [("nurse_torso", [0, 0, 1.0, 0, 0, 1.45], 0.16), ("nurse_head", [0, 0, 1.62], 0.11),
          ("nurse_legs", [0, 0, 0.1, 0, 0, 0.95], 0.13), ("nurse_upperarm_r", None, 0.045),
          ("nurse_forearm_r", None, 0.04), ("nurse_hand_r", None, 0.05)]


def attach_humans(spec: mujoco.MjSpec, cast=("patient", "nurse")) -> None:
    wb = spec.worldbody
    if "patient" in cast:
        for name, geo, r, kind in _PATIENT:
            b = wb.add_body(name=name, mocap=True)
            soft = dict(solref=[0.02, 1.0], solimp=[0.5, 0.95, 0.02, 0.5, 2])   # soft tissue-like contact
            if len(geo) == 6:
                b.add_geom(name=name + "_geom", type=mujoco.mjtGeom.mjGEOM_CAPSULE, fromto=geo, size=[r, 0, 0],
                           rgba=[0.86, 0.72, 0.62, 1], **soft)
            else:
                b.pos = geo
                b.add_geom(name=name + "_geom", type=mujoco.mjtGeom.mjGEOM_SPHERE, size=[r, 0, 0],
                           rgba=[0.86, 0.72, 0.62, 1], **soft)
        torso = spec.body("patient_torso")
        for w, v in SCAN_WINDOWS.items():
            torso.add_site(name=v["site"], pos=v["pos_w"])
    if "nurse" in cast:
        soft = dict(solref=[0.02, 1.0], solimp=[0.5, 0.95, 0.02, 0.5, 2])
        for name, geo, r in _NURSE:
            b = wb.add_body(name=name, mocap=True, pos=[3.0, -3.0, 0])
            if geo is None or len(geo) == 6:
                ft = geo if geo else [0, 0, 0, 0, 0, 0.28]   # limb capsules along local +z
                b.add_geom(name=name + "_geom", type=mujoco.mjtGeom.mjGEOM_CAPSULE, fromto=ft, size=[r, 0, 0],
                           rgba=[0.35, 0.55, 0.75, 1], **soft)
            else:
                b.add_geom(name=name + "_geom", type=mujoco.mjtGeom.mjGEOM_SPHERE, size=[r, 0, 0], pos=geo,
                           rgba=[0.85, 0.7, 0.6, 1], **soft)


def _smooth(x):
    x = min(1.0, max(0.0, x))
    return x * x * (3 - 2 * x)


class HumanAnimator:
    """Scripted kinematic people. Deterministic in (seed, t, script history)."""

    REACH_TARGET = np.array([-0.55, 0.30, 1.15])
    STAND = np.array([-0.10, -1.05, 0.0])
    DOOR = np.array([2.05, -2.0, 0.0])

    def __init__(self, model, seed: int = 0) -> None:
        self.model = model
        self.seed = seed
        self.script = None
        self.t0 = None
        self.speed = 1.0
        self.triggers: list[tuple[str, float]] = []
        self._ev: list[dict] = []
        self._emitted: set = set()
        self.mocap = {}
        for i in range(model.nbody):
            nm = model.body(i).name
            if model.body_mocapid[i] >= 0:
                self.mocap[nm] = model.body_mocapid[i]
        self._prev_spheres = None

    def start(self, script: str, t: float) -> None:
        if script not in ("iv_reach", "handover", "fast_lean", "idle_outside"):
            raise ValueError(script)
        self.script, self.t0 = script, t
        self.speed = 2.0 if script == "fast_lean" else 1.0
        self._emitted = set()

    def trigger(self, kind: str, t: float) -> None:
        if kind not in ("cough", "arm_lift"):
            raise ValueError(kind)
        self.triggers.append((kind, t))
        self._ev.append({"kind": kind, "t": t})

    # ---------------------------------------------------------------- poses
    def _patient(self, t):
        breath = 0.006 * math.sin(2 * math.pi * 14 / 60 * t)
        cough = 0.0
        arm = 0.0
        for kind, tk in self.triggers:
            if kind == "cough" and tk <= t <= tk + 0.4:
                cough = 0.015 * math.sin(math.pi * (t - tk) / 0.4)
            if kind == "arm_lift" and tk <= t <= tk + 2.4:
                arm = _smooth((t - tk) / 1.2) if t < tk + 1.2 else 1.0 - _smooth((t - tk - 1.2) / 1.2)
        return breath + cough, arm

    def _nurse(self, t):
        """(base position, yaw, right-hand target) or None when outside."""
        if self.script is None or t < self.t0:
            return None
        s = (t - self.t0) * self.speed
        walk_in, reach_in, hold, reach_out, walk_out = 2.4, 1.5, 2.5, 1.5, 2.4
        if self.script == "idle_outside":
            return self.DOOR + np.array([0.3, -0.3, 0]), math.pi * 0.75, None
        target = self.REACH_TARGET if self.script != "handover" else np.array([0.30, -0.66, 0.95])
        T = [walk_in, walk_in + reach_in, walk_in + reach_in + hold, walk_in + reach_in + hold + reach_out,
             walk_in + reach_in + hold + reach_out + walk_out]
        if s < T[0]:
            a = _smooth(s / walk_in)
            return self.DOOR + a * (self.STAND - self.DOOR), math.atan2(*(self.STAND - self.DOOR)[1::-1]), None
        if s < T[3]:
            if s < T[1]:
                a = _smooth((s - T[0]) / reach_in)
            elif s < T[2]:
                a = 1.0
            else:
                a = 1.0 - _smooth((s - T[2]) / reach_out)
            return self.STAND, math.pi / 2, (a, target)
        if s < T[4]:
            a = _smooth((s - T[3]) / walk_out)
            return self.STAND + a * (self.DOOR - self.STAND), math.atan2(*(self.DOOR - self.STAND)[1::-1]), None
        return None

    def _nurse_segments(self, t):
        # memoised: the world asks for the same instants several times per tick (apply on both twins, spheres
        # at t and t - 0.01)
        cache = self.__dict__.setdefault("_segcache", {})
        key = (round(t, 9), self.t0, self.script)
        if key not in cache:
            if len(cache) > 8:
                cache.clear()
            cache[key] = self._nurse_segments_uncached(t)
        return cache[key]

    def _nurse_segments_uncached(self, t):
        st = self._nurse(t)
        if st is None:
            return None
        base, yaw, reach = st
        c, s = math.cos(yaw), math.sin(yaw)
        R = np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])
        lean = 0.0 if reach is None else 0.25 * reach[0]
        shoulder = base + R @ np.array([lean * 0.6, -0.20, 1.42])
        rest_hand = base + R @ np.array([0.05, -0.22, 0.85])
        if reach is None:
            hand = rest_hand
        else:
            a = reach[0]
            # the reach arcs up over the arm (contract §1.3: the hand passes over the robot's forearm, close
            # to it but not through it); a straight line from the hip would sweep through the scan area
            hand = rest_hand + a * (reach[1] - rest_hand) + np.array([0, 0, 0.55 * math.sin(math.pi * min(a, 1.0))])
        d = hand - shoulder
        L = np.linalg.norm(d)
        elbow = shoulder + 0.5 * d + (np.array([0, 0, -0.08]) if L < 0.6 else 0)
        return {"base": base, "R": R, "lean": lean, "shoulder": shoulder, "elbow": elbow, "hand": hand}

    def apply(self, t: float, data) -> None:
        key = (round(t, 9), self.t0, self.script)
        if getattr(self, "_apply_key", None) == key:       # same instant on the other twin: copy the poses
            data.mocap_pos[:] = self._apply_pos
            data.mocap_quat[:] = self._apply_quat
            return
        self._apply_uncached(t, data)
        self._apply_key = key
        self._apply_pos = data.mocap_pos.copy()
        self._apply_quat = data.mocap_quat.copy()

    def _apply_uncached(self, t: float, data) -> None:
        rise, arm = self._patient(t)
        for name, geo, r, kind in _PATIENT:
            mid = self.mocap.get(name)
            if mid is None:
                continue
            dz = rise if name == "patient_torso" else 0.0
            data.mocap_pos[mid] = [0, 0, dz] if len(geo) == 6 else geo
            if name == "patient_arm_r" and arm > 0:
                data.mocap_pos[mid] = [0, 0, 0.25 * arm]
        seg = self._nurse_segments(t)
        for name, geo, r in _NURSE:
            mid = self.mocap.get(name)
            if mid is None:
                continue
            if seg is None:
                data.mocap_pos[mid] = [3.0, -3.0, -5.0]
                continue
            if name in ("nurse_torso", "nurse_head", "nurse_legs"):
                data.mocap_pos[mid] = seg["base"] + (seg["R"] @ np.array([seg["lean"], 0, 0]) if name != "nurse_legs"
                                                     else 0)
                q = np.zeros(4)
                mujoco.mju_mat2Quat(q, seg["R"].flatten())
                data.mocap_quat[mid] = q
            else:
                a, b = {"nurse_upperarm_r": ("shoulder", "elbow"), "nurse_forearm_r": ("elbow", "hand"),
                        "nurse_hand_r": ("hand", "hand")}[name]
                pa, pb = seg[a], seg[b]
                data.mocap_pos[mid] = pa
                v = pb - pa
                if np.linalg.norm(v) < 1e-6:
                    v = np.array([1.0, 0, 0])
                q = np.zeros(4)
                mujoco.mju_quatZ2Vec(q, v)
                data.mocap_quat[mid] = q

    def spheres(self, t: float) -> list[Sphere]:
        out = self._spheres_at(t)
        prev = self._spheres_at(t - 0.01)
        V = ((np.array([s.c_w for s in out]) - np.array([p.c_w for p in prev])) / 0.01).tolist() if out else []
        for s, v in zip(out, V):
            s.v_w = v
        return out

    def sphere_arrays(self, t: float):
        """same spheres as spheres(t), as arrays (C, R, V, H, K) — the world's per-tick fast path"""
        C, R, H, K = self._arrays_at(t)
        C0 = self._arrays_at(t - 0.01)[0]
        V = (C - C0) / 0.01 if len(C) == len(C0) else np.zeros_like(C)
        return C, R, V, H, K

    def _arrays_at(self, t):
        rise, arm = self._patient(t)
        Cs, Rs, Hs, Ks = [], [], [], []
        for name, C, r, K in self._patient_template():
            if name == "patient_torso":
                C = C + [0, 0, rise]
            elif name == "patient_arm_r":
                C = C + [0, 0, 0.25 * arm]
            Cs.append(C); Rs.append(np.full(len(C), r)); Hs.append(np.ones(len(C), int)); Ks.append(K)
        seg = self._nurse_segments(t)
        if seg is not None:                                  # same decomposition as _spheres_at, vectorised
            base, R, lean = seg["base"], seg["R"], seg["lean"]
            z = np.array([0.3, 0.7, 1.05, 1.3])
            body = base + np.stack([lean * z / 1.4, np.zeros(4), z], axis=1) @ R.T
            head = base + R @ np.array([lean, 0, 1.62])
            f = (np.arange(3) + 0.5)[:, None] / 3
            ua = seg["shoulder"] + (seg["elbow"] - seg["shoulder"]) * f
            fa = seg["elbow"] + (seg["hand"] - seg["elbow"]) * f
            Cs.append(np.vstack([body, head[None], ua, fa, seg["hand"][None]]))
            Rs.append(np.array([0.17] * 4 + [0.11] + [0.05] * 3 + [0.045] * 3 + [0.06]))
            Hs.append(np.full(12, 2, int))
            Ks.append(np.ones(12, int))
        return np.concatenate(Cs), np.concatenate(Rs), np.concatenate(Hs), np.concatenate(Ks)

    def _patient_template(self):
        """static patient sphere decomposition (centres at rise = arm = 0), built once"""
        if getattr(self, "_ptpl", None) is None:
            tpl = []
            wins = np.array([w["pos_w"][:2] for w in SCAN_WINDOWS.values()], float)
            for name, geo, r, kind in _PATIENT:
                if len(geo) == 6:
                    a, b = np.array(geo[:3], float), np.array(geo[3:], float)
                    n = max(2, int(np.linalg.norm(b - a) / r) + 1)
                    C = a + (b - a) * (np.arange(n)[:, None] / (n - 1))
                    K = np.full(n, kind, int)
                    if name == "patient_torso":
                        near = np.linalg.norm(C[:, None, :2] - wins[None], axis=2).min(axis=1)
                        K[near < 0.16] = 4
                else:
                    C, K = np.array([geo], float), np.array([kind], int)
                tpl.append((name, C, float(r), K))
            self._ptpl = tpl
        return self._ptpl

    def _spheres_at(self, t):
        rise, arm = self._patient(t)
        out = []
        for name, C, r, K in self._patient_template():
            if name == "patient_torso":
                C = C + [0, 0, rise]
            elif name == "patient_arm_r":
                C = C + [0, 0, 0.25 * arm]
            out.extend(Sphere(c.tolist(), r, [0, 0, 0], 1, int(k)) for c, k in zip(C, K))
        seg = self._nurse_segments(t)
        if seg is not None:
            base, R = seg["base"], seg["R"]
            for z in (0.3, 0.7, 1.05, 1.3):
                out.append(Sphere(list(base + R @ np.array([seg["lean"] * z / 1.4, 0, z])), 0.17, [0, 0, 0], 2, 1))
            out.append(Sphere(list(base + R @ np.array([seg["lean"], 0, 1.62])), 0.11, [0, 0, 0], 2, 1))
            for a, b, r in (("shoulder", "elbow", 0.05), ("elbow", "hand", 0.045)):
                for i in range(3):
                    out.append(Sphere(list(seg[a] + (seg[b] - seg[a]) * (i + 0.5) / 3), r, [0, 0, 0], 2, 1))
            out.append(Sphere(list(seg["hand"]), 0.06, [0, 0, 0], 2, 1))
        return out

    def events(self, t0: float, t1: float) -> list[dict]:
        out = [e for e in self._ev if t0 <= e["t"] < t1]
        if self.script in ("iv_reach", "handover", "fast_lean") and self.t0 is not None:
            sp = self.speed
            for kind, s in (("human_enter", 0.0), ("human_reach_peak", 3.9), ("human_exit", 10.3)):
                tt = self.t0 + s / sp
                if t0 <= tt < t1 and (kind, self.t0) not in self._emitted:
                    self._emitted.add((kind, self.t0))
                    out.append({"kind": kind, "t": tt})
        return out


class HumanDouble:
    attach_humans = staticmethod(attach_humans)
    HumanAnimator = HumanAnimator
    SCAN_WINDOWS = SCAN_WINDOWS
    SKIN_FORCE_CURVE = SKIN_FORCE_CURVE
    Sphere = Sphere


def providers():
    from world.scenarios.providers import Providers
    return Providers(robot=RobotDouble, scene=SceneDouble, human=HumanDouble, label="test-double")
