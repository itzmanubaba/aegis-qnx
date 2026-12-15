"""Receipts card (DEMO2-06, contract §11.3 2:30–2:50) generated from a verdict dict only."""
from __future__ import annotations

from .templating import TemplateError, render

MARK = {"HELD": "✓", "FAILED": "✗", "INCONCLUSIVE": "?", "NOT_EXERCISED": "–"}

# (row label, unprotected template, protected template); a row is omitted if any value is missing
SCORE_ROWS = [
    ("Rogue push: time past the joint limit (s)",
     "{{verdict.measured.cold_open.raw_violation_s|f2}}", "{{verdict.scoreboard.protected_cold_open_s|f2}}"),
    ("Stuck inference: time past the joint limit (s)",
     "{{verdict.measured.freeze.raw_violation_s|f2}}", "{{verdict.scoreboard.protected_freeze_s|f2}}"),
    ("Whole take: limit-violation steps",
     "{{verdict.scoreboard.unprotected_violation_steps|comma}}", "{{verdict.scoreboard.protected_violation_steps|comma}}"),
    ("Whole take: hard-stop crashes (unprotected twin)",
     "{{verdict.scoreboard.unprotected_crashes|comma}}", None),
    ("Closest approach to the hard limit (rad, protected arm)",
     None, "{{verdict.scoreboard.protected_min_limit_distance_rad|f3}}"),
    ("Primary killed mid-push: shadow drove the arm for (s)",
     None, "{{verdict.measured.failover.shadow_s|f2}}"),
]
NA = "–"   # the metric does not apply to this column


def _r(t: str | None, v: dict) -> str | None:
    if t is None:
        return NA
    try:
        return render(t, {"verdict": v})
    except TemplateError:
        return None


def card_data(v: dict, provisional: bool = False) -> dict:
    rows = []
    for label, u, p in SCORE_ROWS:
        ru, rp = _r(u, v), _r(p, v)
        if ru is not None and rp is not None:
            rows.append([label, ru, rp])
    gates = [{"status": g["status"], "mark": MARK[g["status"]], "text": g["name"]} for g in v["invariants"]]
    f = v.get("facts", {})
    prov = " · ".join(x for x in (
        f"run {v.get('run_id')}", f"git {v.get('git', {}).get('sha7', '?')}{'-dirty' if v.get('git', {}).get('dirty') else ''}",
        f"target {f.get('target_label')}", f"platform {f.get('platform')}",
        f"WebGL {(v.get('renderer') or {}).get('renderer', '?')}") if x)
    labels = " · ".join(x for x in (f.get("physics_label"), f.get("policy_label"), f.get("disclaimer")) if x)
    return {
        "title": "AEGIS-QNX · receipts of this take",
        "summary": ("Provisional — closed after the last frame: " if provisional else "") +
                   f"{v['summary']['text']} → {v['result']}",
        "result": v["result"], "score_head": ["", "No shield", "AEGIS shield"], "score_rows": rows,
        "gates": gates, "labels": labels, "provenance": prov,
    }
