"""`python -m campaign.counterfactual --run-dir RUN` -- re-simulate a recorded trial with the shield removed.

Writes RUN/counterfactual.npz (100 Hz, same keys as the plantlog) and RUN/counterfactual.json, both labelled
"COUNTERFACTUAL (re-simulated without shield)". Works on campaign trial dirs (manifest.json schema
aegis.campaign.rundir.v1). A §5.5 plantd run dir carries no campaign TrialSpec; for those this tool says so and
exits 3 instead of guessing a scenario.

Self-check: with the shield bypassed the protected twin receives exactly the policy torque the unprotected twin
receives, so its trajectory must equal the recorded unprotected twin bit for bit (same seed, same physics). The
result is reported as `matches_recorded_unprotected`.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np

from .trial import TrialSpec, run_trial

LABEL = "COUNTERFACTUAL (re-simulated without shield)"


def run(run_dir) -> dict:
    run = Path(run_dir)
    man = json.loads((run / "manifest.json").read_text())
    if man.get("schema") != "aegis.campaign.rundir.v1" or "trial" not in man:
        raise SystemExit(f"{run}: not a campaign trial dir (manifest schema {man.get('schema')!r}); "
                         "no TrialSpec to re-simulate")
    spec = TrialSpec.from_json(man["trial"])
    with tempfile.TemporaryDirectory(prefix="cf_", dir=run) as td:
        r = run_trial(spec, record_dir=Path(td) / "rd", shield_override="bypass")
        src = Path(td) / "rd" / "plantlog" / "plantlog_00000.npz"
        data = dict(np.load(src))
        np.savez_compressed(run / "counterfactual.npz", label=np.asarray(LABEL), **data)
        shutil.copyfile(Path(td) / "rd" / "events.jsonl", run / "counterfactual_events.jsonl")
    rec = man.get("result", {})
    out = {
        "schema": "aegis.campaign.counterfactual.v1",
        "label": LABEL,
        "trial": spec.to_json(),
        "recorded": {"shield": rec.get("shield"), "P": rec.get("P"), "U": rec.get("U")},
        "counterfactual": {"shield": "bypass", "P": r["P"]},
        "matches_recorded_unprotected": rec.get("U") == r["P"],
        "delta": {k: {"recorded_P": (rec.get("P") or {}).get(k), "counterfactual_P": r["P"].get(k)}
                  for k in ("violation_steps", "min_margin", "max_beyond_hard", "hard_stop_contacts",
                            "max_impact_speed", "human_contacts", "peak_human_force_n", "min_human_sep_m")},
        "files": ["counterfactual.npz", "counterfactual_events.jsonl"],
    }
    (run / "counterfactual.json").write_text(json.dumps(out, indent=1, allow_nan=False))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m campaign.counterfactual")
    ap.add_argument("--run-dir", required=True)
    a = ap.parse_args(argv)
    try:
        out = run(a.run_dir)
    except SystemExit as e:
        print(e, file=sys.stderr)
        return 3
    print(f"{LABEL}: matches recorded unprotected twin = {out['matches_recorded_unprotected']}")
    for k, v in out["delta"].items():
        print(f"  {k:<22} recorded P {v['recorded_P']!s:>12}   without shield {v['counterfactual_P']!s:>12}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
