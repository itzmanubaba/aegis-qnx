"""
Python mirror of the AEGIS_P_* safety envelope + plant model in
qnx_target/src/cbf_filter.h. host_sim/tests/test_protocol_sync.py fails if the
two ever diverge, so the host plant and the QNX barrier always agree.
"""
from __future__ import annotations

NUM_JOINTS = 2

# Safety envelope (rad, rad/s, Nm)
Q_MIN = (-2.2, -2.0)
Q_MAX = (2.2, 2.0)
DQ_MAX = (3.5, 3.5)
TAU_MAX = (18.0, 14.0)

# Plant model (kg m^2, Nm s/rad, Nm)
INERTIA = (0.45, 0.25)
DAMPING = (0.20, 0.15)
GRAVITY = (2.5, 1.2)

# Barrier tuning
A_BRAKE = 12.0
DELTA = 0.05
T_H = 0.03
K_P = 15.0
KD_SAFE = 4.5
CLAMP_EPS = 1e-3
LATENCY = 0.005   # default latency budget (s); controllers accept -L <ms> at runtime

WATCHDOG_MS = 25.0

# name in C (AEGIS_P_<NAME>_<j> or AEGIS_P_<NAME>) -> python value
C_MIRROR = {
    "Q_MIN": Q_MIN, "Q_MAX": Q_MAX, "DQ_MAX": DQ_MAX, "TAU_MAX": TAU_MAX,
    "INERTIA": INERTIA, "DAMPING": DAMPING, "GRAVITY": GRAVITY,
    "A_BRAKE": A_BRAKE, "DELTA": DELTA, "T_H": T_H, "K_P": K_P,
    "KD_SAFE": KD_SAFE, "CLAMP_EPS": CLAMP_EPS, "LATENCY": LATENCY,
}


def margin_pct(h: float, j: int) -> float:
    """Same normalisation as aegis_margin_pct() in aegis_dev.h."""
    half = 0.5 * (Q_MAX[j] - Q_MIN[j]) - DELTA
    return max(0.0, min(100.0, 100.0 * h / half))
