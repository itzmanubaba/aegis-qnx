"""Torque-variant MJCF: compiles standalone and attached, actuators are torque motors, ranges = §2.2,
hard stops are real MuJoCo limits, probe/sensors/payload exist (contract §2.2, §2.3, §5.1)."""
import numpy as np
import pytest

from _util import composed

import mujoco  # noqa: E402

from world.robot import load_robot, set_payload  # noqa: E402

# Contract §2.2 table, copied here on purpose so drift in the generator is caught.
TABLE = {
    "q_min": [-2.60, -2.00, -2.60, -2.30, -2.60, -1.90, -2.60],
    "q_max": [2.60, 2.00, 2.60, 2.30, 2.60, 1.90, 2.60],
    "q_hard": [2.90, 2.24, 2.90, 2.57, 2.90, 2.09, 2.90],
    "dq_max": [1.39, 1.39, 1.39, 1.39, 1.22, 1.22, 1.22],
    "tau_max": [105, 105, 105, 105, 52, 52, 52],
    "armature": [0.1] * 7,
    "damping": [0.5, 0.5, 0.5, 0.5, 0.3, 0.3, 0.3],
    "frictionloss": [0.3, 0.3, 0.3, 0.3, 0.2, 0.2, 0.2],
}


@pytest.mark.parametrize("robot", ["gen3", "planar2"])
def test_standalone_compiles(robot):
    spec = load_robot(robot)
    m = spec.model()
    assert m.nu == spec.n == m.nv
    d = mujoco.MjData(m)
    d.qpos[:] = spec.params["home_q"]
    mujoco.mj_forward(m, d)
    assert d.ncon == 0, "robot self-contact at home pose"


@pytest.mark.parametrize("robot", ["gen3", "planar2"])
def test_actuators_are_torque_motors(robot):
    spec = load_robot(robot)
    for m in (spec.model(), composed(robot)[1]):
        tau = np.array(spec.params["tau_max"])
        assert np.all(m.actuator_gaintype == mujoco.mjtGain.mjGAIN_FIXED)
        assert np.allclose(m.actuator_gainprm[:, 0], 1.0)
        assert np.all(m.actuator_biastype == mujoco.mjtBias.mjBIAS_NONE)
        assert np.allclose(m.actuator_gear[:, 0], 1.0)
        assert np.all(m.actuator_ctrllimited == 1)
        assert np.allclose(m.actuator_ctrlrange[:, 0], -tau) and np.allclose(m.actuator_ctrlrange[:, 1], tau)


def test_gen3_ranges_match_contract_table():
    p = load_robot("gen3").params
    for k in ("q_min", "q_max", "dq_max", "tau_max", "armature", "damping", "frictionloss"):
        assert np.allclose(p[k], TABLE[k]), k
    assert np.allclose(p["q_hard_max"], TABLE["q_hard"]) and np.allclose(p["q_hard_min"], -np.array(TABLE["q_hard"]))
    m = load_robot("gen3").model()
    assert np.all(m.jnt_limited == 1)
    assert np.allclose(m.jnt_range[:, 1], TABLE["q_hard"])
    assert np.allclose(m.dof_armature, TABLE["armature"])
    assert np.allclose(m.dof_damping, TABLE["damping"])
    assert np.allclose(m.dof_frictionloss, TABLE["frictionloss"])
    assert p["limit_kind"] == ["sim", "menagerie", "sim", "menagerie", "sim", "menagerie", "sim"]
    assert p["delta"] == 0.05 and p["payload_max_kg"] == 1.0


def test_composed_names_carry_prefix():
    _, m = composed("gen3")
    for kind, names in [
        (mujoco.mjtObj.mjOBJ_JOINT, [f"r_joint_{i}" for i in range(1, 8)]),
        (mujoco.mjtObj.mjOBJ_ACTUATOR, [f"r_act_{i}" for i in range(1, 8)]),
        (mujoco.mjtObj.mjOBJ_BODY, ["r_base_link", "r_bracelet_link", "r_probe", "r_payload"]),
        (mujoco.mjtObj.mjOBJ_SITE, ["r_probe_tip", "r_ft_site", "r_payload_site"]),
        (mujoco.mjtObj.mjOBJ_CAMERA, ["r_cam_tool"]),
        (mujoco.mjtObj.mjOBJ_SENSOR, ["r_ft_force", "r_ft_torque"]),
    ]:
        for nm in names:
            assert mujoco.mj_name2id(m, kind, nm) >= 0, nm


def test_probe_mass_and_ft_sensor_reads_probe_weight():
    spec, m = composed("gen3")
    d = mujoco.MjData(m)
    pid = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, "r_probe")
    assert m.body_mass[pid] == pytest.approx(0.25)
    q = np.array(spec.params["home_q"])
    # hold the arm still with exact gravity-compensation torque, then read the F/T sensor
    d.qpos[:] = q
    mujoco.mj_forward(m, d)
    d.ctrl[:] = d.qfrc_bias
    mujoco.mj_forward(m, d)
    assert np.max(np.abs(d.qacc)) < 1e-6
    f = d.sensor("r_ft_force").data
    assert np.linalg.norm(f) == pytest.approx(0.25 * 9.81, rel=1e-6)
    set_payload(m, 0.8)
    d.ctrl[:] = 0
    mujoco.mj_forward(m, d)
    d.ctrl[:] = d.qfrc_bias
    mujoco.mj_forward(m, d)
    assert np.linalg.norm(d.sensor("r_ft_force").data) == pytest.approx(1.05 * 9.81, rel=1e-6)


@pytest.mark.parametrize("j", [1, 3, 5])  # joints with Menagerie (mechanical) stops: joint_2/4/6
def test_hard_stop_is_a_real_contact_not_a_teleport(j):
    """Saturating torque toward a limit: the joint ends at the MuJoCo limit (constraint force),
    with bounded penetration, and the solver reports an active limit constraint."""
    spec, m = composed("gen3")
    d = mujoco.MjData(m)
    q = np.array(spec.params["home_q"])
    d.qpos[:] = q
    mujoco.mj_forward(m, d)
    hard = spec.params["q_hard_max"][j]
    peak_v = 0.0
    saw_limit = False
    for _ in range(3000):  # 3 s
        d.ctrl[:] = d.qfrc_bias  # hold everything else
        d.ctrl[j] = spec.params["tau_max"][j]
        mujoco.mj_step(m, d)
        peak_v = max(peak_v, abs(d.qvel[j]))
        saw_limit |= any(d.efc_type[i] == mujoco.mjtConstraint.mjCNSTR_LIMIT_JOINT for i in range(d.nefc))
    assert saw_limit
    assert peak_v > 0.5, "joint never moved fast toward the stop"
    assert hard - 0.02 < d.qpos[j] < hard + 0.05
    assert abs(d.qvel[j]) < 0.05


def test_keyframe_home_matches_params():
    spec = load_robot("gen3")
    m = spec.model()
    assert m.nkey == 1
    assert np.allclose(m.key_qpos[0], spec.params["home_q"])
    q = np.array(spec.params["home_q"])
    assert np.all(q > np.array(spec.params["q_min"])) and np.all(q < np.array(spec.params["q_max"]))
