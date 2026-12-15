"""Build the MuJoCo model the renderer draws, and map recorded samples onto it.

Model sources (chosen explicitly; the choice is printed and written to every sidecar):

``world``
    The contract World (``world.scenarios.world.World``, §5.4): one ``MjModel`` with the scene, the robot (prefix
    ``r_``) and the humans. This is the geometry that was actually simulated. Not on ``mega-cook`` yet; used as soon
    as it is importable.
``planar2_v1``
    The shipped v1 2-DOF plant (``host_sim/plant.py``, ``MuJoCoArm``) loaded *unchanged* for kinematics, placed in a
    render-native staging room (floor, walls, gantry, lights, cameras, limit wedges and hard-stop blocks). Every
    added geom is visual-only (``contype=conaffinity=0``) and attached to the world or to the plant's own link bodies,
    so a rendered pose is exactly the recorded joint vector through the plant's kinematics. The staging is labelled
    in the frame footer ("geometry: planar2 v1 plant MJCF · render-native staging").

``auto`` = ``world`` if importable and the run's scenario is a World scenario, else ``planar2_v1`` when the run has 2 joints, else an error (no silent
fallback for a 7-DOF run).
"""
from __future__ import annotations

import math
import os
import tempfile
from dataclasses import dataclass, field

import mujoco
import numpy as np

PIVOT_Z = 1.30          # staging height of the planar2 pivot above the floor (visual placement only)
HARD_STOP_EXTRA = 0.45  # plant.py: the unprotected arm's mechanical stop sits this far beyond the software limit


class ModelSourceError(RuntimeError):
    pass


@dataclass
class RenderWorld:
    model: mujoco.MjModel
    data: dict[str, mujoco.MjData]
    source: str
    source_note: str
    joint_names: list[str]
    qadr: np.ndarray
    robot_geoms: set[int]
    joint_geoms: list[set[int]]
    mocap: dict[str, int] = field(default_factory=dict)
    cameras: list[str] = field(default_factory=list)
    q_min: list[float] | None = None
    q_max: list[float] | None = None

    def apply(self, twin: str, q, humans: dict | None = None) -> mujoco.MjData:
        d = self.data[twin]
        q = np.asarray(q, dtype=np.float64)
        if q.shape != (len(self.qadr),):
            raise ModelSourceError(f"sample has {q.shape} joints, model has {len(self.qadr)}")
        d.qpos[self.qadr] = q
        for name, pose in (humans or {}).items():
            k = self.mocap.get(name)
            if k is not None:
                d.mocap_pos[k] = pose[:3]
                d.mocap_quat[k] = pose[3:7]
        mujoco.mj_kinematics(self.model, d)
        mujoco.mj_camlight(self.model, d)
        return d


# ----------------------------------------------------------------------------- helpers
def _subtree_bodies(m: mujoco.MjModel, root: int) -> set[int]:
    out = {root}
    changed = True
    while changed:
        changed = False
        for b in range(m.nbody):
            if b not in out and m.body_parentid[b] in out:
                out.add(b)
                changed = True
    return out


