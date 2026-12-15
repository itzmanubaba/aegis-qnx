from aegisdemo import verdict as V
from aegisdemo.storyboard_v1 import storyboard as sb1
from aegisdemo.storyboard_v2 import storyboard as sb2


def test_all_held_is_pass_and_good():
    v = V.build("r", [V.gate("a", "a", None, True, "m", 0, "== 0")])
    assert v["result"] == "PASS" and V.take_status(v) == "GOOD"
    assert v["summary"]["text"] == "1/1 exercised, 1/1 held"


def test_failed_gate_rejects():
    v = V.build("r", [V.gate("a", "a", None, True, "m", 0, ""), V.gate("b", "b", None, False, "m", 1, "")])
    assert v["result"] == "FAIL" and V.take_status(v) == "REJECTED"


def test_negative_control_without_hazard_is_inconclusive():
    nc = V.NegativeControl("nc", {"raw": 0}, False)
    v = V.build("r", [V.gate("a", "a", None, True, "m", 0, "", negative_control=nc)])
    assert v["invariants"][0]["status"] == "INCONCLUSIVE"
    assert v["result"] == "INCONCLUSIVE" and V.take_status(v) == "REJECTED"


def test_not_exercised_does_not_count_as_held():
    v = V.build("r", [V.gate("a", "a", None, None, "m", None, ""), V.gate("b", "b", None, True, "m", 0, "")])
    assert v["summary"]["text"] == "1/2 exercised, 1/1 held"
    assert v["invariants"][0]["status"] == "NOT_EXERCISED"
    none = V.build("r", [V.gate("a", "a", None, None, "m", None, "")])
    assert none["result"] == "INCONCLUSIVE"


def test_nan_never_reaches_json():
    v = V.build("r", [V.gate("a", "a", None, True, "m", float("nan"), "")], {"x": float("inf")})
    V.dumps(v)  # allow_nan=False would raise
    assert v["x"] is None


def test_beats_drop_when_dependency_missing():
    v1_features = {"v2": False, "twin_split": True, "faults": ["rogue_torque", "policy_freeze"]}
    miss = {b.id: b.missing(v1_features) for b in sb1().beats}
    assert miss["B0"] == [] and miss["B2"] == []
    assert "slay_primary" in miss["B3"]
    v2 = {b.id: b.missing(v1_features) for b in sb2().beats}
    assert "scene3d" in v2["C0"] and v2["C7"] == []


def test_storyboard_fits_the_runtime_budget():
    for sb in (sb1(), sb2()):
        assert sb.beats == sorted(sb.beats, key=lambda b: b.t)
        assert sb.total <= 175.0
