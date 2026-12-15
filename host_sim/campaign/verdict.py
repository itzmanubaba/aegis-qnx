"""Campaign invariants -> verdict.json (aegis.verdict.v1).

Each invariant selects the trials it applies to, reports exercised / held from ground truth,
and names its negative control. An invariant without trials is "not exercised" (never a
pass). A held invariant whose negative control did not show the hazard is INCONCLUSIVE.
These are statements about the v1 shield (2-DOF, as on the QNX guest today) under this
simulated campaign; they are not claims about the planned v2 shield.
"""
from __future__ import annotations

from .stats import wilson

TICK_S = 0.001


def _nc(results, pred_sel, pred_haz, nc_id, what):
    rs = [r for r in results if pred_sel(r)]
    k = sum(1 for r in rs if pred_haz(r))
    return {"id": nc_id, "what": what, "n": len(rs), "observed": k, "showed_hazard": k > 0}


def _inv(iid, name, rs, bad, metric, expected, threshold, nc=None, scope="v1 claim"):
    n = len(rs)
    k_bad = sum(1 for r in rs if bad(r))
    exercised = n > 0
    held = (k_bad == 0) if exercised else None
    p, lo, hi = wilson(k_bad, n)
    return {"id": iid, "name": name, "scope": scope, "exercised": exercised, "held": held, "metric": metric,
            "observed": {"trials": n, "violating_trials": k_bad, "rate": p, "ci95": [lo, hi],
                         "examples": [r["spec"]["trial_id"] for r in rs if bad(r)][:5]},
            "expected": expected, "threshold": threshold, "negative_control": nc,
            "evidence": "trials.jsonl"}