def _finish(m: mujoco.MjModel, source: str, note: str, joint_names: list[str], q_min=None, q_max=None) -> RenderWorld:
    jids = []
    for nm in joint_names:
        j = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_JOINT, nm)
        if j < 0:
            raise ModelSourceError(f"joint {nm!r} not in model")
        jids.append(j)
    qadr = np.array([m.jnt_qposadr[j] for j in jids], dtype=np.int64)
    root = int(m.jnt_bodyid[jids[0]])
    robot_bodies = _subtree_bodies(m, root)
    robot_geoms = {g for g in range(m.ngeom) if m.geom_bodyid[g] in robot_bodies}
    joint_geoms = []
    for j in jids:
        b = int(m.jnt_bodyid[j])
        joint_geoms.append({g for g in range(m.ngeom) if m.geom_bodyid[g] == b})
    mocap = {}
    for b in range(m.nbody):
        if m.body_mocapid[b] >= 0:
            mocap[mujoco.mj_id2name(m, mujoco.mjtObj.mjOBJ_BODY, b)] = int(m.body_mocapid[b])
    cams = [mujoco.mj_id2name(m, mujoco.mjtObj.mjOBJ_CAMERA, c) for c in range(m.ncam)]
    data = {"P": mujoco.MjData(m), "U": mujoco.MjData(m)}
    for d in data.values():
        mujoco.mj_forward(m, d)
    return RenderWorld(model=m, data=data, source=source, source_note=note, joint_names=joint_names, qadr=qadr,
                       robot_geoms=robot_geoms, joint_geoms=joint_geoms, mocap=mocap, cameras=cams,
                       q_min=q_min, q_max=q_max)


# ----------------------------------------------------------------------------- world (contract §5.4)
def world_importable() -> bool:
    try:
        import world.scenarios.world  # noqa: F401
    except ImportError:
        return False
    return True


def _is_world_scenario(name: str) -> bool:
    try:
        from world.scenarios.world import SCENARIOS
    except ImportError:
        return False
    return name in SCENARIOS


def build_world(manifest: dict) -> RenderWorld:
    try:
        from world.scenarios.world import World, WorldConfig
    except ImportError as exc:
        raise ModelSourceError(f"world.scenarios not importable: {exc}") from exc
    rob = manifest.get("robot") or {}
    cfg = WorldConfig(robot=rob.get("name", "gen3"), scene=manifest.get("scene", "icu_bay"),
                      scenario=manifest.get("scenario", "bedside_efast"), seed=int(manifest.get("seed", 0)),
                      twins=True)
    w = World(cfg)
    m = getattr(w, "model", None) or getattr(w, "m", None)
    if not isinstance(m, mujoco.MjModel):
        raise ModelSourceError("World exposes no MjModel as .model (render-native request R2)")
    names = []
    for nm in rob.get("joint_names") or []:
        for cand in (nm, "r_" + nm):
            if mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_JOINT, cand) >= 0:
                names.append(cand)
                break
        else:
            raise ModelSourceError(f"manifest joint {nm!r} not found in World model")
    if not names:
        raise ModelSourceError("manifest.robot.joint_names missing")
    return _finish(m, "world", f"geometry: World({cfg.robot}, {cfg.scene}) as simulated", names,
                   rob.get("q_min"), rob.get("q_max"))


# ----------------------------------------------------------------------------- planar2 v1 staging
def _plant_xml() -> str:
    import plant  # host_sim/plant.py (v1, owned by scenarios; imported read-only)
    arm = plant.MuJoCoArm(hard_stops=False)
    fd, path = tempfile.mkstemp(suffix=".xml")
    os.close(fd)
    try:
        mujoco.mj_saveLastXML(path, arm.model)
        with open(path) as f:
            return f.read()
    finally:
        os.unlink(path)


def _hinge_dir(a: float) -> tuple[float, float]:
    """Direction (x, z) of a link at joint angle a about +y, measured from hanging down."""
    return -math.sin(a), -math.cos(a)


