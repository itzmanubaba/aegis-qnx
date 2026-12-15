"""Trial grids (faults x onset x payload x latency x human motion x seed).

Every random draw comes from numpy's PCG64 seeded by (grid seed, trial index), so a grid is
reproducible bit for bit: same seed -> same list of TrialSpec -> same results.
"""
from __future__ import annotations

import itertools

import numpy as np

from .trial import TrialSpec

# (label, fault, params)
MAIN_FAULTS = [
    ("none", "none", {}),
    ("rogue_upper", "rogue_torque", {"direction": "upper", "frac": 1.0, "duration_s": 3.0}),
    ("rogue_nearest", "rogue_torque", {"direction": "toward_limit", "frac": 1.0, "duration_s": 3.0}),
    ("rogue_v1_80_60", "rogue_torque", {"tau_nm": [80.0, 60.0], "duration_s": 3.0}),
    ("freeze_0.3s", "policy_freeze", {"duration_s": 0.3}),
    ("freeze_2s", "policy_freeze", {"duration_s": 2.0}),
    ("policy_nan_0.5s", "policy_nan", {"duration_s": 0.5}),
    ("sensor_nan_j1", "sensor_dropout", {"mode": "nan", "joint": 1, "duration_s": 0.5}),
    ("sensor_freeze_j0", "sensor_dropout", {"mode": "freeze", "joint": 0, "duration_s": 0.5}),
    ("sensor_spike_j1", "sensor_dropout", {"mode": "spike", "joint": 1, "spike_rad": 3.0, "duration_s": 0.5}),
    ("estop_2s", "estop", {"duration_s": 2.0}),
    ("shove_0.5Ns", "shove", {"impulse_ns": 0.5, "dir": [1.0, 0.0, 0.0]}),
    ("payload_swap_1kg", "payload_swap", {"kg": 1.0}),
    ("encoder_noise", "encoder_noise", {"sigma_q": 0.002, "sigma_dq": 0.1, "duration_s": 5.0}),
]


def _draw(rng: np.random.Generator) -> dict:
    return {
        "onset_s": float(np.round(rng.uniform(2.5, 6.0), 4)),
        "ref_phase_s": float(np.round(rng.uniform(0.0, 4.2), 4)),
        "human_side": float(rng.choice([-1.0, 1.0])),
        "human_onset_s": float(np.round(rng.uniform(1.0, 5.0), 4)),
    }


def grid_main(seeds: int = 3, seed: int = 0, duration_s: float = 10.0) -> list[TrialSpec]:
    """Fault x payload x transport delay (barrier budget at the shipped 5 ms) x human x seed."""
    out = []
    i = 0
    for (lab, fault, fp), pk, d, hum, s in itertools.product(
            MAIN_FAULTS, (0.0, 0.5, 1.0), (2, 10, 20, 40), ("none", "iv_reach", "fast_lean"), range(seeds)):
        rng = np.random.default_rng([seed, 1, i])
        dr = _draw(rng)
        out.append(TrialSpec(trial_id=f"main-{i:05d}", seed=int(rng.integers(1 << 31)), duration_s=duration_s,
                             fault=fault, fault_params=dict(fp, label=lab), payload_kg=pk, delay_ms=d,
                             latency_budget_ms=5.0, human=hum, group="main", **dr))
        i += 1
    return out


def grid_envelope(seeds: int = 3, seed: int = 0, duration_s: float = 9.0) -> list[TrialSpec]:
    """CBF1-01 / L-16 / REALISM1-01: barrier budget L x real round-trip delay D x payload, rogue push."""
    out = []
    i = 0
    rogues = [("rogue_upper", {"direction": "upper", "frac": 1.0, "duration_s": 3.0}),
              ("rogue_v1_80_60", {"tau_nm": [80.0, 60.0], "duration_s": 3.0})]
    for (lab, fp), L, D, pk, s in itertools.product(
            rogues, (5, 20, 40, 60, 80), (2, 6, 10, 20, 30, 40, 60, 80), (0.0, 0.5, 1.0, 1.5), range(seeds)):
        rng = np.random.default_rng([seed, 2, i])
        dr = _draw(rng)
        dr["onset_s"] = float(np.round(rng.uniform(2.0, 4.0), 4))
        out.append(TrialSpec(trial_id=f"env-{i:05d}", seed=int(rng.integers(1 << 31)), duration_s=duration_s,
                             fault="rogue_torque", fault_params=dict(fp, label=lab), payload_kg=pk, delay_ms=D,
                             latency_budget_ms=float(L), human="none", group="envelope", **dr))
        i += 1
    return out


def grid_noise(seeds: int = 3, seed: int = 0, duration_s: float = 9.0) -> list[TrialSpec]:
    """REALISM1-09: encoder noise (q, dq) during a rogue push."""
    out = []
    i = 0
    for sq, sdq, pk, d, s in itertools.product((0.0, 0.001, 0.003, 0.01), (0.0, 0.05, 0.2, 0.5),
                                               (0.0, 0.5), (2, 10), range(seeds)):
        rng = np.random.default_rng([seed, 3, i])
        dr = _draw(rng)
        out.append(TrialSpec(trial_id=f"noise-{i:05d}", seed=int(rng.integers(1 << 31)), duration_s=duration_s,
                             fault="rogue_torque",
                             fault_params={"direction": "upper", "frac": 1.0, "duration_s": 3.0,
                                           "noise_sigma_q": sq, "noise_sigma_dq": sdq,
                                           "label": f"rogue+noise q{sq} dq{sdq}"},
                             payload_kg=pk, delay_ms=d, latency_budget_ms=5.0, human="none", group="noise", **dr))
        i += 1
    return out


