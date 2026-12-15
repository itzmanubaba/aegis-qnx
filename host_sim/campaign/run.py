"""`python -m campaign.run` -- Monte Carlo safety campaign (fast mode, or fullstack UDP mode).

    cd host_sim
    flock -s /tmp/aegis-evidence.lock python -m campaign.run --grids main,envelope,noise,burst,shove,negative

Evidence goes to codelab/evidence/campaign/<run_id>[_FAILED]/ (written in .tmp_<run_id>/ and renamed at
the end; `latest` moves only when the verdict is PASS). Recorded example run dirs (plantlog/,
events.jsonl, slog2.log) and the Black Box outputs go to host_sim/runs/<run_id>/.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import fcntl
import gzip
import hashlib
import json
import os
import platform
import secrets
import subprocess
import sys
import time
import traceback
from pathlib import Path

from . import core, grid, stats, verdict
from .trial import LABELS, TrialSpec, run_trial

HOST_SIM = Path(__file__).resolve().parent.parent
ROOT = HOST_SIM.parent
EVID = ROOT / "codelab" / "evidence" / "campaign"
RUNS = HOST_SIM / "runs"
MAX_WORKERS = 32


def git_info() -> tuple[str, bool]:
    try:
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                             check=True).stdout.strip()
        dirty = bool(subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT,
                                    capture_output=True, text=True).stdout.strip())
        return sha, dirty
    except (OSError, subprocess.CalledProcessError):
        return "0" * 40, True


def make_run_id(sha: str, dirty: bool) -> str:
    ts = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{ts}_{sha[:7]}{'-dirty' if dirty else ''}_{secrets.token_hex(2)}"


def parse_cpus(s: str) -> list[int]:
    out: list[int] = []
    for part in s.split(","):
        if "-" in part:
            a, b = part.split("-")
            out += list(range(int(a), int(b) + 1))
        elif part:
            out.append(int(part))
    return out


_CACHE: dict = {}


def _init_worker(cpus: list[int]) -> None:
    try:
        os.sched_setaffinity(0, cpus)
    except OSError:
        pass
    core.lib()                      # load the prebuilt .so once per worker


def _work(spec_json: dict) -> dict:
    spec = TrialSpec.from_json(spec_json)
    try:
        return run_trial(spec, twins_cache=_CACHE)
    except Exception as exc:  # recorded, never swallowed: counted as a failed trial
        return {"schema": "aegis.campaign.trial.v1", "spec": spec_json, "error":
                f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc()}


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def summarize(results: list[dict]) -> dict:
    main = [r for r in results if r["spec"]["group"] == "main" and r["shield"] == "on"]
    env = [r for r in results if r["spec"]["group"] in ("envelope", "main") and r["spec"]["fault"] == "rogue_torque"
           and r["shield"] == "on"]
    s = {
        "schema": "aegis.campaign.summary.v1",
        "n_trials": len(results),
        "groups": {g: sum(1 for r in results if r["spec"]["group"] == g)
                   for g in sorted({r["spec"]["group"] for r in results})},
        "by_fault_main": stats.hazard_table(main, stats.label),
        "by_fault_main_human": stats.hazard_table([r for r in main if r["spec"]["human"] != "none"], stats.label),
        "by_payload_main": stats.hazard_table(main, lambda r: f"payload {r['spec']['payload_kg']} kg"),
        "by_delay_main": stats.hazard_table(main, lambda r: f"D {r['spec']['delay_ms']:>2} ms"),
        "by_human_main": stats.hazard_table(main, lambda r: f"human {r['spec']['human']}"),
        "envelope": stats.envelope([r for r in env if r["spec"]["group"] == "envelope"]),
        "noise": stats.hazard_table([r for r in results if r["spec"]["group"] == "noise"],
                                    lambda r: stats.label(r)),
        "burst": stats.hazard_table([r for r in results if r["spec"]["group"] == "burst"],
                                    lambda r: f"{stats.label(r)} payload {r['spec']['payload_kg']}"),
        "shove": stats.hazard_table([r for r in results if r["spec"]["group"] == "shove"], stats.label),
        "negative": stats.hazard_table([r for r in results if r["shield"] == "bypass"], stats.label),
        "negative_controls": stats.negative_controls(results),
        "totals": {
            "qnx_watchdog_events": sum(r["qnx"]["watchdog_events"] for r in results),
            "qnx_clamp_events": sum(r["qnx"]["clamp_events"] for r in results),
            "qnx_estop_events": sum(r["qnx"]["estop_events"] for r in results),
            "drive_fallback_ticks": sum(r["link"]["drive_fallback_ticks"] for r in results),
            "P_violation_trials": sum(1 for r in results if r["shield"] == "on" and r["P"]["violation_steps"] > 0),
            "U_violation_trials": sum(1 for r in results if r["U"]["violation_steps"] > 0),
            "controller_ticks": sum(r["qnx"]["ticks"] for r in results),
        },
        "labels": LABELS,
        "note_HONESTY2-04": "Every number here comes from the host-side simulated world plus the v1 control step "
                            "compiled for Linux. None of it is QNX timing evidence; plant-side metrics are "
                            "deterministic and would be identical on any OS running the same C code.",
    }
    return s


def record_examples(results: list[dict], run_root: Path, k: int) -> list[Path]:
    """Re-run a few illustrative trials with full recording (deterministic -> same numbers)."""
    picks: list[dict] = []
    want = [("rogue_torque", lambda r: r["P"]["violation_steps"] == 0 and r["U"]["violation_steps"] > 0),
            ("rogue_torque", lambda r: r["P"]["violation_steps"] > 0),
            ("policy_freeze", lambda r: True), ("sensor_dropout", lambda r: r["P"]["max_disp_in_window"] > 0.1),
            ("estop", lambda r: True), ("none", lambda r: r["P"]["human_contacts"] > 0)]
    for fault, pred in want:
        for r in results:
            if r["spec"]["fault"] == fault and r["shield"] == "on" and pred(r):
                picks.append(r)
                break
    out = []
    for r in picks[:k]:
        d = run_root / "trials" / r["spec"]["trial_id"]
        rr = run_trial(TrialSpec.from_json(r["spec"]), record_dir=d)
        same = rr["P"] == r["P"] and rr["U"] == r["U"]
        (d / "replay_check.json").write_text(json.dumps({"identical_to_campaign_trial": same}))
        out.append(d)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m campaign.run")
    ap.add_argument("--mode", choices=("fast", "fullstack"), default="fast")
    ap.add_argument("--grids", default="main,envelope,noise,burst,shove,negative")
    ap.add_argument("--seeds", type=int, default=3)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--workers", type=int, default=32)
    ap.add_argument("--cpus", default="8-47")
    ap.add_argument("--limit", type=int, default=0, help="run only the first N trials (debug)")
    ap.add_argument("--out", default=str(EVID))
    ap.add_argument("--record-examples", type=int, default=6)
    ap.add_argument("--no-plots", action="store_true")
    ap.add_argument("--no-lock", action="store_true", help="skip the shared evidence lock (tests only)")
    # fullstack options
    ap.add_argument("--trials", type=int, default=32, help="fullstack: number of trials")
    ap.add_argument("--parallel", type=int, default=8, help="fullstack: stacks in parallel")
    a = ap.parse_args(argv)
    if a.workers > MAX_WORKERS:
        ap.error(f"--workers must be <= {MAX_WORKERS} (ground rules)")

    lock_fd = None
    if not a.no_lock:
        lock_path = os.environ.get("AEGIS_EVIDENCE_LOCK", "/tmp/aegis-evidence.lock")
        lock_fd = open(lock_path, "a+")
        print(f"[campaign] waiting for shared evidence lock {lock_path} ...", flush=True)
        fcntl.flock(lock_fd, fcntl.LOCK_SH)

    if a.mode == "fullstack":
        from . import fullstack
        return fullstack.main_from_run(a)

    sha, dirty = git_info()
    run_id = make_run_id(sha, dirty)
    out_root = Path(a.out)
    tmp = out_root / f".tmp_{run_id}"
    tmp.mkdir(parents=True, exist_ok=False)
    started = dt.datetime.now(dt.timezone.utc).isoformat()
    so = core.build()
    specs = grid.build(a.grids.split(","), a.seeds, a.seed)
    if a.limit:
        specs = specs[: a.limit]
    cpus = [c for c in parse_cpus(a.cpus) if c < os.cpu_count()]
    nw = max(1, min(a.workers, len(cpus), len(specs)))
    print(f"[campaign] run {run_id}: {len(specs)} trials, {nw} workers on CPUs {a.cpus}", flush=True)
    t0 = time.time()
    results: list[dict] = []
    with cf.ProcessPoolExecutor(max_workers=nw, initializer=_init_worker, initargs=(cpus,)) as ex:
        for i, r in enumerate(ex.map(_work, [s.to_json() for s in specs], chunksize=4)):
            results.append(r)
            if (i + 1) % 200 == 0:
                print(f"[campaign]   {i + 1}/{len(specs)} ({time.time() - t0:.0f} s)", flush=True)
    wall = time.time() - t0
    errors = [r for r in results if "error" in r]
    good = [r for r in results if "error" not in r]
    print(f"[campaign] done in {wall:.1f} s, {len(errors)} errors", flush=True)

    with open(tmp / "trials.jsonl", "w") as f:
        for r in results:
            f.write(json.dumps(r, allow_nan=False, sort_keys=True) + "\n")
    if (tmp / "trials.jsonl").stat().st_size > 5_000_000:      # contract §7.1: big files compressed
        with open(tmp / "trials.jsonl", "rb") as fi, gzip.open(tmp / "trials.jsonl.gz", "wb", 9) as fo:
            fo.write(fi.read())
        (tmp / "trials.jsonl").unlink()
    summary = summarize(good)
    summary.update({"run_id": run_id, "wall_s": round(wall, 1), "workers": nw, "errors": len(errors),
                    "grids": a.grids, "seeds": a.seeds, "seed": a.seed})
    (tmp / "summary.json").write_text(json.dumps(summary, indent=1, allow_nan=False, sort_keys=True))
    vd = verdict.build(good, run_id)
    if errors:
        vd["result"] = "FAIL"
        vd["errors"] = [e["error"] for e in errors[:10]]
    (tmp / "verdict.json").write_text(json.dumps(vd, indent=1, allow_nan=False))
    pngs = []
    if not a.no_plots:
        from . import plots
        pngs = plots.all_plots(good, summary, tmp / "plots", run_id)

    examples = []
    if a.record_examples:
        run_root = RUNS / run_id
        run_root.mkdir(parents=True, exist_ok=True)
        os.chmod(run_root, 0o700)
        from . import blackbox
        for d in record_examples(good, run_root, a.record_examples):
            bb = blackbox.build(d)
            examples.append({"run_dir": str(d.relative_to(ROOT)), "trial": d.name,
                             "blackbox_nodes": len(bb["graph"]["nodes"]), "blackbox_edges": len(bb["graph"]["edges"]),
                             "replay_identical": json.loads((d / "replay_check.json").read_text())
                             ["identical_to_campaign_trial"]})
            # small enough to keep a copy of the black box itself in the evidence
            (tmp / "blackbox").mkdir(exist_ok=True)
            (tmp / "blackbox" / f"{d.name}.json").write_text((d / "blackbox.json").read_text())
        (tmp / "examples.json").write_text(json.dumps(examples, indent=1))

    outputs = [{"path": str(p.relative_to(tmp)), "sha256": sha256(p), "bytes": p.stat().st_size}
               for p in sorted(tmp.rglob("*")) if p.is_file()]
    manifest = {
        "schema": "aegis.evidence.v2", "run_id": run_id, "stream": "campaign", "kind": "campaign",
        "started_utc": started, "ended_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "git_sha": sha, "git_dirty": dirty, "cmdline": [sys.executable, "-m", "campaign.run", *(argv or sys.argv[1:])],
        "host": {"cpus": os.cpu_count(), "platform": platform.platform(), "python": platform.python_version()},
        "target": "none", "robot": "planar2", "scenario": "campaign-fast", "seed": a.seed,
        "model": {"name": "expert (policy.pd_policy)", "sha256": sha256(HOST_SIM / "policy.py"), "scripted": True},
        "binary_sha256": {"libcampaign_core": sha256(so)}, "params_hash": None, "key_fp": None,
        "inputs": [{"path": str(p.relative_to(ROOT)), "sha256": sha256(p)} for p in core._inputs()]
        + [{"path": "host_sim/policy.py", "sha256": sha256(HOST_SIM / "policy.py")},
           {"path": "host_sim/aegis_params.py", "sha256": sha256(HOST_SIM / "aegis_params.py")}],
        "outputs": outputs, "result": vd["result"], "verdict": "verdict.json",
        "notes": "fast mode: SIMULATED planar 2-DOF MuJoCo twins + scripted human; the shipped v1 aegis_ctrl_step "
                 "compiled for Linux in-process (NOT QNX); scripted reference policy. " + vd["summary"]["text"],
    }
    (tmp / "manifest.json").write_text(json.dumps(manifest, indent=1, allow_nan=False))
    final = out_root / (run_id if not errors else f"{run_id}_FAILED")
    os.replace(tmp, final)
    if vd["result"] == "PASS":
        (out_root / "latest").write_text(run_id + "\n")
    print(f"[campaign] evidence: {final}")
    print(f"[campaign] verdict: {vd['result']} -- {vd['summary']['text']}")
    for i in vd["invariants"]:
        print(f"  {i['id']:>4} held={i['held']!s:5} n={i['observed']['trials']:5} bad={i['observed']['violating_trials']:5}"
              f"  {i['name'][:90]}")
    if lock_fd:
        lock_fd.close()
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
