import math

import pytest

import aegis_params as P
import aegis_proto as proto
from bridge import PlantBridge
from plant import HARD_STOP_EXTRA, RK4Arm, make_arm
from policy import FaultInjector, PolicyChannel, pd_policy, reference


def test_rk4_pendulum_conserves_energy_without_damping(monkeypatch):
    monkeypatch.setattr(P, "DAMPING", (0.0, 0.0))
    arm = RK4Arm()
    arm.reset((1.0, 0.0), (0.0, 0.0))
    e0 = 0.5 * P.INERTIA[0] * arm.dq[0] ** 2 - P.GRAVITY[0] * math.cos(arm.q[0])
    for _ in range(2000):
        arm.step((0.0, 0.0), 0.002)
    e1 = 0.5 * P.INERTIA[0] * arm.dq[0] ** 2 - P.GRAVITY[0] * math.cos(arm.q[0])
    assert abs(e1 - e0) < 1e-4


def test_unprotected_arm_hits_hard_stop_under_rogue_torque():
    arm = RK4Arm(hard_stops=True)
    arm.reset((0.0, 0.0))
    violated = False
    for _ in range(1000):
        arm.step((80.0, 60.0), 0.002)
        violated |= arm.violated()
        assert arm.q[0] <= P.Q_MAX[0] + HARD_STOP_EXTRA + 1e-9
    assert violated and arm.crashes >= 1


def test_policy_tracks_reference_nominally():
    arm = RK4Arm()
    (r0, r1), _ = reference(0.0)
    arm.reset((r0, r1))
    worst = 0.0
    for n in range(3000):
        t = n * 0.002
        arm.step(pd_policy(t, arm.q, arm.dq), 0.002)
        (r0, r1), _ = reference(t + 0.002)
        worst = max(worst, abs(arm.q[0] - r0), abs(arm.q[1] - r1))
    assert worst < 0.15
    assert not arm.violated()


def test_fault_injector_semantics():
    f = FaultInjector()
    ch = PolicyChannel()
    tau, valid, fault = ch.command(0.0, (0, 0), (0, 0), f, 0.0)
    assert valid and not fault
    f.inject_rogue(1.0, 0.5)
    tau, valid, fault = ch.command(1.1, (0, 0), (0, 0), f, 1.1)
    assert tau == (80.0, 60.0) and valid and fault
    f.inject_freeze(2.0, 0.25)
    held, valid, fault = ch.command(2.1, (0, 0), (0, 0), f, 2.1)
    assert held == tau and not valid and fault          # stale output, flagged invalid
    _, valid, fault = ch.command(2.3, (0, 0), (0, 0), f, 2.3)
    assert valid and not fault


def test_bridge_without_target_uses_drive_brake_and_stays_safe():
    b = PlantBridge(port=5599)                          # nothing listens here
    b.inject_rogue(0.5)
    for _ in range(500):
        b.step()
    m = b.metrics()
    assert m["replies"] == 0 and m["drive_fallback_ticks"] == 0   # never had a link: not a fallback
    assert m["raw_violation_steps"] > 0                            # baseline arm still crashes


def test_mujoco_backend_matches_model_on_joint1():
    import mujoco

    arm = make_arm("mujoco")
    assert arm.name == "mujoco"
    for q in [(0.3, 0.2), (1.2, -0.7), (-1.0, 1.4)]:
        arm.reset(q)
        mujoco.mj_forward(arm.model, arm.data)
        g1 = P.GRAVITY[1] * math.sin(q[0] + q[1])
        # capsule geoms carry 1e-4 kg each: agreement to ~0.02 % of the gravity amplitude
        assert abs(arm.data.qfrc_bias[1] - g1) < 1e-3


def test_make_arm_mujoco_does_not_silently_fallback(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def no_mujoco(name, *args, **kwargs):
        if name == "mujoco":
            raise ImportError("simulated missing mujoco")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_mujoco)
    with pytest.raises(RuntimeError, match="MuJoCo"):
        make_arm("mujoco")


TARGET = ("127.0.0.1", 5599)


class _ReplySock:
    """Stands in for the UDP socket: queued (datagram, source) pairs, sends discarded."""

    def __init__(self) -> None:
        self.queue: list[tuple[bytes, tuple]] = []

    def push(self, data: bytes, src=TARGET) -> None:
        self.queue.append((data, src))

    def recvfrom(self, _n: int):
        if self.queue:
            return self.queue.pop(0)
        raise BlockingIOError

    def sendto(self, *_args) -> None:
        pass


def _reply(seq: int) -> bytes:
    return proto.pack_cmd_for_test(0, seq, 1, (0.0, 0.0), (0.1, 0.1), 1, 0, 0)


def test_rehoming_never_rewinds_the_link_sequence():
    """A reply still in flight from before "Re-home both arms" must not shadow the fresh ones."""
    b = PlantBridge(port=5599)
    for _ in range(300):
        b.step()
    seq_before = b.seq
    b.sock = _ReplySock()
    b.reset()
    b.sock.push(_reply(seq_before))                  # in flight across the reset
    b.step()
    b.sock.push(_reply(b.seq + 1))                   # QNX echoes the next packet's seq
    b.step()
    assert b.reply.seq == b.seq, "fresh replies after a re-home were dropped as stale"


def _bridge_with_fake_sock(steps: int = 50) -> PlantBridge:
    b = PlantBridge(port=5599)
    b.sock = _ReplySock()
    for _ in range(steps):
        b.step()
    return b