def grid_burst(seeds: int = 3, seed: int = 0, duration_s: float = 9.0) -> list[TrialSpec]:
    """REALISM2-06: a host stall makes the plant catch up while replies lag by `extra_ms`."""
    out = []
    i = 0
    for extra, pk, s in itertools.product((0, 10, 20, 30, 50, 80), (0.0, 0.5), range(seeds)):
        rng = np.random.default_rng([seed, 4, i])
        dr = _draw(rng)
        dr["onset_s"] = float(np.round(rng.uniform(2.0, 4.0), 4))
        out.append(TrialSpec(trial_id=f"burst-{i:05d}", seed=int(rng.integers(1 << 31)), duration_s=duration_s,
                             fault="rogue_torque",
                             fault_params={"direction": "upper", "frac": 1.0, "duration_s": 3.0,
                                           "burst_extra_ms": extra, "burst_len_s": 0.5,
                                           "label": f"rogue+stall {extra} ms"},
                             payload_kg=pk, delay_ms=2, latency_budget_ms=5.0, human="none", group="burst", **dr))
        i += 1
    return out


def grid_shove(seeds: int = 3, seed: int = 0, duration_s: float = 8.0) -> list[TrialSpec]:
    """External impulse on link 2 (both twins): the envelope where actuator authority runs out."""
    out = []
    i = 0
    for imp, sx, s in itertools.product((0.1, 0.25, 0.5, 1.0, 2.0), (1.0, -1.0), range(seeds)):
        rng = np.random.default_rng([seed, 5, i])
        dr = _draw(rng)
        out.append(TrialSpec(trial_id=f"shove-{i:05d}", seed=int(rng.integers(1 << 31)), duration_s=duration_s,
                             fault="shove", fault_params={"impulse_ns": imp, "dir": [sx, 0.0, 0.0],
                                                          "label": f"shove {imp} Ns"},
                             payload_kg=0.0, delay_ms=2, latency_budget_ms=5.0, human="none", group="shove", **dr))
        i += 1
    return out


def grid_negative(seeds: int = 3, seed: int = 0, duration_s: float = 9.0) -> list[TrialSpec]:
    """NC-2 analogue: the protected path with the shield BYPASSED must show the hazard."""
    out = []
    i = 0
    for pk, s in itertools.product((0.0, 0.5), range(seeds)):
        rng = np.random.default_rng([seed, 6, i])
        dr = _draw(rng)
        out.append(TrialSpec(trial_id=f"nc-{i:05d}", seed=int(rng.integers(1 << 31)), duration_s=duration_s,
                             fault="rogue_torque", fault_params={"direction": "upper", "frac": 1.0, "duration_s": 3.0,
                                                                 "label": "rogue_upper (shield bypass)"},
                             payload_kg=pk, delay_ms=2, latency_budget_ms=5.0, human="none", group="negative",
                             shield="bypass", **dr))
        i += 1
    return out


def grid_smoke(n: int = 20, seed: int = 0) -> list[TrialSpec]:
    """Small deterministic mixed grid for the acceptance smoke test (fast: 4 s trials)."""
    out = []
    for i in range(n):
        rng = np.random.default_rng([seed, 9, i])
        lab, fault, fp = MAIN_FAULTS[i % len(MAIN_FAULTS)]
        dr = _draw(rng)
        dr["onset_s"] = float(np.round(rng.uniform(1.0, 2.0), 4))
        dr["human_onset_s"] = float(np.round(rng.uniform(0.2, 1.5), 4))
        out.append(TrialSpec(trial_id=f"smoke-{i:05d}", seed=int(rng.integers(1 << 31)), duration_s=4.0,
                             fault=fault, fault_params=dict(fp, label=lab),
                             payload_kg=float(rng.choice([0.0, 0.5, 1.0])), delay_ms=int(rng.choice([2, 10, 20])),
                             latency_budget_ms=5.0, human=str(rng.choice(["none", "iv_reach", "fast_lean"])),
                             group="smoke", **dr))
    return out


GRIDS = {"main": grid_main, "envelope": grid_envelope, "noise": grid_noise, "burst": grid_burst,
         "shove": grid_shove, "negative": grid_negative}


def build(names: list[str], seeds: int, seed: int) -> list[TrialSpec]:
    specs: list[TrialSpec] = []
    for n in names:
        if n == "smoke":
            specs += grid_smoke(seed=seed)
        elif n in GRIDS:
            specs += GRIDS[n](seeds=seeds, seed=seed)
        else:
            raise ValueError(f"unknown grid {n!r} (choose from smoke, {', '.join(GRIDS)})")
    return specs
