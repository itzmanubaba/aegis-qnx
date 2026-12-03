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


class _ReplySock:
    """Stands in for the UDP socket: queued QNX replies, sends discarded."""

    def __init__(self) -> None:
        self.queue: list[bytes] = []

    def recv(self, _n: int) -> bytes:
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
    b.sock.queue.append(_reply(seq_before))          # in flight across the reset
    b.step()
    b.sock.queue.append(_reply(b.seq + 1))           # QNX echoes the next packet's seq
    b.step()
    assert b.reply.seq == b.seq, "fresh replies after a re-home were dropped as stale"
