"""Measurement/preview testbed for the human stream.

# TEST DOUBLE (contract §10.3): the bed, cart and probe below are minimal stand-ins for the scene and
# robot streams' real models, used ONLY by the human stream's own tools and tests (never imported
# elsewhere). The Kinova Gen3 is the real, unmodified Menagerie model read from the local read-only clone
# (contract §2.1 / §10.3 "consumers read the Menagerie clone directly"), with its position servos removed
# and gravity compensation enabled so the arm can be posed by IK and pressed by a known force.
"""
from __future__ import annotations

import math
import os
from pathlib import Path

import mujoco
import numpy as np

from world.human import attach_humans

MENAGERIE = Path(os.environ.get("AEGIS_MENAGERIE", "/tmp/claude-1000/r3d/dl/mujoco_menagerie"))
GEN3_XML = MENAGERIE / "kinova_gen3" / "gen3.xml"
ROBOT_MOUNT_POS = (0.15, -0.66, 0.74)
ROBOT_MOUNT_QUAT = (0.70710678, 0.0, 0.0, 0.70710678)
PROBE_HALF = (0.0325, 0.011, 0.07)  # 0.065 x 0.022 x 0.14 box (contract §2.3), TEST DOUBLE
FOREARM_BODIES = ("r_forearm_link", "r_half_arm_2_link", "r_spherical_wrist_1_link")


def have_gen3() -> bool:
    return GEN3_XML.exists()


def build_testbed(with_robot: bool = True, cast=("patient", "nurse"), light: bool = True):
    s = mujoco.MjSpec()
    s.option.timestep = 0.001
    s.option.integrator = mujoco.mjtIntegrator.mjINT_IMPLICITFAST  # matches the Menagerie Gen3 model
    s.visual.global_.offwidth = 1920
    s.visual.global_.offheight = 1080
    s.visual.quality.shadowsize = 4096
    wb = s.worldbody
    if light:
        wb.add_light(name="tb_key", pos=[0.3, -0.5, 2.6], dir=[0, 0.2, -1], diffuse=[0.8, 0.8, 0.8],
                     castshadow=True)
        wb.add_light(name="tb_fill", pos=[-1.5, 1.5, 2.2], dir=[0.5, -0.5, -0.6], diffuse=[0.35, 0.35, 0.4],
                     castshadow=False)
    tex = s.add_texture(name="tb_floor_tex", type=mujoco.mjtTexture.mjTEXTURE_2D,
                        builtin=mujoco.mjtBuiltin.mjBUILTIN_CHECKER, rgb1=[0.55, 0.56, 0.58],
                        rgb2=[0.5, 0.51, 0.53], width=256, height=256)
    mat = s.add_material(name="tb_floor", reflectance=0.1)
    tx = list(mat.textures)
    tx[int(mujoco.mjtTextureRole.mjTEXROLE_RGB)] = "tb_floor_tex"
    mat.textures = tx
    mat.texrepeat = [8, 8]
    wb.add_geom(name="tb_floor", type=mujoco.mjtGeom.mjGEOM_PLANE, size=[3, 3, 0.1], material="tb_floor")
    # bed: mattress 2.05 x 0.92, top at z = 0.70, frame centre (0, 0); head end x = -1.02 (contract §1.2)
    wb.add_geom(name="tb_mattress", type=mujoco.mjtGeom.mjGEOM_BOX, size=[1.025, 0.46, 0.09],
                pos=[0.005, 0, 0.61], rgba=[0.82, 0.85, 0.88, 1])
    wb.add_geom(name="tb_bedframe", type=mujoco.mjtGeom.mjGEOM_BOX, size=[1.06, 0.48, 0.05],
                pos=[0.005, 0, 0.47], rgba=[0.45, 0.47, 0.5, 1])
    wb.add_geom(name="tb_pillow", type=mujoco.mjtGeom.mjGEOM_ELLIPSOID, size=[0.18, 0.30, 0.04],
                pos=[-0.80, 0, 0.71], rgba=[0.95, 0.95, 0.97, 1], contype=0, conaffinity=0)
    # cart (top at 0.74, footprint 0.55 x 0.45 at (0.15, -0.66))
    wb.add_geom(name="tb_cart", type=mujoco.mjtGeom.mjGEOM_BOX, size=[0.275, 0.225, 0.02],
                pos=[0.15, -0.66, 0.72], rgba=[0.3, 0.32, 0.36, 1])
    wb.add_geom(name="tb_cart_leg", type=mujoco.mjtGeom.mjGEOM_BOX, size=[0.05, 0.05, 0.35],
                pos=[0.15, -0.66, 0.35], rgba=[0.3, 0.32, 0.36, 1])
    wb.add_geom(name="tb_iv_pole", type=mujoco.mjtGeom.mjGEOM_CYLINDER, size=[0.015, 1.0],
                pos=[-0.70, 0.62, 1.0], rgba=[0.8, 0.8, 0.82, 1], contype=0, conaffinity=0)
    wb.add_geom(name="tb_iv_pump", type=mujoco.mjtGeom.mjGEOM_BOX, size=[0.08, 0.06, 0.10],
                pos=[-0.70, 0.62, 1.2], rgba=[0.9, 0.9, 0.85, 1], contype=0, conaffinity=0)
    site = wb.add_site(name="robot_mount", pos=list(ROBOT_MOUNT_POS), quat=list(ROBOT_MOUNT_QUAT))
    for name, pos, xy in (("cam_hero", [1.6, -1.9, 1.75], None), ("cam_top", [0.0, 0.0, 3.2], None)):
        pass
    wb.add_camera(name="tb_hero", pos=[1.55, -1.85, 1.65], xyaxes=[0.75, 0.66, 0, -0.27, 0.31, 0.91], fovy=50)
    wb.add_camera(name="tb_side", pos=[0.1, -2.6, 1.25], xyaxes=[1, 0, 0, 0, 0.25, 0.97], fovy=55)
    wb.add_camera(name="tb_top", pos=[0.0, -0.4, 3.0], xyaxes=[1, 0, 0, 0, 1, 0], fovy=60)
    wb.add_camera(name="tb_door", pos=[1.9, -2.1, 1.7], xyaxes=[0.6, 0.8, 0, -0.35, 0.26, 0.9], fovy=65)
    wb.add_camera(name="tb_head", pos=[-1.9, 0.0, 1.55], xyaxes=[0, -1, 0, 0.4, 0, 0.92], fovy=50)
    if with_robot:
        if not have_gen3():
            raise FileNotFoundError(f"Menagerie Gen3 not found at {GEN3_XML}")
        g = mujoco.MjSpec.from_file(str(GEN3_XML))
        for a in list(g.actuators):
            g.delete(a)
        for k in list(g.keys):
            g.delete(k)
        for b in g.bodies:
            if b.name != "world":
                b.gravcomp = 1.0
        for j in g.joints:
            j.damping = [2.0, 0.0, 0.0]
        brace = g.body("bracelet_link")
        ps = g.site("pinch_site")
        probe = brace.add_body(name="probe", pos=list(ps.pos), quat=list(ps.quat))
        probe.gravcomp = 1.0
        probe.add_geom(name="probe_body", type=mujoco.mjtGeom.mjGEOM_BOX, size=list(PROBE_HALF),
                       pos=[0, 0, PROBE_HALF[2]], mass=0.25, rgba=[0.25, 0.28, 0.32, 1], friction=[0.4, 0.005, 0.0001])
        probe.add_site(name="probe_tip", pos=[0, 0, 2 * PROBE_HALF[2]])
        s.attach(g, prefix="r_", site=site)
    attach_humans(s, cast=cast)
    m = s.compile()
    return s, m


