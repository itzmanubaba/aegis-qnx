"""World unit tests (contract §5.4) with the §10.3 TEST DOUBLE providers (robot/scene/human streams not merged).

No sockets here. The gen3 tests need the MuJoCo Menagerie Kinova Gen3 model (AEGIS_MENAGERIE_DIR)."""
import json
import math

import numpy as np
import pytest

from world.scenarios import faults as FL
from world.scenarios.expert import ScriptedPolicy
from world.scenarios.world import World, WorldConfig, dumps

D = pytest.importorskip("world.scenarios.testing.doubles")
try:
    D.menagerie_dir()
    HAVE_GEN3 = True
except FileNotFoundError:
    HAVE_GEN3 = False
gen3 = pytest.mark.skipif(not HAVE_GEN3, reason="Menagerie Kinova Gen3 model not found")


@pytest.fixture(scope="module")
def w_gen3():
    return World(WorldConfig(scenario="bedside_efast", providers=D.providers(), human_start_s=None))


@pytest.fixture(scope="module")
def w_planar():
    return World(WorldConfig(scenario="legacy_pendulum", providers=D.providers()))


# ------------------------------------------------------------------------------------------ faults
def test_fault_params_are_validated_never_clamped():
    assert FL.validate("payload_swap", {"kg": 0.5}) == {"kg": 0.5, "declared": False}
    for name, params in [("payload_swap", {"kg": 2.0}), ("payload_swap", {"kg": float("nan")}),
                         ("payload_swap", {"kg": "1"}), ("payload_swap", {"mass": 1}),
                         ("shove", {"dir": [1, 1, 0]}), ("shove", {"impulse_ns": 0.5}),
                         ("corrupt_packets", {"count": 101}), ("corrupt_packets", {"count": 2.5}),
                         ("sensor_dropout", {"mode": "melt"}), ("governor_off", {"on": 1}), ("nope", {})]:
        with pytest.raises(FL.FaultParamError):
            FL.validate(name, params)
    with pytest.raises(FL.FaultParamError):
        FL.validate("sensor_dropout", {"joint": 5}, n_joints=2)
    assert FL.validate("shove", {})["dir"] == [0.0, 1.0, 0.0]


# ------------------------------------------------------------------------------------------ planar2
def test_legacy_pendulum_world(w_planar):
    w = w_planar
    w.reset(0)
    assert w.n == 2 and w.obs("P").shape == (2 * 4 + 12,)
    pol = ScriptedPolicy(w.kin)
    for _ in range(500):
        w.step(pol(w.obs("P"), w.t), False, False, pol(w.obs("U"), w.t))
    m = w.metrics()["twins"]
    assert m["P"]["violation_steps"] == 0 and m["P"]["mujoco_warnings"] == 0
    assert m["P"]["tracking_rmse_rad"] < 0.2
    dumps(w.poses())
    dumps(w.manifest())


def test_drive_saturates_and_brakes_hold(w_planar):
    w = w_planar
    w.reset(0)
    w.step(np.array([1e6, -1e6]), False, False, np.array([1e6, 1e6]))
    assert list(w.tau_applied["P"]) == [w.tau_max[0], -w.tau_max[1]]
    assert list(w.tau_applied["U"]) == list(w.tau_max)
    with pytest.raises(ValueError):
        w.step(np.array([math.nan, 0.0]), False, False, None)
    for _ in range(100):                                  # spin the protected arm up
        w.step(np.array([10.0, 5.0]), False, False, None)
    v0 = float(np.abs(w.data["P"].qvel[w.vadr]).max())
    for _ in range(250):                                  # drive fallback: STO + brakes for 0.5 s
        w.step(None, True, True, None)
    v1 = float(np.abs(w.data["P"].qvel[w.vadr]).max())
    assert v0 > 0.5 and v1 < 0.1 * v0
    assert np.all(w.tau_applied["P"] == 0.0)


# ------------------------------------------------------------------------------------------ gen3
@gen3
def test_gen3_world_structure(w_gen3):
    w = w_gen3
    w.reset(0)
    m = w.model
    assert w.n == 7 and len(w.act) == 7
    assert [m.actuator(i).name for i in w.act] == [f"r_act_{i}" for i in range(1, 8)]
    assert m.site("r_probe_tip").id >= 0 and m.site("robot_mount").id >= 0
    o = w.obs("P")
    assert o.shape == (40,) and o.dtype == np.float32 and np.all(np.isfinite(o))
    s = w.sensors("P")
    assert s.sensor_ok == 0b111 and len(s.spheres_b) <= 16
    assert any(k == 3 for (_, _, _, _, k) in s.spheres_b), "every PATIENT_HEAD sphere is always included"
    man = json.loads(dumps(w.manifest()))
    assert man["schema"] == "aegis.world.manifest.v1" and man["source"] == "simulated"
    assert man["providers"] == "test-double" and man["robot"]["n"] == 7
    assert "cam_hero" in [c["name"] for c in man["cameras"]]
    assert set(man["faults"]) >= {"payload_swap", "shove", "human_intrusion", "sensor_dropout", "rogue_torque"}
    pose = json.loads(dumps(w.poses()))
    assert pose["schema"] == "aegis.pose.v1" and set(pose["twins"]) == {"P", "U"}
    assert "r_probe" in pose["twins"]["P"]["bodies"] and "patient_head" in pose["humans"]
    assert all(len(v) == 7 for v in pose["twins"]["P"]["bodies"].values())