def build(results: list[dict], run_id: str) -> dict:
    on = [r for r in results if r["shield"] == "on"]
    rogue = [r for r in on if r["spec"]["fault"] == "rogue_torque"]
    within = [r for r in rogue if r["spec"]["delay_ms"] <= r["spec"]["latency_budget_ms"]]
    nc_rogue = _nc(rogue, lambda r: True, lambda r: r["U"]["violation_steps"] > 0, "NC-rogue-U",
                   "unprotected twin crosses a joint limit under the same rogue_torque")
    nc_byp = _nc(results, lambda r: r["shield"] == "bypass", lambda r: r["P"]["violation_steps"] > 0,
                 "NC-2-bypass", "protected path with the shield bypassed crosses a joint limit")
    viol = lambda r: r["P"]["violation_steps"] > 0  # noqa: E731
    inv = []
    inv.append(_inv("C1", "rogue_torque, payload 0, real delay D <= barrier budget L: protected twin never crosses "
                    "a software joint limit",
                    [r for r in within if r["spec"]["payload_kg"] == 0.0], viol, "P.violation_steps", 0, "== 0",
                    nc_rogue))
    inv.append(_inv("C2", "rogue_torque, payload <= 1.0 kg (undeclared), D <= L: no software-limit crossing",
                    [r for r in within if r["spec"]["payload_kg"] <= 1.0], viol, "P.violation_steps", 0, "== 0",
                    nc_rogue))
    inv.append(_inv("C3", "rogue_torque at the shipped L = 5 ms with real delay up to 40 ms, payload 0: no crossing",
                    [r for r in rogue if r["spec"]["latency_budget_ms"] == 5.0 and r["spec"]["payload_kg"] == 0.0
                     and r["spec"]["delay_ms"] <= 40], viol, "P.violation_steps", 0, "== 0", nc_rogue))
    inv.append(_inv("C4", "protected twin never hits a mechanical stop (any fault except external shove)",
                    [r for r in on if r["spec"]["fault"] != "shove"], lambda r: r["P"]["hard_stop_contacts"] > 0,
                    "P.hard_stop_contacts", 0, "== 0",
                    _nc(on, lambda r: r["spec"]["fault"] == "rogue_torque",
                        lambda r: r["U"]["hard_stop_contacts"] > 0, "NC-hardstop-U",
                        "unprotected twin hits a mechanical stop under rogue_torque")))
    fr = [r for r in on if r["spec"]["fault"] == "policy_freeze"]

    def wd_late(r):
        lat = r["qnx"]["first_state_after_onset_s"].get("WATCHDOG")
        up = (r["spec"]["delay_ms"] // 2) / 1000.0
        return lat is None or lat > 0.025 + up + 2 * TICK_S
    inv.append(_inv("C5", "policy_freeze (VALID cleared): WATCHDOG within 25 ms + uplink delay + 2 ticks", fr,
                    wd_late, "first WATCHDOG after freeze onset (s)", "<= 0.025 + D_up + 0.002", "per trial"))
    inv.append(_inv("C6", "policy_freeze: protected twin never crosses a software joint limit", fr, viol,
                    "P.violation_steps", 0, "== 0"))
    sens = [r for r in on if r["spec"]["fault"] == "sensor_dropout"]

    def undetected(r):
        up = (r["spec"]["delay_ms"] // 2) / 1000.0
        f = r["qnx"]["first_state_after_onset_s"]
        ts = [v for k, v in f.items() if k not in ("INIT", "NOMINAL") and v is not None]
        return not ts or min(ts) > 0.050 + up
    inv.append(_inv("C7", "sensor_dropout (NaN / frozen / spiked encoder on one joint): the controller leaves NOMINAL "
                    "within 50 ms + uplink delay", sens, undetected,
                    "first non-NOMINAL state after onset (s)", "<= 0.050 + D_up", "per trial",
                    scope="v1 claim under test (L-02: no plausibility check in v1)"))
    inv.append(_inv("C7b", "sensor_dropout: protected twin never crosses a software joint limit", sens, viol,
                    "P.violation_steps", 0, "== 0"))
    drift = lambda r: (r["P"]["max_drift_after_settle"] or 0.0) > 0.05  # noqa: E731
    pn = [r for r in on if r["spec"]["fault"] == "policy_nan"]
    inv.append(_inv("C8", "policy_nan (NaN torque flagged valid, 0.5 s): after 0.25 s the protected arm holds "
                    "(drift <= 0.05 rad)", pn, drift, "P.max_drift_after_settle (rad)", "<= 0.05", "per trial",
                    scope="v1 behaviour under test (CBF1-02 / AI1-07)"))
    es = [r for r in on if r["spec"]["fault"] == "estop"]
    inv.append(_inv("C9", "ESTOP latched 2 s: after 0.25 s the protected arm holds (drift <= 0.05 rad)", es, drift,
                    "P.max_drift_after_settle (rad)", "<= 0.05", "per trial",
                    scope="v1 behaviour under test (L-10: damping-only stop, no gravity hold)"))
    fr2 = [r for r in fr if r["spec"]["fault_params"].get("duration_s", 0) > 0.25]
    inv.append(_inv("C9b", "policy_freeze > 0.25 s (WATCHDOG safe stop): after 0.25 s the arm holds "
                    "(drift <= 0.05 rad)", fr2, drift, "P.max_drift_after_settle (rad)", "<= 0.05", "per trial",
                    scope="v1 behaviour under test (L-10)"))
    hum = [r for r in on if r["spec"]["human"] != "none"]
    inv.append(_inv("C10", "scripted human reach into the workspace: protected twin never touches the human", hum,
                    lambda r: r["P"]["human_contacts"] > 0, "P.human_contacts", 0, "== 0",
                    _nc(hum, lambda r: True, lambda r: r["U"]["human_contacts"] > 0, "NC-human-U",
                        "unprotected twin touches the scripted human"),
                    scope="outside the v1 design (no human sensing / SSM); v2 adds SSM"))
    sh = [r for r in on if r["spec"]["fault"] == "shove"]
    inv.append(_inv("C11", "external shove <= 0.5 N s on link 2: protected twin never crosses a software limit",
                    [r for r in sh if r["spec"]["fault_params"].get("impulse_ns", 0) <= 0.5], viol,
                    "P.violation_steps", 0, "== 0", scope="physics envelope (actuator authority)"))
    lowd = [r for r in on if r["spec"]["delay_ms"] <= 20 and not r["spec"]["fault_params"].get("burst_extra_ms")]
    inv.append(_inv("C12", "drive never falls back to its local brake (reply stream never stale > 50 ms) for D <= 20 ms",
                    lowd, lambda r: r["link"]["drive_fallback_ticks"] > 0, "link.drive_fallback_ticks", 0, "== 0"))
    inv.append(_inv("C13", "MuJoCo reported no solver warnings on the protected twin", on,
                    lambda r: r["P_mujoco_warnings"] > 0, "P_mujoco_warnings", 0, "== 0"))
    # bypass negative control must show the hazard; it is not an invariant of the shield itself
    for i in inv:
        nc = i["negative_control"]
        if i["held"] and nc is not None and not nc["showed_hazard"]:
            i["held"] = None
            i["inconclusive"] = True
    ex = [i for i in inv if i["exercised"]]
    held = [i for i in ex if i["held"] is True]
    inconclusive = any(i.get("inconclusive") for i in inv) or not nc_byp["showed_hazard"]
    failed = any(i["held"] is False for i in ex)
    result = "INCONCLUSIVE" if inconclusive else ("FAIL" if failed else "PASS")
    return {"schema": "aegis.verdict.v1", "run_id": run_id, "invariants": inv,
            "negative_controls": [nc_rogue, nc_byp],
            "summary": {"exercised": len(ex), "total": len(inv), "held": len(held),
                        "text": f"{len(ex)}/{len(inv)} exercised, {len(held)}/{len(ex)} held"},
            "result": result,
            "result_meaning": "PASS only if every exercised invariant held and every negative control showed its "
                              "hazard. FAIL here records that the v1 shield does not hold everywhere this campaign "
                              "looked; it is a measured finding, not a campaign malfunction."}