def robot_qadr(m):
    return np.array([m.jnt_qposadr[mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_JOINT, f"r_joint_{i}")]
                     for i in range(1, 8)])


def robot_dofadr(m):
    return np.array([m.jnt_dofadr[mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_JOINT, f"r_joint_{i}")]
                     for i in range(1, 8)])


GEN3_HOME = np.array([0.0, 0.26179939, 3.14159265, -2.26892803, 0.0, 0.95993109, 1.57079633])


def ik_probe(m, d, pos_w, normal_w, axis_w=None, standoff=0.0, q0=None, iters=400, seed=0, rot_weight=0.5):
    """Damped-least-squares IK: probe tip at pos_w + standoff*normal, probe axis (+z) = -normal."""
    qa, da = robot_qadr(m), robot_dofadr(m)
    sid = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_SITE, "r_probe_tip")
    target = np.asarray(pos_w) + standoff * np.asarray(normal_w)
    zt = -np.asarray(normal_w) / np.linalg.norm(normal_w)
    rng = np.random.default_rng(seed)
    best = None
    jids = [mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_JOINT, f"r_joint_{i}") for i in range(1, 8)]
    lo = np.array([m.jnt_range[j][0] if m.jnt_limited[j] else -2 * math.pi for j in jids])
    hi = np.array([m.jnt_range[j][1] if m.jnt_limited[j] else 2 * math.pi for j in jids])
    for attempt in range(12):
        q = (GEN3_HOME.copy() if q0 is None else np.asarray(q0, float).copy()) if attempt == 0 else \
            GEN3_HOME + rng.normal(scale=0.8, size=7)
        for _ in range(iters):
            d.qpos[qa] = q
            mujoco.mj_kinematics(m, d)
            mujoco.mj_comPos(m, d)
            p = d.site_xpos[sid]
            Rz = d.site_xmat[sid].reshape(3, 3)[:, 2]
            e_p = target - p
            e_r = np.cross(Rz, zt)
            jp = np.zeros((3, m.nv))
            jr = np.zeros((3, m.nv))
            mujoco.mj_jacSite(m, d, jp, jr, sid)
            J = np.vstack([jp[:, da], jr[:, da]])
            e = np.r_[e_p, rot_weight * e_r]
            lam = 1e-2
            dq = J.T @ np.linalg.solve(J @ J.T + lam * np.eye(6), e)
            q = np.clip(q + np.clip(dq, -0.2, 0.2), lo, hi)
            if np.linalg.norm(e_p) < 1e-4 and np.linalg.norm(e_r) < 1e-3:
                break
        err = float(np.linalg.norm(e_p))
        if best is None or err < best[1]:
            best = (q.copy(), err)
        if err < 1e-3:
            break
    d.qpos[qa] = best[0]
    mujoco.mj_forward(m, d)
    return best[0], best[1]


def effective_mass_along(m, d, site_name: str, direction) -> float:
    """Operational-space inertia of the robot at a site along a world direction (kg)."""
    sid = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_SITE, site_name)
    jp = np.zeros((3, m.nv))
    mujoco.mj_jacSite(m, d, jp, None, sid)
    M = np.zeros((m.nv, m.nv))
    mujoco.mj_fullM(m, d, M)
    n = np.asarray(direction, float) / np.linalg.norm(direction)
    Jn = n @ jp
    return float(1.0 / (Jn @ np.linalg.solve(M, Jn)))
