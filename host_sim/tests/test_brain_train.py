"""brain-train: CPU-only checks (numpy + MuJoCo; no torch).  Run in the main venv."""
import numpy as np
import pytest

from brain.train import arch as A
from brain.train import gen3_env as E


def test_arch_string_parsing():
    assert A.parse("mlp:40-256-256-7:elu") == ([40, 256, 256, 7], "elu")
    for bad in ("cnn:40-7:relu", "mlp:40:relu", "mlp:40-7:gelu", "mlp:40-0-7:relu"):
        with pytest.raises(ValueError):
            A.parse(bad)


@pytest.mark.parametrize("act", A.ACTS)
def test_numpy_input_grad_matches_finite_differences(act):
    rng = np.random.default_rng(0)
    layers = [(rng.normal(size=(16, 5)), rng.normal(size=16)), (rng.normal(size=(3, 16)), rng.normal(size=3))]
    x = rng.normal(size=5)
    g = rng.normal(size=3)
    grad = A.numpy_input_grad(layers, act, x, g)
    fd = np.zeros(5)
    for i in range(5):
        e = np.zeros(5)
        e[i] = 1e-6
        fd[i] = (g @ A.numpy_forward(layers, act, x + e) - g @ A.numpy_forward(layers, act, x - e)) / 2e-6
    np.testing.assert_allclose(grad, fd, rtol=1e-4, atol=1e-6)


def test_gen3_is_a_torque_variant_with_contract_limits():
    m = E.load().model
    assert m.nu == 7 and m.nq == 7
    for j in range(7):
        assert m.actuator_gaintype[j] == 0 and m.actuator_gainprm[j, 0] == 1.0   # fixed gain 1
        assert m.actuator_biastype[j] == 0                                       # no bias: not a servo
        assert m.actuator_ctrllimited[j]
        np.testing.assert_allclose(m.actuator_ctrlrange[j], [-E.TAU_MAX[j], E.TAU_MAX[j]])
        np.testing.assert_allclose(m.jnt_range[j], [-E.Q_HARD[j], E.Q_HARD[j]])


def test_observation_layout_is_aegis_obs_v1():
    s = E.Sim()
    q, dq, *_ = s.ref.at(5.5)       # first window, in contact
    s.reset(q, dq, 5.5)
    o = s.obs()
    assert o.shape == (4 * 7 + 12,) and o.dtype == np.float32
    np.testing.assert_allclose(o[:7], q, atol=1e-6)
    np.testing.assert_allclose(o[14:21], q, atol=1e-6)
    assert o[4 * 7 + 7] == E.F_TARGET
    assert o[-4:].tolist() == [1, 0, 0, 0]


def test_reference_keyframes_are_reachable_and_inside_software_limits():
    s = E.Sim()
    err = [np.linalg.norm(s.kin.fk(q)[0] - s.ref.tip_w[k]) for k, q in enumerate(s.ref.q_knots)]
    assert max(err) < 0.006
    assert np.all(s.ref.q_knots <= E.Q_MAX - E.DELTA) and np.all(s.ref.q_knots >= E.Q_MIN + E.DELTA)


def test_shield_clamps_toward_limit_and_never_returns_nonfinite():
    s = E.Sim()
    q = np.array(s.ref.q_knots[3])
    q[1] = E.Q_MAX[1] - E.DELTA - 0.01
    dq = np.zeros(7)
    dq[1] = 1.0
    M, b, g = s.kin.dynamics(q, dq)
    tau_push = b.copy()
    tau_push[1] = E.TAU_MAX[1]
    tau, clamped, _ = E.joint_box_shield(tau_push, q, dq, M, b, s.sp)
    ddq = np.linalg.solve(M, tau - b)
    assert clamped[1] and ddq[1] < 0                     # decelerates the joint heading into its limit
    tau_nan, cl, inf = E.joint_box_shield(np.full(7, np.nan), q, dq, M, b, s.sp)
    assert np.all(np.isfinite(tau_nan)) and inf


def test_expert_tracks_nominal_cycle_without_shield_interventions():
    s = E.Sim()
    q, dq, *_ = s.ref.at(0.0)
    s.reset(q, dq, 0.0)
    n_int, errs = 0, []
    for _ in range(3000):                                  # 6 s: transit + approach + start of the sweep
        tau, M, b, _ = s.expert()
        _, cl, _ = E.joint_box_shield(tau, s.q, s.dq, M, b, s.sp)
        n_int += cl.any()
        errs.append(np.linalg.norm(s.obs()[28:31]))
        s.step(tau)
    assert n_int == 0
    assert np.sqrt(np.mean(np.square(errs))) < 0.02
