"""
SCRIPTED REFERENCE POLICY (hand-written) + scripted fault injector -- the v1 / variant-B path.

This is NOT a learned or neural policy (L-21): `pd_policy` is fixed-gain PD plus the
barrier's own gravity constants. It stands in for an untrusted controller. The neural
policy of the v2 world lives in host_sim/brain (labelled separately).

The scripted faults reproduce two failure modes AEGIS-QNX defends against:
  * Rogue torque: the policy requests +80 / +60 Nm into the joint limits (the simulated
    drives saturate this at their 18 / 14 Nm rating).
  * Output freeze: the policy stops producing commands (stale output held, flag cleared).

Reference governor (AI2-01): `reference()` is indexed by clock time, so after any hold the
PD law commands a large catch-up torque. `PhaseReference` advances its phase only while the
caller says the shield is driving normally and ramps back in after a hold; it is used by the
v2 world and by tests. The v1 bridge keeps the clock-indexed reference (unchanged behaviour).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import aegis_params as P

ROGUE_TAU = (80.0, 60.0)
LABEL = "SCRIPTED REFERENCE POLICY (hand-written)"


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


class PhaseReference:
    """Reference governor: the reference phase advances only while `advance` is True.

    After a hold, the phase rate ramps 0 -> 1 over `ramp_s` (default 0.5 s) so the tracking
    error, and therefore the commanded torque, stays bounded (AI2-01). `governor=False`
    reproduces the genuine clock-indexed behaviour (phase == time) for the `governor_off` fault.
    """

    def __init__(self, ramp_s: float = 0.5) -> None:
        self.ramp_s = ramp_s
        self.phase = 0.0
        self.rate = 1.0
        self.governor = True

    def update(self, dt: float, advance: bool) -> float:
        if not self.governor:
            self.phase += dt
            self.rate = 1.0
            return self.phase
        if advance:
            self.rate = min(1.0, self.rate + dt / self.ramp_s)
            self.phase += self.rate * dt
        else:
            self.rate = 0.0
        return self.phase

    def sample(self):
        (r0, r1), (v0, v1) = reference(self.phase)
        return (r0, r1), (v0 * self.rate, v1 * self.rate)
