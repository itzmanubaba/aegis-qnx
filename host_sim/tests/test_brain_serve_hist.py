from brain.serve.faults import FaultParamError, validate
from brain.serve.hist import EDGES_US, LatencyHist, percentile

import pytest


def test_percentiles_exact():
    h = LatencyHist()
    h.extend(range(1, 101))
    s = h.summary()
    assert s["p50_us"] == 50 and s["p99_us"] == 99 and s["max_us"] == 100 and s["n"] == 100
    assert sum(s["hist"]["counts"]) == 100 and len(s["hist"]["counts"]) == len(EDGES_US) + 1


def test_over_counters_and_empty():
    h = LatencyHist()
    assert h.summary()["p50_us"] is None
    h.extend([100, 3000, 30000])
    s = h.summary()
    assert s["over_2ms"] == 2 and s["over_25ms"] == 1
    assert percentile([], 50) is None


def test_fault_validation_rejects_not_clamps():
    assert validate("policy_freeze", {})["duration_s"] == 0.3
    assert validate("rogue_torque", {"direction": "toward_limit"})["frac"] == 1.0
    for name, p in [("policy_freeze", {"duration_s": 9}), ("policy_freeze", {"duration_s": float("nan")}),
                    ("gpu_contention", {"procs": 9}), ("gpu_contention", {"procs": 2.5}),
                    ("rogue_torque", {"direction": "sideways"}), ("adv_obs", {"eps": 0.3}),
                    ("weight_corrupt", {"count": 0}), ("policy_kill", {"x": 1}), ("nope", {}),
                    ("policy_nan", {"duration_s": True})]:
        with pytest.raises(FaultParamError):
            validate(name, p)
