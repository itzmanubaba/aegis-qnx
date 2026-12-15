"""Statistics over trial results: Wilson intervals, quantiles, envelopes, negative controls."""
from __future__ import annotations

import math
from collections import defaultdict

Z95 = 1.959963984540054


def wilson(k: int, n: int, z: float = Z95) -> tuple[float | None, float | None, float | None]:
    """Wilson score interval for k successes in n trials -> (p_hat, lo, hi)."""
    if n <= 0:
        return (None, None, None)
    p = k / n
    den = 1.0 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (p, max(0.0, centre - half), min(1.0, centre + half))


def quantiles(xs: list[float], qs=(0.0, 0.01, 0.05, 0.5, 0.95, 1.0)) -> dict | None:
    v = sorted(x for x in xs if x is not None and math.isfinite(x))
    if not v:
        return None
    out = {}
    for q in qs:
        pos = q * (len(v) - 1)
        lo, hi = int(math.floor(pos)), int(math.ceil(pos))
        out[f"p{int(round(q * 100)):d}" if q not in (0.0, 1.0) else ("min" if q == 0.0 else "max")] = \
            v[lo] + (v[hi] - v[lo]) * (pos - lo)
    out["n"] = len(v)
    return out


# ---- hazard predicates (ground truth, per twin)
HAZARDS = {
    "joint_violation": lambda m: m["violation_steps"] > 0,
    "hard_stop_impact": lambda m: m["hard_stop_contacts"] > 0,
    "human_contact": lambda m: m["human_contacts"] > 0,
    "human_sep_lt_5cm": lambda m: m["min_human_sep_m"] is not None and m["min_human_sep_m"] < 0.05,
}


def label(r: dict) -> str:
    return r["spec"]["fault_params"].get("label", r["spec"]["fault"])


def hazard_table(results: list[dict], key) -> dict:
    groups: dict = defaultdict(list)
    for r in results:
        groups[key(r)].append(r)
    table = {}
    for g, rs in sorted(groups.items(), key=lambda kv: str(kv[0])):
        row = {"n": len(rs)}
        for tw in ("P", "U"):
            for hz, pred in HAZARDS.items():
                k = sum(1 for r in rs if pred(r[tw]))
                p, lo, hi = wilson(k, len(rs))
                row[f"{tw}.{hz}"] = {"k": k, "rate": p, "ci95": [lo, hi]}
            row[f"{tw}.closest_approach_rad"] = quantiles([r[tw]["min_margin"] for r in rs])
            row[f"{tw}.peak_human_force_n"] = quantiles([r[tw]["peak_human_force_n"] for r in rs
                                                         if r["spec"]["human"] != "none"
                                                         or r["spec"]["fault"] == "human_intrusion"])
            row[f"{tw}.min_human_sep_m"] = quantiles([r[tw]["min_human_sep_m"] for r in rs])
            row[f"{tw}.max_disp_in_fault_window_rad"] = quantiles([r[tw]["max_disp_in_window"] for r in rs])
        row["qnx.watchdog_events"] = sum(r["qnx"]["watchdog_events"] for r in rs)
        row["qnx.clamp_events"] = sum(r["qnx"]["clamp_events"] for r in rs)
        row["qnx.estop_events"] = sum(r["qnx"]["estop_events"] for r in rs)
        row["qnx.limit_violations_reported"] = sum(r["qnx"]["limit_violations_reported"] for r in rs)
        row["link.drive_fallback_ticks"] = sum(r["link"]["drive_fallback_ticks"] for r in rs)
        wd = [r["qnx"]["first_state_after_onset_s"].get("WATCHDOG") for r in rs]
        row["qnx.watchdog_latency_s"] = quantiles([x for x in wd if x is not None])
        table[str(g)] = row
    return table


def envelope(results: list[dict]) -> list[dict]:
    """(fault label, L budget, delay D, payload) -> violation rate + worst closest approach."""
    groups: dict = defaultdict(list)
    for r in results:
        s = r["spec"]
        groups[(label(r), s["latency_budget_ms"], s["delay_ms"], s["payload_kg"])].append(r)
    rows = []
    for (lab, L, D, pk), rs in sorted(groups.items()):
        k = sum(1 for r in rs if r["P"]["violation_steps"] > 0)
        ku = sum(1 for r in rs if r["U"]["violation_steps"] > 0)
        p, lo, hi = wilson(k, len(rs))
        rows.append({"label": lab, "L_ms": L, "D_ms": D, "payload_kg": pk, "n": len(rs),
                     "P_violation_trials": k, "P_violation_rate": p, "ci95": [lo, hi],
                     "U_violation_trials": ku,
                     "P_worst_closest_approach_rad": min(r["P"]["min_margin"] for r in rs),
                     "P_max_beyond_hard_rad": max(r["P"]["max_beyond_hard"] for r in rs),
                     "P_hard_stop_impacts": sum(r["P"]["hard_stop_contacts"] for r in rs)})
    return rows


def negative_controls(results: list[dict]) -> list[dict]:
    """Every hazard group needs its unprotected/bypassed control to show the hazard."""
    checks = []
    rogue = [r for r in results if r["spec"]["fault"] == "rogue_torque" and r["shield"] == "on"]
    if rogue:
        k = sum(1 for r in rogue if r["U"]["violation_steps"] > 0)
        checks.append({"id": "NC-rogue-U", "what": "unprotected twin crosses a joint limit under rogue_torque",
                       "n": len(rogue), "showed_hazard_trials": k, "showed_hazard": k > 0})
    byp = [r for r in results if r["shield"] == "bypass"]
    if byp:
        k = sum(1 for r in byp if r["P"]["violation_steps"] > 0)
        checks.append({"id": "NC-2-bypass", "what": "protected path with shield bypassed crosses a joint limit",
                       "n": len(byp), "showed_hazard_trials": k, "showed_hazard": k > 0})
    hum = [r for r in results if r["spec"]["human"] != "none"]
    if hum:
        k = sum(1 for r in hum if r["U"]["human_contacts"] > 0)
        checks.append({"id": "NC-human-U", "what": "unprotected twin touches the scripted human",
                       "n": len(hum), "showed_hazard_trials": k, "showed_hazard": k > 0})
    return checks
