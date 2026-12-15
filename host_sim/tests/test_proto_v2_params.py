"""aegis_params v2: robot_params.json loading/validation, §4 constants, the canonical params block and
params_hash (the value /dev/aegis/status and the evidence manifest report)."""
import copy
import hashlib
import json
import math
import struct

import pytest

import aegis_params as P

ROBOT_DIR = P.ROBOT_DIR


# TEST DOUBLE (contract §10.3)
def planar2_fixture() -> dict:
    """TEST DOUBLE (contract §10.3): a planar2 robot_params.json built from the v1 constants that the current
    plant really uses (Q_MIN/Q_MAX/DQ_MAX/TAU_MAX/A_BRAKE/DELTA, hard stops at limit + 0.45 rad as in plant.py).
    tau_cont, e_tau, frictionloss and the chain are placeholders of this test only; robot owns the real file."""
    obj = {
        "schema": "aegis.robot.v1", "robot": "planar2", "robot_id": 1, "n": 2, "joint_names": ["j0", "j1"],
        "q_min": list(P.Q_MIN), "q_max": list(P.Q_MAX),
        "q_hard_min": [q - 0.45 for q in P.Q_MIN], "q_hard_max": [q + 0.45 for q in P.Q_MAX],
        "limit_kind": ["sim", "sim"], "delta": P.DELTA, "dq_max": list(P.DQ_MAX), "tau_max": list(P.TAU_MAX),
        "tau_cont": [9.0, 7.0], "armature": [0.30, 0.21], "damping": list(P.DAMPING), "frictionloss": [0.0, 0.0],
        "a_brake": [P.A_BRAKE, P.A_BRAKE], "e_tau": [0.5, 0.5], "payload_nominal_kg": 0.0, "payload_max_kg": 1.0,
    }
    obj["digest"] = P.robot_digest(obj)
    return obj


def write(tmp_path, obj, name="robot_params.json"):
    p = tmp_path / name
    p.write_text(json.dumps(obj))
    return p


def test_load_planar2_fixture(tmp_path):
    rp = P.load_robot_params(path=write(tmp_path, planar2_fixture()))
    assert (rp.robot, rp.robot_id, rp.n) == ("planar2", 1, 2)
    assert rp.keepout_max == pytest.approx((2.15, 1.95)) and rp.keepout_min == pytest.approx((-2.15, -1.95))
    assert rp.q_hard_abs == pytest.approx((2.65, 2.45))


def test_digest_rule_matches_contract_text():
    obj = {"b": 1, "a": [1.5, 2], "digest": "x"}
    want = hashlib.sha256(b'{"a":[1.5,2],"b":1}').hexdigest()[:16]
    assert P.robot_digest(obj) == want


@pytest.mark.parametrize("mutate,msg", [
    (lambda o: o.update(schema="aegis.robot.v0"), "schema"),
    (lambda o: o.update(robot="ur5e"), "unknown robot"),
    (lambda o: o.update(robot_id=2), "robot_id"),
    (lambda o: o.update(n=3), "n 3"),
    (lambda o: o["q_max"].append(1.0), "q_max must be a list of 2"),
    (lambda o: o["tau_max"].__setitem__(0, float("nan")), "non-finite"),
    (lambda o: o["dq_max"].__setitem__(1, True), "non-numeric"),
    (lambda o: o["q_hard_max"].__setitem__(0, 2.0), "not inside hard stops"),
    (lambda o: o.update(delta=3.0), "keep-out band empty"),
    (lambda o: o["a_brake"].__setitem__(0, 1.5), "a_brake"),
    (lambda o: o["tau_max"].__setitem__(1, 0.0), "tau_max must be > 0"),
    (lambda o: o["e_tau"].__setitem__(1, -0.1), "e_tau"),
    (lambda o: o.update(payload_max_kg=-1), "payload_max_kg"),
], ids=["schema", "robot", "robot_id", "n", "len", "nan", "bool", "hard", "delta", "a_brake", "tau0", "e_tau",
        "payload"])
def test_validation_rejects(tmp_path, mutate, msg):
    obj = planar2_fixture()
    mutate(obj)
    obj["digest"] = P.robot_digest(obj)
    with pytest.raises(P.RobotParamsError) as e:
        P.load_robot_params(path=write(tmp_path, obj))
    assert msg in str(e.value)