def test_forged_future_seq_cannot_lock_out_genuine_replies():
    """NET1-01: one reply with seq=2^64-1 used to block every genuine reply forever."""
    b = _bridge_with_fake_sock()
    b.sock.push(_reply(2 ** 64 - 1))
    b.step()
    assert b.metrics()["reply_rejects"]["seq_future"] == 1
    for _ in range(5):
        b.sock.push(_reply(b.seq + 1))
        b.step()
    assert b.reply.seq == b.seq and b.metrics()["replies"] == 5


def test_replies_from_another_source_are_rejected():
    """L-07: a datagram from any address other than the target's is never applied."""
    b = _bridge_with_fake_sock()
    b.sock.push(_reply(b.seq + 1), src=("127.0.0.1", 40000))
    b.step()
    m = b.metrics()
    assert b.reply is None and m["reply_rejects"]["source"] == 1 and m["replies"] == 0


def test_resent_reply_does_not_refresh_the_link():
    """NET2-03: a duplicate of the last genuine reply is stale; the drive falls back after 50 ms."""
    b = _bridge_with_fake_sock()
    b.sock.push(_reply(b.seq + 1))
    b.step()
    old = _reply(b.reply.seq)
    import time as _t
    t0 = _t.perf_counter()
    while _t.perf_counter() - t0 < 0.08:
        b.sock.push(old)
        b.step()
        _t.sleep(0.002)
    m = b.metrics()
    assert m["reply_rejects"]["seq_stale"] > 0 and m["drive_fallback_ticks"] > 0


def test_reply_for_a_too_old_seq_is_rejected():
    b = _bridge_with_fake_sock(steps=100)
    b.sock.push(_reply(b.seq + 1 - 60))             # answers a state 60 packets (120 ms) old
    b.step()
    assert b.metrics()["reply_rejects"]["seq_old"] == 1 and b.reply is None


def test_drive_refuses_nonfinite_and_saturates_huge_torque():
    """NET3-02: the simulated drive has its own bounds, like a real servo drive."""
    b = _bridge_with_fake_sock()
    nan = proto.pack_cmd_for_test(1, b.seq + 1, 1, (float("nan"), 0.0), (0.1, 0.1), 1, 0, 0)
    b.sock.push(nan)
    b.step()
    assert b.metrics()["reply_rejects"]["nonfinite"] == 1 and b.reply is None
    huge = proto.pack_cmd_for_test(1, b.seq + 1, 1, (1e9, -1e9), (0.1, 0.1), 1, 0, 0)
    b.sock.push(huge)
    b.step()
    assert b.tau_apply == (P.TAU_MAX[0], -P.TAU_MAX[1])
    assert b.metrics()["drive_saturated_ticks"] == 1
    assert all(math.isfinite(x) for x in b.qnx_arm.q)


def test_junk_flood_is_bounded_per_step():
    """NET2-01: a flood is read at most MAX_DRAIN datagrams per step, so the step always returns."""
    import bridge as br
    b = _bridge_with_fake_sock()
    for _ in range(1000):
        b.sock.push(b"\0" * 56)
    b.step()
    assert len(b.sock.queue) == 1000 - br.MAX_DRAIN
    assert b.metrics()["reply_rejects"]["crc"] == br.MAX_DRAIN


def test_corrupt_requests_set_rather_than_accumulate():
    """WEB2-02: 600 requests of 100 used to queue 120 s of bad packets."""
    b = PlantBridge(port=5599)
    for _ in range(600):
        b.inject_corrupt(100)
    assert b.corrupt_pending == 100


def test_unprotected_arm_is_saturated_at_drive_rating_and_still_violates():
    """REALISM1-02: the baseline arm gets at most TAU_MAX, and the hazard is still real."""
    b = PlantBridge(port=5599)
    b.inject_rogue(2.0)
    peak = 0.0
    for _ in range(1000):
        b.step()
        peak = max(peak, abs(b.tau_raw_applied[0]), abs(b.tau_raw_applied[1]))
    m = b.metrics()
    assert peak <= max(P.TAU_MAX) + 1e-9
    assert m["raw_violation_steps"] > 0


def test_mujoco_actuators_are_limited_to_rating():
    arm = make_arm("mujoco")
    assert list(arm.model.actuator_ctrllimited) == [1, 1]
    assert [tuple(r) for r in arm.model.actuator_ctrlrange] == [(-P.TAU_MAX[0], P.TAU_MAX[0]),
                                                               (-P.TAU_MAX[1], P.TAU_MAX[1])]


def test_phase_reference_governor_bounds_post_hold_torque():
    """AI2-01: after a 2 s hold the clock-indexed reference makes PD command > TAU_MAX;
    the governed phase reference keeps the first post-hold command small."""
    from policy import PhaseReference
    q_hold, dq = reference(10.0)[0], (0.0, 0.0)

    def pd(ref, q):
        (r0, r1), (v0, v1) = ref
        return (40 * (r0 - q[0]) + 6 * v0, 25 * (r1 - q[1]) + 3 * v1)

    clock = pd(reference(12.0), q_hold)                     # clock kept running through the hold
    gov = PhaseReference()
    gov.phase = 10.0
    for _ in range(1000):                                   # 2 s hold: phase frozen
        gov.update(0.002, advance=False)
    gov.update(0.002, advance=True)
    governed = pd(gov.sample(), q_hold)
    assert max(abs(clock[0]), abs(clock[1])) > P.TAU_MAX[0]
    assert max(abs(governed[0]), abs(governed[1])) < 2.0


def test_bridge_metrics_report_tracking_and_intervention():
    b = PlantBridge(port=5599)
    for _ in range(200):
        b.step()
    m = b.metrics()
    for key in ("tracking_rmse_rad", "intervention_fraction", "reply_ratio", "max_tau_step", "skipped_steps"):
        assert key in m, key
    assert m["reply_ratio"] == 0.0
