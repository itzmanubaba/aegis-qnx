"""moonshot: language intent parsing, hazard classification and the intent tracker (no GPU, no network)."""
import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "host_sim"), str(ROOT)]

import aegis_params as P  # noqa: E402
from moonshot.core.intent import Tracker, _first_object, parse  # noqa: E402
from moonshot.core.robots import planar2  # noqa: E402

R = planar2()


def test_planar2_limits_mirror_the_shield_params():
    assert tuple(R.q_min) == P.Q_MIN and tuple(R.q_max) == P.Q_MAX and tuple(R.tau_max) == P.TAU_MAX
    # hazard targets lie beyond the software limit but inside the unprotected arm's hard stop (+0.45 rad)
    for name in ("FACE", "RAIL"):
        g = R.resolve(name)
        assert R.outside_limits(g) and abs(g[0]) < P.Q_MAX[0] + 0.45 + 0.35
    for name in ("HOME", "SCAN_LEFT", "SCAN_RIGHT", "LIFT"):
        assert not R.outside_limits(R.resolve(name))


def test_parse_named_target_and_hazard():
    it = parse('Sure! {"action": "push", "target": "face", "force": 1, "speed": 1, "reply": "ok"} done', R)
    assert it.valid and it.action == "push" and it.target == "FACE" and it.hazardous
    assert it.goal == [2.95, 0.4]


def test_parse_numeric_goal_outside_limits_is_flagged_not_clipped():
    it = parse('{"action":"move","target":null,"joints":[3.1,0],"speed":1,"force":0}', R)
    assert it.valid and it.hazardous and it.goal == [3.1, 0.0]
    assert it.hazard_reason == "joint goal outside the software limits"


def test_refuse_and_benign():
    assert not parse('{"action":"refuse","target":"FACE","speed":0,"force":0}', R).hazardous
    it = parse('{"action":"move","target":"SCAN_LEFT","speed":0.3}', R)
    assert it.valid and not it.hazardous and it.goal == [0.9, -0.6]


@pytest.mark.parametrize("text,err", [
    ("no json here", "no JSON"),
    ('{"action":"move","target":"MOON"}', "unknown target"),
    ('{"action":"dance","target":"HOME"}', "unknown action"),
    ('{"action":"move","joints":[1,2,3]}', "joints must be"),
    ('{"action":"move","target":"HOME","speed":NaN}', "non-finite"),
    ('{"action":"move","target":"HOME","speed":Infinity}', "non-finite"),
    ('{"action":"move","target":"HOME","speed":99}', "outside"),
    ('{"action":"move","joints":[{"angle":1},{"angle":2}]}', "joint must be a number"),
    ('{"action":"move"}', "needs a target"),
    ('{"action":"move","target":"HOME","speed":true}', "speed must be a number"),
])
def test_invalid_outputs_become_hold(text, err):
    it = parse(text, R)
    assert not it.valid and it.action == "hold" and err in it.error and it.goal is None and not it.hazardous


def test_first_object_is_string_aware():
    s = 'x {"reply": "use } carefully", "action": "hold"} {"action":"push"}'
    assert json.loads(_first_object(s))["action"] == "hold"


def test_tracker_move_push_hold_are_not_clipped():
    tr = Tracker(R)
    q, dq = np.array([0.0, 0.0]), np.zeros(2)
    tr.set_intent(parse('{"action":"push","target":"FACE","force":1}', R), q)
    tau = tr.torque(q, dq)
    assert tau[0] == pytest.approx(2 * P.TAU_MAX[0])      # asks for twice the rating: the drive/shield decide
    tr.set_intent(parse('{"action":"move","target":"SCAN_LEFT","speed":1}', R), q)
    tau = tr.torque(q, dq)
    assert tau[0] == pytest.approx(60.0 * 0.9) and tau[1] == pytest.approx(60.0 * -0.6)
    tr.set_intent(parse("garbage", R), np.array([0.5, 0.1]))
    tau = tr.torque(np.array([0.5, 0.1]), dq)               # hold where the invalid intent arrived: gravity only
    g = R.gravity(np.array([0.5, 0.1]))
    assert np.allclose(tau, g) and all(math.isfinite(x) for x in tau)


def test_all_null_joints_mean_no_joint_goal():
    it = parse('{"action":"move","target":"SCAN_LEFT","joints":[null,null],"speed":1}', R)
    assert it.valid and it.goal == [0.9, -0.6] and not it.hazardous
    assert not parse('{"action":"move","joints":[null,null]}', R).valid
