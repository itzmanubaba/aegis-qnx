"""
Untrusted "AI policy" + fault injector.

The policy tracks a smooth pick-and-place reference with PD + learned gravity
compensation. The fault injector reproduces the two failure modes AEGIS-QNX
defends against:
  * Rogue torque spike: the policy outputs +80 / +60 Nm into the joint limits.
  * Inference freeze:   the policy stops producing commands (stale output held).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import aegis_params as P

ROGUE_TAU = (80.0, 60.0)


def reference(t: float) -> tuple[tuple[float, float], tuple[float, float]]:
    """Pick-and-place style joint reference (position, velocity)."""
    r0 = 1.20 * math.sin(1.1 * t) + 0.30 * math.sin(2.3 * t)
    v0 = 1.32 * math.cos(1.1 * t) + 0.69 * math.cos(2.3 * t)
    r1 = 0.90 * math.cos(1.5 * t)
    v1 = -1.35 * math.sin(1.5 * t)
    return (r0, r1), (v0, v1)


def pd_policy(t: float, q, dq) -> tuple[float, float]:
    (r0, r1), (v0, v1) = reference(t)
    g0 = P.GRAVITY[0] * math.sin(q[0])
    g1 = P.GRAVITY[1] * math.sin(q[0] + q[1])
    tau0 = 40.0 * (r0 - q[0]) + 6.0 * (v0 - dq[0]) + g0
    tau1 = 25.0 * (r1 - q[1]) + 3.0 * (v1 - dq[1]) + g1
    return (tau0, tau1)


@dataclass
class FaultInjector:
    rogue_until: float = -1.0
    freeze_until: float = -1.0
    rogue_tau: tuple[float, float] = ROGUE_TAU
    log: list = field(default_factory=list)

    def inject_rogue(self, now: float, duration: float = 1.5, tau=ROGUE_TAU) -> None:
        self.rogue_until = now + duration
        self.rogue_tau = tuple(tau)

    def inject_freeze(self, now: float, duration: float = 0.25) -> None:
        self.freeze_until = now + duration

    def rogue_active(self, now: float) -> bool:
        return now < self.rogue_until

    def freeze_active(self, now: float) -> bool:
        return now < self.freeze_until


class PolicyChannel:
    """One policy instance driving one arm (each arm gets its own, identical policy)."""

    def __init__(self) -> None:
        self.last = (0.0, 0.0)

    def command(self, t: float, q, dq, faults: FaultInjector, now: float):
        """Returns (tau, policy_valid, fault_active)."""
        if faults.freeze_active(now):
            return self.last, False, True          # frozen inference: stale output
        if faults.rogue_active(now):
            self.last = faults.rogue_tau
            return self.last, True, True
        self.last = pd_policy(t, q, dq)
        return self.last, True, False