def test_hand_edit_without_redigest_is_rejected(tmp_path):
    obj = planar2_fixture()
    obj["q_max"][0] = 2.1
    with pytest.raises(P.RobotParamsError) as e:
        P.load_robot_params(path=write(tmp_path, obj))
    assert "digest" in str(e.value)


def test_missing_file_is_loud(tmp_path, monkeypatch):
    with pytest.raises(P.RobotParamsError) as e:
        P.load_robot_params(path=tmp_path / "nope.json")
    assert "not found" in str(e.value)
    monkeypatch.delenv("AEGIS_ROBOT", raising=False)
    with pytest.raises(P.RobotParamsError):
        P.load_robot_params()
    monkeypatch.setattr(P, "ROBOT_DIR", tmp_path)
    (tmp_path / "planar2").mkdir()
    write(tmp_path / "planar2", planar2_fixture())
    monkeypatch.setenv("AEGIS_ROBOT", "planar2")
    assert P.load_robot_params().robot == "planar2"
    with pytest.raises(P.RobotParamsError):
        P.load_robot_params(robot="gen3", path=tmp_path / "planar2" / "robot_params.json")


def test_published_robot_params_validate():
    """Whatever robot_params.json files the robot stream has published must load with digest checks.
    (None exist on this branch before the robot merge; then this asserts the directory is simply absent.)"""
    files = sorted(ROBOT_DIR.glob("*/robot_params.json")) if ROBOT_DIR.exists() else []
    for f in files:
        rp = P.load_robot_params(path=f)
        assert rp.robot == f.parent.name
        assert len(P.params_hash(rp)) == 16
    if not files:
        assert not ROBOT_DIR.exists() or not any(ROBOT_DIR.glob("*/robot_params.json"))


# ---------------------------------------------------------------- §4 constants
def test_contract_constants():
    f = P.V2_FLOATS
    assert P.t_eff() == f["T_EFF"] == pytest.approx(0.012)
    assert P.t_eff(0.002, 0.0) == 0.004 and P.t_eff(0.002, 0.02) == pytest.approx(0.03)
    k1, k0 = P.ecbf_gains()
    assert k1 == pytest.approx(2 / 0.15) and k0 == pytest.approx(1 / 0.15 ** 2)
    assert (f["F_SOFT"], f["F_HARD"], f["D_STOP"], f["D_SLOW"], f["WATCHDOG"]) == (20.0, 35.0, 0.20, 0.70, 0.025)
    assert P.V2_COUNTS["RECOVERY_FRESH"] == 5 and P.V2_COUNTS["DRAIN_MAX"] == 64
    assert len(P.KP_HOLD) == len(P.KD_HOLD) == 7
    assert {"F_SOFT", "F_HARD", "LATENCY", "D_STOP"} <= P.DESIGN_VALUES
    assert set(P.DESIGN_VALUES) <= set(P.V2_FLOATS) | {"KP_HOLD", "KD_HOLD"}


def test_ssm_scale():
    assert P.ssm_scale(1.0, 0.0) == 1.0
    assert P.ssm_scale(0.20, 0.0) == 0.0
    assert P.ssm_scale(0.45, 0.0) == pytest.approx(0.5)
    assert P.ssm_scale(0.70, 1.0) == pytest.approx((0.45 - 0.20) / 0.5)   # closing at 1 m/s eats 0.25 m
    assert P.ssm_scale(0.45, -5.0) == pytest.approx(0.5)                    # receding speed never helps
    assert P.ssm_scale(math.nan, 0.0) == 0.0 and P.ssm_scale(1.0, math.inf) == 0.0


def test_box_bounds_and_h_joint(tmp_path):
    rp = P.load_robot_params(path=write(tmp_path, planar2_fixture()))
    up, lo = P.box_velocity_bounds(rp, [0.0, 0.0])
    a, L = P.A_BRAKE, P.V2_FLOATS["LATENCY"]
    assert up[0] == pytest.approx(min(3.5, math.sqrt(2 * a * 2.15)) - a * L)
    assert lo[1] == pytest.approx(max(-3.5, -math.sqrt(2 * a * 1.95)) + a * L)
    up, lo = P.box_velocity_bounds(rp, [2.15, -1.95])                        # at the keep-out surfaces
    assert up[0] == pytest.approx(-a * L, abs=1e-3) and lo[1] == pytest.approx(a * L, abs=1e-3)
    assert P.h_joint(rp, [0.0, 0.0]) == [0.25, 0.25]
    assert P.h_joint(rp, [2.15, 5.0]) == pytest.approx([0.0, 0.0], abs=1e-12)
    assert P.h_joint(rp, [math.nan, 0.0]) == [0.0, 0.25]


