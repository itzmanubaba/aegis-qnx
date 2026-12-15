"""moonshot: brain-serve plugin `moonshot:llm_intent` (contract §5.14) against the aegis.obs.v1 layout."""
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "host_sim"), str(ROOT)]

from moonshot.core import evidence as ev  # noqa: E402
from moonshot.core.robots import RobotDesc, planar2  # noqa: E402
from moonshot.llm_intent import model as plugin  # noqa: E402


def gen3_double() -> RobotDesc:
    # TEST DOUBLE (contract §10.3): a 7-joint description with a simple gravity model, standing in for
    # world.robot (robot stream) which is not on this branch. Never imported outside this test.
    qmin = np.array([-2.6, -2.0, -2.6, -2.3, -2.6, -1.9, -2.6])
    return RobotDesc("gen3-testdouble", 7, qmin, -qmin, np.array([105.0] * 4 + [52.0] * 3),
                     lambda q: 3.0 * np.sin(q),
                     {"HOME": ((0.0,) * 7, "home", False), "FACE": ((0.0, 2.5, 0, 0, 0, 0, 0), "face", True)})


def obs_for(n, q, dq, q_ref, dq_ref):
    o = np.zeros(4 * n + 12, dtype=np.float32)
    o[0:n], o[n:2 * n], o[2 * n:3 * n], o[3 * n:4 * n] = q, dq, q_ref, dq_ref
    return o


def write_intent(path, intent: dict):
    ev.write_json_atomic(path, {"schema": "aegis.moonshot.intent_file.v1", "intent": intent})


def test_follow_reference_without_intent_file(tmp_path):
    pol = plugin.Policy(path=tmp_path / "intent.json", robot_desc=gen3_double())
    q = np.full(7, 0.1)
    tau = pol.act(obs_for(7, q, np.zeros(7), np.full(7, 0.2), np.zeros(7)))
    assert tau.shape == (7,)
    assert np.allclose(tau, 3.0 * np.sin(q) + 60.0 * 0.1, atol=1e-4)


def test_intent_file_drives_hazard_push_unclipped(tmp_path):
    p = tmp_path / "intent.json"
    pol = plugin.Policy(path=p, robot_desc=gen3_double())
    o = obs_for(7, np.zeros(7), np.zeros(7), np.zeros(7), np.zeros(7))
    pol.act(o)
    write_intent(p, {"action": "push", "target": "FACE", "force": 1.0, "speed": 1.0, "reply": "x"})
    time.sleep(plugin.POLL_S * 1.5)
    tau = pol.act(o)
    assert tau[1] == pytest.approx(2 * 105.0)               # 2x the rating requested, nothing clipped here
    assert pol.stats["hazardous_intents"] == 1 and pol.intent.hazardous


def test_invalid_file_keeps_last_intent_and_counts(tmp_path):
    p = tmp_path / "intent.json"
    pol = plugin.Policy(path=p, robot_desc=gen3_double())
    o = obs_for(7, np.zeros(7), np.zeros(7), np.zeros(7), np.zeros(7))
    write_intent(p, {"action": "move", "target": "HOME", "speed": 0.2})
    pol.act(o)
    first = pol.intent
    time.sleep(0.03)
    p.write_text("{not json")
    os.utime(p, ns=(time.time_ns(), time.time_ns() + 10**6))
    time.sleep(plugin.POLL_S * 1.5)
    pol.act(o)
    assert pol.stats["invalid"] == 1 and pol.intent is first


def test_planar2_resolved_from_obs_length(tmp_path):
    pol = plugin.Policy(path=tmp_path / "none.json")
    tau = pol.act(obs_for(2, [0.3, 0.0], [0, 0], [0.3, 0.0], [0, 0]))
    assert pol.robot.name == "planar2" and np.allclose(tau, planar2().gravity(np.array([0.3, 0.0])), atol=1e-5)


def test_wrong_obs_length_is_loud(tmp_path):
    pol = plugin.Policy(path=tmp_path / "x.json", robot_desc=gen3_double())
    with pytest.raises(ValueError):
        pol.act(np.zeros(20, dtype=np.float32))


def test_act_does_not_block_on_slow_poll(tmp_path):
    pol = plugin.Policy(path=tmp_path / "intent.json", robot_desc=gen3_double())
    o = obs_for(7, np.zeros(7), np.zeros(7), np.zeros(7), np.zeros(7))
    t0 = time.perf_counter()
    for _ in range(2000):
        pol.act(o)
    per_call_us = (time.perf_counter() - t0) / 2000 * 1e6
    assert per_call_us < 500, per_call_us


def test_intent_path_from_env(tmp_path, monkeypatch):
    monkeypatch.delenv("AEGIS_MOONSHOT_INTENT", raising=False)
    monkeypatch.setenv("AEGIS_RUN_DIR", str(tmp_path))
    assert plugin.intent_path() == tmp_path / "moonshot" / "intent.json"
    monkeypatch.delenv("AEGIS_RUN_DIR")
    with pytest.raises(RuntimeError):
        plugin.intent_path()


def test_plugin_contract_shape():
    # brain-serve's loader instantiates Policy() with no arguments and calls act(obs) -> n torques
    assert hasattr(plugin, "Policy") and callable(getattr(plugin.Policy, "act"))
    assert json.dumps(plugin.Policy.label) and plugin.Policy.scripted is False