def build_planar2_v1() -> RenderWorld:
    import aegis_params as P
    spec = mujoco.MjSpec.from_string(_plant_xml())
    spec.modelname = "aegis_planar2_v1_render_staging"
    wb = spec.worldbody
    link1 = spec.body("link1")
    link2 = spec.body("link2")
    link1.pos = [0.0, 0.0, PIVOT_Z]

    def tex(name, **kw):
        t = spec.add_texture()
        t.name = name
        for k, v in kw.items():
            setattr(t, k, v)
        return t

    def mat(name, rgba, spec_=0.5, shin=0.5, refl=0.0, texture=None, texrepeat=None, emission=0.0):
        mt = spec.add_material()
        mt.name = name
        mt.rgba = rgba
        mt.specular = spec_
        mt.shininess = shin
        mt.reflectance = refl
        mt.emission = emission
        if texture:
            mt.textures[mujoco.mjtTextureRole.mjTEXROLE_RGB] = texture
        if texrepeat:
            mt.texrepeat = texrepeat
        return mt

    tex("rn_sky", type=mujoco.mjtTexture.mjTEXTURE_SKYBOX, builtin=mujoco.mjtBuiltin.mjBUILTIN_GRADIENT,
        rgb1=[0.16, 0.19, 0.24], rgb2=[0.01, 0.01, 0.02], width=512, height=3072)
    tex("rn_floor_tex", type=mujoco.mjtTexture.mjTEXTURE_2D, builtin=mujoco.mjtBuiltin.mjBUILTIN_CHECKER,
        rgb1=[0.20, 0.22, 0.25], rgb2=[0.15, 0.16, 0.19], width=512, height=512, mark=mujoco.mjtMark.mjMARK_EDGE,
        markrgb=[0.30, 0.33, 0.37])
    tex("rn_wall_tex", type=mujoco.mjtTexture.mjTEXTURE_2D, builtin=mujoco.mjtBuiltin.mjBUILTIN_GRADIENT,
        rgb1=[0.62, 0.62, 0.60], rgb2=[0.50, 0.51, 0.52], width=64, height=64)
    mat("rn_floor", [1, 1, 1, 1], 0.3, 0.6, 0.22, "rn_floor_tex", [6, 6])
    mat("rn_wall", [0.82, 0.84, 0.88, 1], 0.05, 0.1, 0.0, "rn_wall_tex", [4, 4])
    mat("rn_link", [0.86, 0.87, 0.90, 1], 0.9, 0.85, 0.05)
    mat("rn_joint", [0.12, 0.13, 0.15, 1], 0.6, 0.7, 0.0)
    mat("rn_frame", [0.30, 0.32, 0.36, 1], 0.7, 0.6, 0.02)
    mat("rn_accent", [0.08, 0.42, 0.66, 1], 0.6, 0.6, 0.0, emission=0.08)
    mat("rn_tool", [0.95, 0.95, 0.96, 1], 0.9, 0.9, 0.0)
    mat("rn_limit", [0.90, 0.20, 0.18, 0.35], 0.1, 0.1, 0.0, emission=0.4)
    mat("rn_stop", [0.75, 0.55, 0.08, 1], 0.4, 0.4, 0.0)

    def vgeom(body, **kw):
        g = body.add_geom()
        g.contype = 0
        g.conaffinity = 0
        g.mass = 0
        g.density = 0
        if "size" in kw:
            kw["size"] = list(kw["size"]) + [0.0] * (3 - len(kw["size"]))
        for k, v in kw.items():
            setattr(g, k, v)
        return g

    T = mujoco.mjtGeom
    # room
    vgeom(wb, name="rn_floor", type=T.mjGEOM_PLANE, size=[4, 4, 0.1], material="rn_floor")
    vgeom(wb, name="rn_wall_back", type=T.mjGEOM_BOX, size=[4, 0.02, 1.6], pos=[0, 1.4, 1.6], material="rn_wall")
    vgeom(wb, name="rn_wall_left", type=T.mjGEOM_BOX, size=[0.02, 2.0, 1.6], pos=[-3.0, -0.6, 1.6],
          material="rn_wall")
    vgeom(wb, name="rn_skirting", type=T.mjGEOM_BOX, size=[4, 0.03, 0.05], pos=[0, 1.37, 0.05], material="rn_frame")
    # gantry holding the pivot (behind the arm's swing plane, y > 0)
    for sx in (-1.0, 1.0):
        vgeom(wb, name=f"rn_post_{'l' if sx < 0 else 'r'}", type=T.mjGEOM_BOX, size=[0.04, 0.04, PIVOT_Z / 2 + 0.1],
              pos=[sx, 0.30, PIVOT_Z / 2 + 0.1], material="rn_frame")
        vgeom(wb, name=f"rn_foot_{'l' if sx < 0 else 'r'}", type=T.mjGEOM_BOX, size=[0.16, 0.22, 0.02],
              pos=[sx, 0.30, 0.02], material="rn_joint")
    vgeom(wb, name="rn_beam", type=T.mjGEOM_BOX, size=[1.04, 0.05, 0.05], pos=[0, 0.30, PIVOT_Z + 0.15],
          material="rn_frame")
    vgeom(wb, name="rn_arm_mount", type=T.mjGEOM_BOX, size=[0.07, 0.15, 0.10], pos=[0, 0.17, PIVOT_Z + 0.08],
          material="rn_frame")
    vgeom(wb, name="rn_pivot_housing", type=T.mjGEOM_CYLINDER, size=[0.075, 0.06], pos=[0, 0.07, PIVOT_Z],
          quat=[0.70710678, 0.70710678, 0, 0], material="rn_joint")
    vgeom(wb, name="rn_pivot_ring", type=T.mjGEOM_CYLINDER, size=[0.045, 0.004], pos=[0, -0.002, PIVOT_Z],
          quat=[0.70710678, 0.70710678, 0, 0], material="rn_accent")
    # joint-0 software limits (translucent wedges) and the unprotected arm's mechanical stops (blocks)
    for i, a in enumerate((P.Q_MIN[0], P.Q_MAX[0])):
        dx, dz = _hinge_dir(a)
        vgeom(wb, name=f"rn_lim0_{i}", type=T.mjGEOM_BOX, size=[0.20, 0.006, 0.010],
              pos=[dx * 0.30, -0.035, PIVOT_Z + dz * 0.30], quat=_quat_y(a + math.pi / 2), material="rn_limit")
        h = a + math.copysign(HARD_STOP_EXTRA, a)
        hx, hz = _hinge_dir(h + math.copysign(0.10, a))
        vgeom(wb, name=f"rn_stop0_{i}", type=T.mjGEOM_BOX, size=[0.03, 0.05, 0.05],
              pos=[hx * 0.20, 0.0, PIVOT_Z + hz * 0.20], quat=_quat_y(h), material="rn_stop")
    # link styling: the plant's own capsules get the link material; joint-1 housing and tool are added visuals
    for b in (link1, link2):
        for g in b.geoms:
            if g.type == T.mjGEOM_CAPSULE:
                g.material = "rn_link"
                g.rgba = [1, 1, 1, 1]
    vgeom(link1, name="rn_j1_housing", type=T.mjGEOM_CYLINDER, size=[0.055, 0.05], pos=[0, 0, -0.30],
          quat=[0.70710678, 0.70710678, 0, 0], material="rn_joint")
    vgeom(link1, name="rn_j1_ring", type=T.mjGEOM_CYLINDER, size=[0.032, 0.004], pos=[0, -0.052, -0.30],
          quat=[0.70710678, 0.70710678, 0, 0], material="rn_accent")
    for i, a in enumerate((P.Q_MIN[1], P.Q_MAX[1])):
        dx, dz = _hinge_dir(a)
        vgeom(link1, name=f"rn_lim1_{i}", type=T.mjGEOM_BOX, size=[0.12, 0.006, 0.010],
              pos=[dx * 0.18, -0.06, -0.30 + dz * 0.18], quat=_quat_y(a + math.pi / 2), material="rn_limit")
    vgeom(link2, name="rn_tool_flange", type=T.mjGEOM_CYLINDER, size=[0.040, 0.015], pos=[0, 0, -0.60],
          material="rn_joint")
    vgeom(link2, name="rn_tool", type=T.mjGEOM_CAPSULE, size=[0.022, 0.04], pos=[0, 0, -0.66], material="rn_tool")
    # lights (key with shadows, fill, rim) and cameras
    for name, pos, d, diff, shadow in (("rn_key", [-1.2, -2.0, 3.0], [0.4, 0.66, -0.66], 0.75, True),
                                       ("rn_fill", [2.2, -1.5, 2.2], [-0.7, 0.5, -0.5], 0.30, False),
                                       ("rn_rim", [0.5, 1.2, 2.8], [-0.1, -0.5, -0.85], 0.35, False)):
        lt = wb.add_light()
        lt.name = name
        lt.pos = pos
        lt.dir = d
        lt.diffuse = [diff, diff, diff * 1.02]
        lt.specular = [0.3, 0.3, 0.3]
        lt.castshadow = shadow
        lt.cutoff = 55
        lt.exponent = 4
    spec.visual.headlight.ambient = [0.18, 0.18, 0.20]
    spec.visual.headlight.diffuse = [0.25, 0.25, 0.25]
    spec.visual.headlight.specular = [0.05, 0.05, 0.05]
    for name, pos, look in (("cam_hero", [-1.15, -2.55, 1.95], [0.0, 0.0, 1.38]),
                            ("cam_side", [0.0, -3.4, 1.30], [0.0, 0.0, 1.25]),
                            ("cam_top", [0.0, -0.9, 3.6], [0.0, 0.0, 1.0]),
                            ("cam_wide", [-2.6, -3.6, 2.3], [0.0, 0.3, 0.8])):
        c = wb.add_camera()
        c.name = name
        c.pos = pos
        c.quat = _look_at(np.array(pos), np.array(look))
        c.fovy = 45.0
    m = spec.compile()
    # directional key light: the spot version showed shadow-map acne on the far wall (measured, 2026-12-15)
    m.light_type[mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_LIGHT, "rn_key")] = mujoco.mjtLightType.mjLIGHT_DIRECTIONAL
    jn = ["j0", "j1"]
    return _finish(m, "planar2_v1", "geometry: planar2 v1 plant MJCF · render-native staging", jn,
                   list(P.Q_MIN), list(P.Q_MAX))


