"""Campaign (fast mode) acceptance tests: world sync, real C step, determinism, negative control, stats."""
from __future__ import annotations

import json
import math

import numpy as np
import pytest

mujoco = pytest.importorskip("mujoco")

from campaign import core, grid, stats  # noqa: E402
from campaign.trial import TrialSpec, run_trial  # noqa: E402
from campaign.world2d import Twins  # noqa: E402


def test_world_matches_v1_plant_dynamics():
    """The campaign twins use the v1 plant's link masses: same mass matrix and bias forces."""
    from plant import MuJoCoArm
    ref = MuJoCoArm()
    tw = Twins(0.0)
    rng = np.random.default_rng(1)
    for _ in range(20):
        q = rng.uniform(-1.5, 1.5, 2)
        dq = rng.uniform(-2, 2, 2)
        tw.reset(q, dq)
        ref.data.qpos[:] = q
        ref.data.qvel[:] = dq
        mujoco.mj_forward(ref.model, ref.data)
        d = tw.data["P"]
        M1 = np.zeros((2, 2))
        M2 = np.zeros((2, 2))
        mujoco.mj_fullM(tw.model, M1, d.qM) if hasattr(d, "qM") else mujoco.mj_fullM(tw.model, d, M1)
        mujoco.mj_fullM(ref.model, M2, ref.data.qM) if hasattr(ref.data, "qM") else \
            mujoco.mj_fullM(ref.model, ref.data, M2)
        assert np.allclose(M1, M2, atol=1e-8)          # 1e-9 kg placeholder payload body
        assert np.allclose(d.qfrc_bias, ref.data.qfrc_bias, atol=1e-7)


def test_core_is_the_shipped_step():
    c = core.Controller(latency_s=0.005)
    try:
        assert c.feasible
        c.feed(1, (2.1, 1.9), (2.0, 2.0), (80.0, 60.0), True, 1_000_000)
        o = c.step(1_000_000)
        assert o.state_name == "CBF_CLAMPED"
        assert o.tau_safe[0] < 80.0 and o.tau_safe[1] < 60.0
        o = c.step(1_000_000 + c.watchdog_ns + 2_000_000)      # no packet for > 25 ms
        assert o.state_name == "WATCHDOG"
    finally:
        c.close()


def _strip(r):
    return json.dumps(r, sort_keys=True, allow_nan=False)


def test_smoke_20_trials_deterministic_per_seed():
    specs = grid.grid_smoke(n=20, seed=7)
    assert len(specs) == 20
    a = [run_trial(s) for s in specs]
    b = [run_trial(TrialSpec.from_json(s.to_json())) for s in grid.grid_smoke(n=20, seed=7)]
    assert [_strip(x) for x in a] == [_strip(x) for x in b]
    c = grid.grid_smoke(n=20, seed=8)
    assert [s.to_json() for s in c] != [s.to_json() for s in specs]


def test_negative_controls_show_the_hazard():
    s = TrialSpec(trial_id="nc", fault="rogue_torque", fault_params={"direction": "upper"}, duration_s=6.0,
                  onset_s=2.0)
    on = run_trial(s)
    assert on["U"]["violation_steps"] > 0          # unprotected twin crosses
    assert on["P"]["violation_steps"] == 0         # shipped L=5 ms, D=2 ms, no payload: protected holds
    byp = run_trial(s, shield_override="bypass")
    assert byp["P"]["violation_steps"] > 0         # NC-2: shield removed -> protected path crosses too
    assert byp["P"] == on["U"]                     # and is bit-identical to the unprotected twin


def test_wilson_and_quantiles():
    p, lo, hi = stats.wilson(0, 100)
    assert p == 0.0 and abs(lo) < 1e-12 and abs(hi - 0.03699) < 1e-4
    p, lo, hi = stats.wilson(5, 10)
    assert abs(lo - 0.2366) < 1e-3 and abs(hi - 0.7634) < 1e-3
    q = stats.quantiles([3.0, 1.0, 2.0, float("nan")])
    assert q["min"] == 1.0 and q["max"] == 3.0 and q["p50"] == 2.0 and q["n"] == 3
    assert stats.wilson(0, 0) == (None, None, None)


def test_results_are_strict_json():
    r = run_trial(TrialSpec(trial_id="nan", fault="policy_nan", duration_s=3.0, onset_s=1.0))
    txt = json.dumps(r, allow_nan=False)
    assert "NaN" not in txt and not any(isinstance(v, float) and not math.isfinite(v) for v in r["P"].values()
                                         if v is not None)


def test_fullstack_specs_deterministic_and_cover_all_scenarios():
    from campaign import fullstack
    a = fullstack.make_specs(16, 3, 8.0)
    assert a == fullstack.make_specs(16, 3, 8.0)
    assert {s["scenario"] for s in a} == set(fullstack.SCENARIOS)
    for s in a:
        assert all(0.0 < t < 8.0 for t, _, _ in s["actions"])
        assert [x[0] for x in s["actions"]] == sorted(x[0] for x in s["actions"])