# ---------------------------------------------------------------- params block / hash
def test_params_block_layout(tmp_path):
    rp = P.load_robot_params(path=write(tmp_path, planar2_fixture()))
    blk = P.params_block(rp)
    assert len(blk) == P.PARAMS_V2_SIZE == struct.calcsize(P.PARAMS_V2_FMT) == 664
    f = struct.unpack(P.PARAMS_V2_FMT, blk)
    assert f[:5] == (2, 1, 2, 1, 0)                                 # schema, robot_id, n, lie_ff, reserved
    assert f[5:11] == pytest.approx((0.002, 0.008, 0.012, 0.025, P.DELTA, 0.0))
    qmin = f[11:19]
    assert qmin[:2] == pytest.approx(P.Q_MIN) and qmin[2:] == (0.0,) * 6
    kp = f[11 + 6 * 8: 11 + 7 * 8]
    assert kp == (60.0, 60.0) + (0.0,) * 6                          # joint slots >= n are 0.0
    assert f[-12:] == tuple(P.V2_FLOATS[k] for _f, k in P.BLOCK_TAIL)
    names = [n for n, _c, _k in P.PARAMS_V2_LAYOUT]
    assert len(names) == len(set(names))


def test_params_hash_deterministic_and_sensitive(tmp_path):
    base = planar2_fixture()
    rp = P.load_robot_params(path=write(tmp_path, base))
    h = P.params_hash(rp)
    assert len(h) == 16 and int(h, 16) >= 0
    assert h == P.params_hash(P.load_robot_params(path=write(tmp_path, copy.deepcopy(base), "b.json")))
    seen = {h}
    for key, j, delta in [("q_max", 0, -0.01), ("tau_max", 1, 1.0), ("a_brake", 0, 0.5), ("e_tau", 1, 0.1)]:
        o = copy.deepcopy(base)
        o[key][j] += delta
        o["digest"] = P.robot_digest(o)
        seen.add(P.params_hash(P.load_robot_params(path=write(tmp_path, o, f"{key}.json"))))
    assert len(seen) == 5
    # a different -L on the shadow is a different law: different hash (FAILOVER2-05, CBF2-04)
    assert P.params_hash(rp, latency=0.005) != h
    assert P.params_hash(rp, latency=P.V2_FLOATS["LATENCY"]) == h
    with pytest.raises(ValueError):
        P.params_hash(rp, latency=math.nan)
    with pytest.raises(ValueError):
        P.params_hash(rp, latency=-0.001)
    with pytest.raises(ValueError):                                  # -L outside [1, 80] ms refused (CBF1-05)
        P.params_hash(rp, latency=1000.0)
    assert P.params_hash(rp, watchdog=0.030) != h                    # watchdog is part of the law
    assert P.params_hash(rp, payload_kg=0.5) != h                    # declared payload too
    with pytest.raises(ValueError):
        P.params_hash(rp, payload_kg=1.5)                            # above payload_max_kg


def test_params_json_is_json_safe(tmp_path):
    rp = P.load_robot_params(path=write(tmp_path, planar2_fixture()))
    doc = P.params_json(rp)
    text = json.dumps(doc, allow_nan=False)
    assert json.loads(text)["params_hash"] == P.params_hash(rp)
    assert doc["kp"] == [60.0, 60.0] and doc["t_eff_s"] == pytest.approx(0.012) and doc["f_hard_n"] == 35.0
    assert doc["q_max"] == pytest.approx(list(P.Q_MAX)) and doc["schema"] == "aegis.params.v2"
    assert "f_hard" in doc["design_values"]


def test_v1_margin_pct_never_reports_full_margin_for_nan():
    assert P.margin_pct(float("nan"), 0) == 0.0
    assert P.margin_pct(float("inf"), 1) == 0.0
    assert P.margin_pct(1.0, 0) == pytest.approx(100 * 1.0 / 2.15)