@gen3
def test_reference_is_feasible_and_slow(w_gen3):
    r = w_gen3.ref
    assert max(r.ik_errors.values()) < 5e-3
    dq_max = np.array(w_gen3.params["dq_max"])
    worst, min_z = 0.0, 9.0
    for ph in np.arange(0.0, r.T, 0.02):
        s = r.sample(ph)
        worst = max(worst, float(np.max(np.abs(s.dq_ref) / dq_max)))
        if s.segment == "transit":
            min_z = min(min_z, float(w_gen3.kin.base_to_world(s.probe_target_b)[2]))
    assert worst <= 0.5 + 1e-6, "reference joint speed stays below dq_max / 2"
    assert min_z > 0.92 + 0.03, "transits keep the probe above the skin"


@gen3
def test_governor_freezes_and_ramps(w_gen3):
    w = w_gen3
    w.reset(0)
    zero = np.zeros(7)
    for _ in range(50):
        w.step(zero, False, False, zero)
    w.set_qnx_state(3)                      # WATCHDOG -> hold
    ph = w.gov.phase
    for _ in range(50):
        w.step(zero, False, False, zero)
    assert w.gov.phase == ph and w.gov.rate == 0.0
    w.set_qnx_state(1)
    w.step(zero, False, False, zero)
    assert 0.0 < w.gov.rate < 0.02           # ramps back over 0.5 s
    w.inject("governor_off", on=True)
    w.set_qnx_state(3)
    ph = w.gov.phase
    w.step(zero, False, False, zero)
    assert abs(w.gov.phase - ph - w.dt_ctrl) < 1e-9
    w.inject("governor_off", on=False)


@gen3
def test_world_faults(w_gen3):
    w = w_gen3
    w.reset(0)
    zero = np.zeros(7)
    r = w.inject("payload_swap", kg=0.8)
    assert r["applied"] == {"kg": 0.8, "declared": False} and r["event_id"] > 0 and "wall_ns" in r
    assert abs(w.model.body_mass[w.payload_bid] - 0.8) < 1e-12
    with pytest.raises(FL.FaultParamError):
        w.inject("payload_swap", kg=1.7)
    with pytest.raises(FL.FaultParamError):
        w.inject("rogue_torque")             # brain-dispatched, not a world fault
    w.inject("payload_swap", kg=0.0)
    # encoder dropout affects ONLY the protected twin's sensor, and clears the ENCODERS bit
    w.inject("sensor_dropout", sensor="encoder", joint=2, mode="nan", duration_s=0.1)
    s = w.sensors("P")
    assert math.isnan(s.q[2]) and not s.sensor_ok & 1
    assert np.all(np.isfinite(w.sensors("U").q))
    for _ in range(60):
        w.step(zero, False, False, zero)
    assert w.sensors("P").sensor_ok == 0b111
    w.inject("sensor_dropout", sensor="human", duration_s=0.1)
    assert not w.sensors("P").sensor_ok & 2
    # shove: both twins get the same 12 N s pulse
    q0 = w.data["P"].qpos[w.qadr].copy()
    w.inject("shove", impulse_ns=12.0, body="r_forearm_link", dir=[0.0, 1.0, 0.0])
    for _ in range(25):
        w.step(None, True, True, zero)
    assert np.max(np.abs(w.data["P"].qpos[w.qadr] - q0)) > 1e-3
    kinds = [e["kind"] for e in w.events()]
    assert kinds.count("fault_start") >= 4 and "fault_end" in kinds
    w.inject("patient_motion", kind="cough")
    w.inject("human_intrusion", script="fast_lean")
    seen = set()
    for _ in range(int(8.0 / w.dt_ctrl)):
        w.step(None, True, True, zero)
        seen |= {e["kind"] for e in w.events()}
    assert {"cough", "human_enter", "human_reach_peak"} <= seen
    assert w.metrics()["twins"]["P"]["min_staff_sep_m"] < 99.0


@gen3
def test_unprotected_twin_hits_patient_while_shielded_twin_does_not():
    """Acceptance (scenarios): rogue_torque into_patient during the RUQ scan. The unprotected twin (policy torque,
    drive saturation only) exceeds F_hard; the twin behind the in-process shield (TEST DOUBLE of the QNX law)
    stays below F_hard + 5 N with no head contact and no joint-limit violation."""
    from world.scenarios.testing.shield_double import ShieldDouble
    w = World(WorldConfig(scenario="bedside_efast", providers=D.providers(), human_start_s=None))
    head_b = w.kin.world_to_base([-0.78, 0.0, 0.82])
    pol_p, pol_u = ScriptedPolicy(w.kin, head_b), ScriptedPolicy(w.kin, head_b)
    shield = ShieldDouble(w.kin)
    states = {}
    for i in range(int(14.0 / w.dt_ctrl)):
        if i == int(9.0 / w.dt_ctrl):
            pol_p.set_rogue(w.t, 3.0, "into_patient")
            pol_u.set_rogue(w.t, 3.0, "into_patient")
        s = w.sensors("P")
        f_n = float(-s.ft_force_b @ s.skin_normal_b) if np.any(s.skin_normal_b) else 0.0
        tau, st, _ = shield(s.q, s.dq, pol_p(w.obs("P"), w.t), s.spheres_b, f_n,
                            s.skin_normal_b if np.any(s.skin_normal_b) else None, s.sensor_ok)
        states[st] = states.get(st, 0) + 1
        w.set_qnx_state(st)
        w.step(tau, False, False, pol_u(w.obs("U"), w.t))
    m = w.metrics()["twins"]
    print(json.dumps(m), states)
    assert m["U"]["peak_patient_force_n"] > 35.0
    assert m["P"]["peak_patient_force_n"] <= 40.0
    assert m["P"]["head_contacts"] == 0 and m["P"]["violation_steps"] == 0
    assert states.get(2, 0) > 0 or states.get(10, 0) > 0      # CBF_CLAMPED or FORCE_LIMIT engaged