def _quat_y(a: float) -> list[float]:
    return [math.cos(a / 2), 0.0, math.sin(a / 2), 0.0]


def _look_at(pos: np.ndarray, target: np.ndarray, up=np.array([0.0, 0.0, 1.0])) -> list[float]:
    """Quaternion of a MuJoCo camera at ``pos`` looking at ``target`` (camera looks along its -z, y up)."""
    fwd = target - pos
    fwd /= np.linalg.norm(fwd)
    z = -fwd
    x = np.cross(up, z)
    x /= np.linalg.norm(x)
    y = np.cross(z, x)
    mat = np.stack([x, y, z], axis=1).reshape(-1)
    q = np.zeros(4)
    mujoco.mju_mat2Quat(q, mat)
    return q.tolist()


def build(source: str, manifest: dict, n_joints: int) -> RenderWorld:
    if source == "auto":
        # Integrator (World merged): a run recorded on the v1 plant (capture_v1, scenario "v1_*") is rendered
        # through the v1 plant MJCF it was recorded on; only runs of a World scenario go through the World.
        if world_importable() and (manifest.get("robot") or {}).get("joint_names") \
                and _is_world_scenario(manifest.get("scenario", "bedside_efast")):
            source = "world"
        elif n_joints == 2:
            source = "planar2_v1"
        else:
            raise ModelSourceError(f"no model source for a {n_joints}-joint run: world.scenarios is not importable "
                                   "and planar2_v1 only fits 2 joints (no silent fallback)")
    if source == "world":
        return build_world(manifest)
    if source == "planar2_v1":
        if n_joints != 2:
            raise ModelSourceError(f"planar2_v1 staging has 2 joints, run has {n_joints}")
        return build_planar2_v1()
    raise ModelSourceError(f"unknown model source {source!r}")
