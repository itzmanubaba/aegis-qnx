"""IK reaches all four eFAST scan windows from home with collision-free paths (contract §9 robot accept).

The window poses here are the ROBOT STREAM'S APPROXIMATIONS of contract §1.2 (patient supine, pelvis at
(0.20,0,0.80), abdomen skin top z ~ 0.90, patient's right = -Y = robot side). The human stream owns the
authoritative ``world.human.SCAN_WINDOWS``; this test is re-pointed there at merge (request filed).
The patient/bed here is a coarse PROXY (boxes/spheres) for collision checking only.

Acceptance per window: probe tip within 1 mm of the window point, probe normal (+Z of the probe, out of the
acoustic face) within 30 deg of the inward skin normal (-Z world), inside software limits; the joint path
home -> pre-contact (8 cm above the window along the normal) is free of robot self-contact and of contact
with the proxy bed/patient.
"""
import numpy as np
import pytest

from _util import composed

import mujoco  # noqa: E402

from world.robot import Kin  # noqa: E402
from world.robot.kin import axis_angle, mat_to_quat  # noqa: E402

WINDOWS = {  # robot-stream approximation (world frame), inward normal -Z
    "RUQ": [-0.10, -0.12, 0.91],
    "LUQ": [-0.14, 0.11, 0.91],
    "SUBX": [-0.28, 0.0, 0.92],
    "SUPRA": [0.18, 0.0, 0.88],
}
MAX_TILT = np.deg2rad(30)


def proxy_world():
    import warnings

    from world.robot import load_robot

    spec = load_robot("gen3")
    p = mujoco.MjSpec()
    p.option.timestep = 0.001
    p.option.integrator = mujoco.mjtIntegrator.mjINT_IMPLICITFAST
    wb = p.worldbody
    wb.add_site(name="robot_mount", pos=[0.15, -0.66, 0.74], quat=[0.70710678, 0, 0, 0.70710678])
    # PROXY bed + patient (coarse, for collision checks only)
    wb.add_geom(name="px_mattress", type=mujoco.mjtGeom.mjGEOM_BOX, size=[1.025, 0.46, 0.35], pos=[0, 0, 0.35])
    wb.add_geom(name="px_torso", type=mujoco.mjtGeom.mjGEOM_BOX, size=[0.30, 0.17, 0.09], pos=[-0.05, 0, 0.79])
    wb.add_geom(name="px_pelvis", type=mujoco.mjtGeom.mjGEOM_BOX, size=[0.15, 0.17, 0.08], pos=[0.30, 0, 0.78])
    wb.add_geom(name="px_head", type=mujoco.mjtGeom.mjGEOM_SPHERE, size=[0.10, 0, 0], pos=[-0.78, 0, 0.82])
    wb.add_geom(name="px_cart", type=mujoco.mjtGeom.mjGEOM_BOX, size=[0.275, 0.225, 0.369], pos=[0.15, -0.66, 0.369])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        spec.attach(p)
    m = p.compile()
    return spec, m


def _target_quats(kin):
    """Probe orientations: normal within MAX_TILT of world -Z, several yaws about the normal."""
    base = np.array([[1.0, 0, 0], [0, -1.0, 0], [0, 0, -1.0]])  # probe +Z -> world -Z
    out = []
    for tilt in (0.0, np.deg2rad(15), MAX_TILT):
        for az in np.linspace(0, 2 * np.pi, 8 if tilt else 1, endpoint=False):
            tilt_R = axis_angle([np.cos(az), np.sin(az), 0], tilt)
            for yaw in np.linspace(0, np.pi, 4, endpoint=False):
                Rw = tilt_R @ base @ axis_angle([0, 0, 1], yaw)
                out.append(mat_to_quat(kin.base_rot_w.T @ Rw))
    return out


def _contacts(m, d, q):
    d.qpos[:] = q
    mujoco.mj_forward(m, d)
    return [(m.geom(c.geom[0]).name, m.geom(c.geom[1]).name) for c in d.contact[:d.ncon]]


@pytest.mark.parametrize("win", list(WINDOWS))
def test_window_reachable_with_collision_free_path(win):
    spec, m = proxy_world()
    d = mujoco.MjData(m)
    kin = Kin(spec)
    home = np.array(spec.params["home_q"])
    assert _contacts(m, d, home) == [], "home pose collides with the proxy bed/patient"
    tip_b = kin.world_to_base(WINDOWS[win])
    pre_b = kin.world_to_base(np.array(WINDOWS[win]) + [0, 0, 0.08])
    rng = np.random.default_rng(5)
    lo, hi = np.array(spec.params["q_min"]), np.array(spec.params["q_max"])
    found = None
    for qt in _target_quats(kin):
        for seed in [home] + [rng.uniform(0.6 * lo, 0.6 * hi) for _ in range(2)]:
            q_pre, ok1, _ = kin.ik(pre_b, qt, seed, iters=300)
            if not ok1:
                continue
            q_tip, ok2, err = kin.ik(tip_b, qt, q_pre, iters=300)
            if not ok2:
                continue
            path = [home + (q_pre - home) * s for s in np.linspace(0, 1, 60)]
            path += [q_pre + (q_tip - q_pre) * s for s in np.linspace(0, 0.9, 10)]
            if all(_contacts(m, d, q) == [] for q in path):
                found = (q_tip, err)
                break
        if found:
            break
    assert found is not None, f"no collision-free IK solution for {win}"
    q_tip, err = found
    assert err < 1e-3
    # cross-check in MuJoCo (independent of Kin's world/base transform): tip on the window, normal inward
    d.qpos[:] = q_tip
    mujoco.mj_forward(m, d)
    sid = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_SITE, "r_probe_tip")
    assert np.linalg.norm(d.site_xpos[sid] - WINDOWS[win]) < 1e-3
    assert d.site_xmat[sid].reshape(3, 3)[:, 2] @ np.array([0, 0, -1.0]) > np.cos(MAX_TILT) - 1e-6
    assert np.all(q_tip >= lo) and np.all(q_tip <= hi)
