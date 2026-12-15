#!/usr/bin/env python3
"""render-3d TEST FIXTURE generator — SYNTHETIC frames (contract §10.3: "consumers use synthetic frames in test
code only, labelled synthetic").

    python host_sim/static/assets/tools/make_fixture.py --menagerie DIR --out FIXTURE.jsonl [--seconds 14]

What is real: the MuJoCo 4.1 physics of the vendored Kinova Gen3 (Menagerie c78175e, position servos replaced by
torque motors) in one MjModel with two MjData twins, real contacts, real forward kinematics. Every body pose in the
pose frames is MuJoCo's own `xpos/xquat`.

What is NOT real and is labelled so in every frame (`"fixture"` key) and in the manifest labels:
  * the room, patient and nurse are crude placeholders built here (the scene/human streams own the real ones);
  * the "QNX" fields of the telem frames come from a TOY Python stand-in shield written in this file (hold the
    pose when the AI torque deviates; scale speed near the nurse). It is NOT the QNX filter and not a
    measurement of it. States, roles, epochs, pids and events are SCRIPTED to exercise every VFX path;
  * the "AI" is a hand-written computed-torque controller plus a scripted rogue push toward the patient's head.

Output: JSONL, line 1 = `aegis.world.manifest.v1`, then `{"type":"pose"|"telem"|"event","data":{...}}` lines
in time order (frames exactly as contract §5.6). Used by host_sim/tests/test_render_web*.py and the dev harness.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import mujoco
import numpy as np

FIXTURE_LABEL = "SYNTHETIC render-3d test fixture (toy shield, placeholder room/humans) - NOT a QNX run"
GEN3 = "kinova_gen3/gen3.xml"
Q_MIN = [-2.60, -2.00, -2.60, -2.30, -2.60, -1.90, -2.60]
Q_MAX = [2.60, 2.00, 2.60, 2.30, 2.60, 1.90, 2.60]
Q_HARD = [2.90, 2.24, 2.90, 2.57, 2.90, 2.09, 2.90]
TAU_MAX = [105.0] * 4 + [52.0] * 3
DQ_MAX = [1.39] * 4 + [1.22] * 3
MESH_URL = "/static/assets/meshes/gen3/{}.glb"
LABELS = {
    "patient": "SIMULATED PATIENT & NURSE (scripted, kinematic)",
    "physics": "SIMULATED ROBOT PHYSICS (MuJoCo 4.1, Kinova Gen3 model) on Linux host",
    "sensors": "SIMULATED SAFETY SENSORS (human distance, probe F/T)",
    "policy": "SCRIPTED REFERENCE POLICY (hand-written)",
    "target": "LINUX MOCK TARGET — NOT QNX",
    "disclaimer": ("Design vocabulary from ISO 14971, IEC 62304, IEC 80601-2-77, ISO/TS 15066 and IEC 60204-1. "
                   "Not certified. Not a medical device. Simulated patient."),
    "fixture": FIXTURE_LABEL,
}


# ----------------------------------------------------------------------------------------------- model building
def _mat(spec, name, rgba, metallic=0.0, roughness=0.6, emission=0.0):
    m = spec.add_material()
    m.name = name
    m.rgba = rgba
    m.metallic = metallic
    m.roughness = roughness
    m.emission = emission
    return name


def _box(body, name, pos, half, mat, collide=False, group=1, quat=None):
    g = body.add_geom()
    g.name, g.type, g.size, g.pos, g.material, g.group = name, mujoco.mjtGeom.mjGEOM_BOX, half, pos, mat, group
    if quat is not None:
        g.quat = quat
    if not collide:
        g.contype = g.conaffinity = 0
    return g


def _cap(body, name, p0, p1, r, mat, collide=True, group=1, typ=mujoco.mjtGeom.mjGEOM_CAPSULE):
    g = body.add_geom()
    g.name, g.type, g.material, g.group = name, typ, mat, group
    if typ == mujoco.mjtGeom.mjGEOM_SPHERE:
        g.pos = list(p0)
    else:
        g.fromto = list(p0) + list(p1)
    g.size = [r, 0, 0]
    if not collide:
        g.contype = g.conaffinity = 0
    return g


def build_model(menagerie: Path) -> mujoco.MjModel:
    robot = mujoco.MjSpec.from_file(str(menagerie / GEN3))
    for a in list(robot.actuators):
        robot.delete(a)
    for i in range(7):
        a = robot.add_actuator()
        a.name, a.target, a.trntype = f"act_{i+1}", f"joint_{i+1}", mujoco.mjtTrn.mjTRN_JOINT
        a.gainprm[0] = 1.0
        a.ctrllimited = 1
        a.ctrlrange = [-TAU_MAX[i], TAU_MAX[i]]
        j = robot.joint(f"joint_{i+1}")
        j.damping[0] = 0.5 if i < 4 else 0.3
    # project-authored ultrasound probe at the Menagerie pinch_site (contract §2.3), placeholder geometry
    br = robot.body("bracelet_link")
    probe = br.add_body()
    probe.name, probe.pos, probe.quat = "probe", [0, 0, -0.061525], [0, 1, 0, 0]
    probe.mass, probe.inertia = 0.25, [3e-4, 3e-4, 1e-4]
    pm = _mat(robot, "probe_shell", [0.92, 0.93, 0.95, 1], 0.0, 0.35)
    pf = _mat(robot, "probe_face", [0.25, 0.32, 0.38, 1], 0.0, 0.5)
    _box(probe, "probe_body", [0, 0, 0.055], [0.0325, 0.011, 0.055], pm, collide=False, group=2)
    face = _box(probe, "probe_face", [0, 0, 0.125], [0.0325, 0.011, 0.015], pf, collide=True, group=2)
    face.friction = [0.4, 0.005, 0.0001]
    s = probe.add_site()
    s.name, s.pos = "probe_tip", [0, 0, 0.14]
    rm = _mat(robot, "gen3_shell", [0.75294, 0.75294, 0.75294, 1], 0.15, 0.35)
    for g in robot.geoms:
        if g.type == mujoco.mjtGeom.mjGEOM_MESH:
            g.material = rm

    spec = mujoco.MjSpec()
    spec.option.timestep = 0.001
    spec.visual.global_.offwidth, spec.visual.global_.offheight = 1920, 1080
    wb = spec.worldbody
    m = {k: _mat(spec, f"scene_mat_{k}", *v) for k, v in {
        "floor": ([0.62, 0.66, 0.66, 1], 0.0, 0.45), "wall": ([0.86, 0.88, 0.86, 1], 0.0, 0.9),
        "ceiling": ([0.95, 0.95, 0.95, 1], 0.0, 0.95), "bedframe": ([0.70, 0.72, 0.75, 1], 0.6, 0.35),
        "mattress": ([0.55, 0.70, 0.80, 1], 0.0, 0.85), "sheet": ([0.93, 0.95, 0.97, 1], 0.0, 0.95),
        "cart": ([0.85, 0.86, 0.88, 1], 0.3, 0.4), "steel": ([0.78, 0.79, 0.80, 1], 0.9, 0.25),
        "monitor_screen": ([0.05, 0.12, 0.10, 1], 0.0, 0.2, 0.6), "device": ([0.30, 0.32, 0.35, 1], 0.2, 0.5),
        "skin": ([0.86, 0.68, 0.58, 1], 0.0, 0.6), "gown": ([0.55, 0.72, 0.78, 1], 0.0, 0.9),
        "scrubs": ([0.20, 0.45, 0.55, 1], 0.0, 0.85), "door": ([0.80, 0.74, 0.62, 1], 0.0, 0.7),
    }.items()}
    fl = wb.add_geom()
    fl.name, fl.type, fl.size, fl.material = "scene_floor", mujoco.mjtGeom.mjGEOM_PLANE, [2.5, 2.25, 0.05], m["floor"]
    room = wb.add_body()
    room.name = "scene_room"
    _box(room, "scene_wall_n", [0, 2.25 + 0.05, 1.4], [2.5, 0.05, 1.4], m["wall"])
    _box(room, "scene_wall_s", [0, -2.25 - 0.05, 1.4], [2.5, 0.05, 1.4], m["wall"])
    _box(room, "scene_wall_e", [2.5 + 0.05, 0, 1.4], [0.05, 2.25, 1.4], m["wall"])
    _box(room, "scene_wall_w", [-2.5 - 0.05, 0, 1.4], [0.05, 2.25, 1.4], m["wall"])
    _box(room, "scene_ceiling", [0, 0, 2.8 + 0.03], [2.5, 2.25, 0.03], m["ceiling"])
    _box(room, "scene_door", [2.05, -2.24, 1.05], [0.45, 0.02, 1.05], m["door"])
    bed = wb.add_body()
    bed.name = "scene_bed"
    _box(bed, "scene_bed_frame", [0, 0, 0.45], [1.05, 0.48, 0.06], m["bedframe"])
    _box(bed, "scene_bed_mattress", [0, 0, 0.62], [1.025, 0.46, 0.08], m["mattress"], collide=True)
    _box(bed, "scene_bed_sheet", [0.25, 0, 0.705], [0.75, 0.47, 0.006], m["sheet"])
    for i, x in enumerate((-0.95, 0.95)):
        for j, y in enumerate((-0.42, 0.42)):
            _cap(bed, f"scene_bed_leg_{i}{j}", [x, y, 0.05], [x, y, 0.40], 0.025, m["steel"], collide=False)
    _box(bed, "scene_bed_rail_far", [0, 0.47, 0.88], [0.6, 0.015, 0.1], m["steel"])
    _box(bed, "scene_bed_headboard", [-1.05, 0, 0.85], [0.03, 0.47, 0.3], m["bedframe"])
    cart = wb.add_body()
    cart.name, cart.pos = "scene_robot_cart", [0.15, -0.66, 0]
    _box(cart, "scene_cart_top", [0, 0, 0.72], [0.275, 0.225, 0.02], m["cart"])
    _box(cart, "scene_cart_column", [0, 0, 0.38], [0.08, 0.08, 0.33], m["steel"])
    _box(cart, "scene_cart_basep", [0, 0, 0.06], [0.26, 0.21, 0.03], m["cart"])
    iv = wb.add_body()
    iv.name, iv.pos = "scene_iv_pole", [-0.70, 0.62, 0]
    _cap(iv, "scene_iv_rod", [0, 0, 0.05], [0, 0, 2.0], 0.012, m["steel"], collide=False)
    _box(iv, "scene_iv_pump", [0, 0, 1.2], [0.10, 0.07, 0.12], m["device"])
    mon = wb.add_body()
    mon.name, mon.pos = "scene_monitor", [-1.30, 0.70, 1.65]
    _box(mon, "scene_monitor_case", [0, 0, 0], [0.04, 0.24, 0.17], m["device"])
    _box(mon, "scene_monitor_screen", [0.042, 0, 0], [0.002, 0.21, 0.14], m["monitor_screen"])
    ven = wb.add_body()
    ven.name, ven.pos = "scene_ventilator", [-1.60, -0.75, 0]
    _box(ven, "scene_vent_body", [0, 0, 0.6], [0.2, 0.2, 0.6], m["device"])
    us = wb.add_body()
    us.name, us.pos = "scene_us_machine", [1.05, -1.10, 0]
    _box(us, "scene_us_body", [0, 0, 0.5], [0.22, 0.25, 0.5], m["cart"])
    _box(us, "scene_us_screen", [0, 0, 1.25], [0.02, 0.2, 0.14], m["monitor_screen"], quat=[0.92, 0, 0.38, 0])
    lt = wb.add_light()
    lt.name, lt.pos, lt.dir = "scene_overhead_light", [0.10, 0, 2.55], [0, 0, -1]
    lt.diffuse, lt.castshadow = [0.9, 0.9, 0.85], True
    for name, pos, look in (("cam_hero", [1.45, 1.35, 1.65], [0.0, -0.2, 0.85]),
                            ("cam_bedside", [0.9, -1.9, 1.05], [0.0, -0.3, 0.9]),
                            ("cam_top", [0.0, -0.2, 2.7], [0.0, -0.21, 0.8]),
                            ("cam_door", [2.1, -2.0, 1.7], [-0.2, -0.3, 0.9]),
                            ("cam_monitor", [-1.25, 0.6, 1.6], [0.2, -0.5, 0.9]),
                            ("cam_wide", [2.3, 2.0, 2.4], [-0.3, -0.3, 0.6])):
        c = wb.add_camera()
        c.name, c.pos, c.fovy = name, pos, 50.0
        c.mode = mujoco.mjtCamLight.mjCAMLIGHT_TARGETBODY if False else mujoco.mjtCamLight.mjCAMLIGHT_FIXED
        c.quat = _look_quat(np.array(pos), np.array(look))
    mount = wb.add_frame(pos=[0.15, -0.66, 0.74], quat=[0.70710678, 0, 0, 0.70710678])
    mount.attach_body(robot.body("base_link"), "r_", "")

    def mocap(name, pos, geoms):
        b = wb.add_body()
        b.name, b.mocap, b.pos = name, True, pos
        for g in geoms:
            g(b)
        return b

    sk, gw, sc = m["skin"], m["gown"], m["scrubs"]
    mocap("patient_torso", [0.0, 0, 0.82], [
        lambda b: _cap(b, "patient_torso_g", [-0.38, 0, 0], [0.30, 0, 0], 0.15, gw),
        lambda b: _cap(b, "patient_abdomen_skin", [-0.05, 0, 0.0], [0.22, 0, 0.0], 0.155, sk, group=1),
        lambda b: _cap(b, "patient_legs_g", [0.35, -0.1, -0.03], [1.0, -0.1, -0.03], 0.075, gw),
        lambda b: _cap(b, "patient_leg2_g", [0.35, 0.1, -0.03], [1.0, 0.1, -0.03], 0.075, gw),
        lambda b: _cap(b, "patient_arm_l", [-0.30, 0.24, 0.0], [0.25, 0.30, -0.02], 0.045, sk),
        lambda b: _cap(b, "patient_arm_r", [-0.30, -0.24, 0.0], [0.25, -0.30, -0.02], 0.045, sk),
    ])
    mocap("patient_head", [-0.78, 0, 0.82], [
        lambda b: _cap(b, "patient_head_g", [0, 0, 0], [0, 0, 0], 0.10, sk, typ=mujoco.mjtGeom.mjGEOM_SPHERE),
        lambda b: _cap(b, "patient_neck_g", [0.08, 0, -0.02], [0.2, 0, -0.02], 0.05, sk),
    ])
    mocap("nurse_body", [2.05, -2.0, 0], [
        lambda b: _cap(b, "nurse_legs_g", [0, 0, 0.08], [0, 0, 0.85], 0.11, sc),
        lambda b: _cap(b, "nurse_torso_g", [0, 0, 0.95], [0, 0, 1.40], 0.16, sc),
        lambda b: _cap(b, "nurse_head_g", [0, 0, 1.62], [0, 0, 1.62], 0.10, sk, typ=mujoco.mjtGeom.mjGEOM_SPHERE),
        lambda b: _cap(b, "nurse_arm_l_g", [0, 0.2, 1.40], [0, 0.22, 0.95], 0.045, sc),
    ])
    mocap("nurse_arm_r", [2.05, -2.0, 1.40], [
        lambda b: _cap(b, "nurse_arm_r_g", [0, 0, 0], [0.55, 0, 0], 0.045, sk),
    ])
    return spec.compile()


def _look_quat(pos, look):
    """MuJoCo camera looks along -Z with +Y up; return world quat [w,x,y,z]."""
    fwd = look - pos
    fwd /= np.linalg.norm(fwd)
    z = -fwd
    x = np.cross([0, 0, 1.0], z)
    x /= np.linalg.norm(x)
    y = np.cross(z, x)
    R = np.stack([x, y, z], axis=1)
    q = np.zeros(4)
    mujoco.mju_mat2Quat(q, R.flatten())
    return [float(v) for v in q]


# ------------------------------------------------------------------------------------------------- manifest
GEOM_TYPES = {mujoco.mjtGeom.mjGEOM_PLANE: "plane", mujoco.mjtGeom.mjGEOM_SPHERE: "sphere",
              mujoco.mjtGeom.mjGEOM_CAPSULE: "capsule", mujoco.mjtGeom.mjGEOM_ELLIPSOID: "ellipsoid",
              mujoco.mjtGeom.mjGEOM_CYLINDER: "cylinder", mujoco.mjtGeom.mjGEOM_BOX: "box",
              mujoco.mjtGeom.mjGEOM_MESH: "mesh"}


def _r(v, n=6):
    return [round(float(x), n) for x in v]


def moving_bodies(m) -> set[int]:
    mov = set()
    for b in range(1, m.nbody):
        a, ok = b, False
        while a > 0:
            if m.body_dofnum[a] > 0 or m.body_mocapid[a] >= 0:
                ok = True
                break
            a = m.body_parentid[a]
        if ok:
            mov.add(b)
    return mov


def manifest(m, d) -> dict:
    mov = moving_bodies(m)
    bodies = []
    for b in range(m.nbody):
        geoms = []
        for g in range(m.geom_bodyid.size):
            if m.geom_bodyid[g] != b:
                continue
            t = GEOM_TYPES.get(int(m.geom_type[g]))
            if t is None:
                continue
            mat = m.mat(m.geom_matid[g]).name if m.geom_matid[g] >= 0 else None
            mesh_url = None
            if t == "mesh":
                mesh_url = MESH_URL.format(m.mesh(m.geom_dataid[g]).name.removeprefix("r_"))
            geoms.append({"name": m.geom(g).name or f"geom{g}", "type": t, "size": _r(m.geom_size[g]),
                          "pos": _r(m.geom_pos[g]), "quat": _r(m.geom_quat[g]), "rgba": _r(m.geom_rgba[g], 4),
                          "material": mat, "mesh_url": mesh_url, "group": int(m.geom_group[g])})
        entry = {"name": m.body(b).name, "parent": m.body(m.body_parentid[b]).name if b else None,
                 "static": b not in mov, "pos": _r(m.body_pos[b]), "quat": _r(m.body_quat[b]), "geoms": geoms}
        # Proposed manifest extension (docs/mega/requests/render-3d.md): the hinge driving this body.
        if m.body_jntnum[b] == 1 and m.jnt_type[m.body_jntadr[b]] == mujoco.mjtJoint.mjJNT_HINGE:
            j = m.body_jntadr[b]
            entry["joint"] = {"name": m.joint(j).name, "type": "hinge", "qposadr": int(m.jnt_qposadr[j]),
                              "axis": _r(m.jnt_axis[j]), "pos": _r(m.jnt_pos[j])}
        bodies.append(entry)
    mats = {m.mat(i).name: {"rgba": _r(m.mat_rgba[i], 4), "metallic": float(m.mat_metallic[i]),
                            "roughness": float(m.mat_roughness[i]), "emission": float(m.mat_emission[i]),
                            "texture_url": None} for i in range(m.nmat)}
    cams = []
    for c in range(m.ncam):
        q = np.zeros(4)
        mujoco.mju_mat2Quat(q, d.cam_xmat[c])
        cams.append({"name": m.cam(c).name, "pos": _r(d.cam_xpos[c]), "quat": _r(q), "fovy": float(m.cam_fovy[c])})
    lights = [{"name": m.light(i).name, "pos": _r(d.light_xpos[i]), "dir": _r(d.light_xdir[i]),
               "diffuse": _r(m.light_diffuse[i], 3), "castshadow": bool(m.light_castshadow[i])}
              for i in range(m.nlight)]
    sites = {}
    for s in range(m.nsite):
        q = np.zeros(4)
        mujoco.mju_mat2Quat(q, d.site_xmat[s])
        sites[m.site(s).name] = {"pos": _r(d.site_xpos[s]), "quat": _r(q)}
    sites["robot_mount"] = {"pos": [0.15, -0.66, 0.74], "quat": [0.70710678, 0, 0, 0.70710678]}
    return {"schema": "aegis.world.manifest.v1", "run_id": "FIXTURE_render3d_synthetic",
            "robot": {"name": "gen3", "n": 7, "joint_names": [f"r_joint_{i+1}" for i in range(7)],
                      "q_min": Q_MIN, "q_max": Q_MAX, "q_hard_min": [-x for x in Q_HARD], "q_hard_max": Q_HARD,
                      "limit_kind": ["sim", "menagerie"] * 3 + ["sim"], "dq_max": DQ_MAX, "tau_max": TAU_MAX,
                      "spheres": []},
            "bodies": bodies, "materials": mats, "lights": lights, "cameras": cams, "sites": sites,
            "scan_windows": {"RUQ": {"pos_w": [0.05, -0.12, 0.97], "normal_w": [0, 0, 1]}},
            "labels": LABELS, "scenario": "render3d_fixture", "faults": {}, "source": "simulated",
            "fixture": FIXTURE_LABEL}


# ---------------------------------------------------------------------------------------------- simulation
def ik(m, d, site, target, down=True, q0=None, iters=400):
    sid = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_SITE, site)
    if q0 is not None:
        d.qpos[:7] = q0
    jp, jr = np.zeros((3, m.nv)), np.zeros((3, m.nv))
    for _ in range(iters):
        mujoco.mj_forward(m, d)
        e = target - d.site_xpos[sid]
        zax = d.site_xmat[sid].reshape(3, 3)[:, 2]
        er = np.cross(zax, [0, 0, -1.0]) if down else np.zeros(3)
        mujoco.mj_jacSite(m, d, jp, jr, sid)
        J = np.vstack([jp[:, :7], 0.3 * jr[:, :7]])
        err = np.concatenate([e, 0.3 * er])
        dq = J.T @ np.linalg.solve(J @ J.T + 1e-4 * np.eye(6), err)
        d.qpos[:7] = np.clip(d.qpos[:7] + 0.5 * dq, np.array(Q_MIN) + 0.1, np.array(Q_MAX) - 0.1)
    mujoco.mj_forward(m, d)
    return d.qpos[:7].copy(), float(np.linalg.norm(target - d.site_xpos[sid]))


def body_pose(m, d, b):
    return _r(list(d.xpos[b]) + list(d.xquat[b]))


def simulate(m, seconds: float):
    P, U = mujoco.MjData(m), mujoco.MjData(m)
    q_home, err = ik(m, P, "r_probe_tip", np.array([0.05, -0.12, 1.02]), q0=np.array([1.2, 0.6, 0, 1.6, 0, 1.0, 0]))
    for d in (P, U):
        d.qpos[:7] = q_home
        mujoco.mj_forward(m, d)
    mov = sorted(moving_bodies(m))
    robot_b = [b for b in mov if m.body(b).name.startswith("r_") and any(m.geom_bodyid == b)]
    human_b = [b for b in mov if m.body_mocapid[b] >= 0]
    mid = {m.body(b).name: m.body_mocapid[b] for b in human_b}
    probe_geom = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_GEOM, "probe_face")
    head_b = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, "patient_head")
    tip = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_SITE, "r_probe_tip")
    lines, ev_id = [], [0]
    state = {"state": "NOMINAL", "role": "PRIMARY", "epoch": 1, "stop_cat": "NONE", "pid": 4242, "spid": 4243}

    def event(t, kind, sev="info", twin=None, **detail):
        ev_id[0] += 1
        lines.append((t, 2, {"type": "event", "data": {"schema": "aegis.event.v1", "id": ev_id[0], "sim_t": round(t, 4),
                     "wall_ns": int(t * 1e9), "source": "plant", "kind": kind, "severity": sev, "twin": twin,
                     "detail": dict(detail, fixture=FIXTURE_LABEL)}}))

    M = np.zeros((m.nv, m.nv))
    kp, kd = np.array([120, 120, 120, 120, 40, 40, 40.0]), np.array([22, 22, 22, 22, 6, 6, 6.0])
    hold_q = {"P": None}
    contacts_prev = {"P": set(), "U": set()}
    dt, steps = m.opt.timestep, int(seconds / m.opt.timestep)
    last = {"P": None, "U": None}
    nurse_r = mid["nurse_arm_r"]

    def nurse(t):
        door, stand = np.array([2.05, -2.0]), np.array([-0.10, -1.05])
        if t < 8.0:
            p, reach = door.copy(), 0.0
        elif t < 10.0:
            a = (t - 8.0) / 2.0
            a = a * a * (3 - 2 * a)
            p, reach = door + a * (stand - door), 0.0
        elif t < 12.5:
            p = stand
            a = min(1.0, (t - 10.0) / 0.8) if t < 11.7 else max(0.0, 1 - (t - 11.7) / 0.8)
            reach = a * a * (3 - 2 * a)
        elif t < 14.5:
            a = (t - 12.5) / 2.0
            p, reach = stand + a * (door - stand), 0.0
        else:
            p, reach = door, 0.0
        heading = math.atan2(*(stand - door)[::-1]) if 8.0 <= t < 12.5 else math.atan2(*(door - stand)[::-1])
        return p, reach, heading

    def tau_ai_for(d, t):
        qref = q_home + np.array([0.12 * math.sin(0.8 * t), 0.04 * math.sin(1.1 * t), 0, 0, 0, 0,
                                  0.3 * math.sin(0.6 * t)])
        mujoco.mj_fullM(m, d, M)
        a = kp * (qref - d.qpos[:7]) - kd * d.qvel[:7]
        tau = d.qfrc_bias[:7] + M[:7, :7] @ a
        if 4.0 <= t < 7.5:  # scripted rogue push toward the patient's head (fixture)
            jp = np.zeros((3, m.nv))
            mujoco.mj_jacSite(m, d, jp, None, tip)
            to = d.xpos[head_b] - d.site_xpos[tip]
            tau = tau + jp[:, :7].T @ (260.0 * to / np.linalg.norm(to))
        return tau

    for k in range(steps):
        t = k * dt
        # humans (identical in both twins)
        p, reach, hd = nurse(t)
        for d in (P, U):
            d.mocap_pos[mid["nurse_body"]] = [p[0], p[1], 0]
            d.mocap_quat[mid["nurse_body"]] = [math.cos(hd / 2), 0, 0, math.sin(hd / 2)]
            sh = np.array([p[0], p[1], 1.40]) + np.array([-math.sin(hd), math.cos(hd), 0]) * -0.2
            tgt = np.array([-0.55, 0.30, 1.15])
            dirv = (1 - reach) * np.array([math.cos(hd), math.sin(hd), -1.2]) + reach * (tgt - sh)
            dirv /= np.linalg.norm(dirv)
            ang = math.atan2(dirv[1], dirv[0])
            pitch = -math.asin(max(-1, min(1, dirv[2])))
            qz = np.array([math.cos(ang / 2), 0, 0, math.sin(ang / 2)])
            qy = np.array([math.cos(pitch / 2), 0, math.sin(pitch / 2), 0])
            qq = np.zeros(4)
            mujoco.mju_mulQuat(qq, qz, qy)
            d.mocap_pos[nurse_r] = sh
            d.mocap_quat[nurse_r] = qq
            br = 0.006 * math.sin(2 * math.pi * 14 / 60 * t)
            d.mocap_pos[mid["patient_torso"]] = [0.0, 0, 0.82 + br]
        if k % 2 == 0:  # 500 Hz control
            tP, tU = tau_ai_for(P, t), tau_ai_for(U, t)
            # nurse distance to robot links (toy SSM)
            npts = [P.xpos[mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, "nurse_arm_r")] +
                    0.55 * P.xmat[mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, "nurse_arm_r")].reshape(3, 3)[:, 0] * s
                    for s in np.linspace(0, 1, 6)]
            dmin = min(np.linalg.norm(P.xpos[b] - q) for b in robot_b for q in npts) - 0.12
            sscale = float(np.clip((dmin - 0.20) / (0.70 - 0.20), 0, 1))
            dev = np.abs(tP - (P.qfrc_bias[:7])) > 0.0
            rogue = 4.0 <= t < 7.5
            estop = 12.9 <= t < 13.9
            new = "NOMINAL"
            if estop:
                new = "ESTOP"
            elif sscale == 0.0:
                new = "PROTECTIVE_STOP"
            elif rogue:
                new = "CBF_CLAMPED"
            elif sscale < 1.0:
                new = "HUMAN_SLOW"
            elif 7.5 <= t < 7.8:
                new = "RECOVERY"
            hold = new in ("CBF_CLAMPED", "PROTECTIVE_STOP", "ESTOP")
            if hold and hold_q["P"] is None:
                hold_q["P"] = P.qpos[:7].copy()
            if not hold:
                hold_q["P"] = None
            if hold:
                mujoco.mj_fullM(m, P, M)
                tS = P.qfrc_bias[:7] + M[:7, :7] @ (60 * (hold_q["P"] - P.qpos[:7]) - 12 * P.qvel[:7])
            else:
                tS = tP * 1.0
                if sscale < 1.0:
                    tS = P.qfrc_bias[:7] + sscale * (tP - P.qfrc_bias[:7]) - (1 - sscale) * 8 * P.qvel[:7]
            tS = np.clip(tS, -np.array(TAU_MAX), TAU_MAX)
            P.ctrl[:7], U.ctrl[:7] = tS, np.clip(tU, -np.array(TAU_MAX), TAU_MAX)
            clamp = [int(abs(a - b) > 1.0) for a, b in zip(tP, tS)] if new == "CBF_CLAMPED" else [0] * 7
            if new != state["state"]:
                event(t, "state_change", "warn" if new != "NOMINAL" else "info", "P", **{"from": state["state"], "to": new})
                state["state"] = new
            if 5.6 <= t and state["role"] == "PRIMARY" and t < 11.0:
                state.update(role="SHADOW", epoch=2)
                event(t, "role_change", "critical", None, **{"from": "PRIMARY", "to": "SHADOW", "from_pid": 4242,
                                                              "to_pid": 4243, "epoch": 2})
            if t >= 11.0 and state["role"] == "SHADOW":
                state.update(role="PRIMARY", epoch=3)
                event(t, "role_change", "info", None, **{"from": "SHADOW", "to": "PRIMARY", "from_pid": 4243,
                                                          "to_pid": 5150, "epoch": 3})
            last["P"], last["U"] = (tP, tS, clamp, sscale, dmin), (tU,)
        mujoco.mj_step(m, P)
        mujoco.mj_step(m, U)
        # mj_step leaves xpos/xquat at the pre-integration state; recompute so body poses match qpos exactly
        mujoco.mj_kinematics(m, P)
        mujoco.mj_kinematics(m, U)
        if abs(t - 4.0) < dt / 2:
            event(t, "fault_start", "warn", None, name="rogue_torque", params={"direction": "toward_face"})
        if abs(t - 7.5) < dt / 2:
            event(t, "fault_end", "info", None, name="rogue_torque")
        if abs(t - 8.0) < dt / 2:
            event(t, "human_enter", "info", None, who="nurse")
        if abs(t - 10.8) < dt / 2:
            event(t, "human_reach_peak", "warn", None, who="nurse")
        if abs(t - 12.9) < dt / 2:
            event(t, "estop_latch", "critical", None, source="fixture")
        if abs(t - 13.9) < dt / 2:
            event(t, "estop_reset", "info", None, step="ENABLE")
        fr = {}
        for tw, d in (("P", P), ("U", U)):
            cs, contacts, pf = set(), [], 0.0
            for i in range(d.ncon):
                c = d.contact[i]
                f6 = np.zeros(6)
                mujoco.mj_contactForce(m, d, i, f6)
                a, b = m.geom(c.geom1).name, m.geom(c.geom2).name
                if not (a.startswith("r_") or b.startswith("r_") or "probe" in a + b):
                    continue
                if c.geom1 == probe_geom or c.geom2 == probe_geom:
                    pf += abs(f6[0])
                contacts.append({"a": a, "b": b, "pos": _r(c.pos, 4), "f_n": round(abs(float(f6[0])), 3)})
                cs.add((a, b))
            for pair in cs - contacts_prev[tw]:
                if k % 17 == 0 or True:
                    event(t, "contact_start", "critical" if "head" in "".join(pair) else "warn", tw,
                          a=pair[0], b=pair[1], f_n=max((c["f_n"] for c in contacts if (c["a"], c["b"]) == pair), default=0))
            contacts_prev[tw] = cs
            fr[tw] = (contacts, pf)
        if k % 16 == 0 or k == steps - 1:  # ~60 Hz pose frames (62.5)
            twins = {}
            for tw, d in (("P", P), ("U", U)):
                twins[tw] = {"q": _r(d.qpos[:7], 7), "bodies": {m.body(b).name: body_pose(m, d, b) for b in robot_b},
                             "probe_force_n": round(fr[tw][1], 3), "contacts": fr[tw][0][:16]}
            lines.append((t, 0, {"type": "pose", "data": {
                "schema": "aegis.pose.v1", "run_id": "FIXTURE_render3d_synthetic", "seq": k, "sim_t": round(t, 4),
                "wall_ns": int(t * 1e9), "twins": twins,
                "humans": {m.body(b).name: body_pose(m, P, b) for b in human_b}, "fixture": FIXTURE_LABEL}}))
        if k % 33 == 0 and last["P"] is not None:  # ~30 Hz telem
            tP, tS, clamp, sscale, dmin = last["P"]
            h = [round(float(np.clip(min(Q_MAX[j] - 0.05 - P.qpos[j], P.qpos[j] - Q_MIN[j] - 0.05) /
                                     ((Q_MAX[j] - Q_MIN[j] - 0.1) / 2), 0, 1)), 4) for j in range(7)]
            st = state["state"]
            lines.append((t, 1, {"type": "telem", "data": {
                "schema": "aegis.telem.v2", "seq": k, "sim_t": round(t, 4), "wall_ns": int(t * 1e9),
                "qnx": {"state": st, "role": state["role"], "epoch": state["epoch"],
                        "reasons": (["CLAMP_JOINT_POS"] if st == "CBF_CLAMPED" else []) +
                                   (["SSM_SLOW"] if st == "HUMAN_SLOW" else []) +
                                   (["SSM_STOP"] if st == "PROTECTIVE_STOP" else []) +
                                   (["ESTOP_LATCHED"] if st == "ESTOP" else []),
                        "speed_scale": round(sscale, 3), "h_min_staff_m": round(float(dmin), 3),
                        "h_min_head_m": round(float(np.linalg.norm(P.site_xpos[tip] - P.xpos[head_b]) - 0.1), 3),
                        "force_limit_n": 20.0, "clamp": clamp, "h": h, "policy_seq_applied": k // 2,
                        "stop_cat": "SS2" if st == "PROTECTIVE_STOP" else (
                            "SS1" if st == "ESTOP" and t < 13.3 else ("STO_BRAKE" if st == "ESTOP" else "NONE"))},
                "P": {"q": _r(P.qpos[:7], 7), "dq": _r(P.qvel[:7]), "tau_ai": _r(tP, 3), "tau_safe": _r(tS, 3),
                      "probe_force_n": round(fr["P"][1], 3), "min_staff_sep_m": round(float(dmin), 3),
                      "min_head_sep_m": None},
                "U": {"q": _r(U.qpos[:7], 7), "dq": _r(U.qvel[:7]), "tau": _r(U.ctrl[:7], 3),
                      "probe_force_n": round(fr["U"][1], 3), "min_staff_sep_m": None, "min_head_sep_m": None},
                "brain": {"model": "expert", "scripted": True, "p50_us": None, "p99_us": None, "age_ms": None,
                          "ood_score": None},
                "faults_active": ["rogue_torque"] if 4.0 <= t < 7.5 else [],
                "link": {"steps": k // 2, "replies": k // 2, "reply_ratio": 1.0, "drive_fallback_ticks": 0,
                         "host_stalls_20ms": 0}, "fixture": FIXTURE_LABEL}}))
    lines.sort(key=lambda x: (x[0], x[1]))
    return [x[2] for x in lines], q_home, err


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--menagerie", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seconds", type=float, default=15.0)
    a = ap.parse_args()
    m = build_model(a.menagerie)
    d = mujoco.MjData(m)
    mujoco.mj_forward(m, d)
    man = manifest(m, d)
    frames, q_home, err = simulate(m, a.seconds)
    with open(a.out, "w") as f:
        f.write(json.dumps(man, allow_nan=False) + "\n")
        for fr in frames:
            f.write(json.dumps(fr, allow_nan=False) + "\n")
    n = {k: sum(1 for x in frames if x["type"] == k) for k in ("pose", "telem", "event")}
    print(f"fixture -> {a.out}: {n}, ik err {err*1000:.1f} mm, q_home {np.round(q_home, 3).tolist()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
