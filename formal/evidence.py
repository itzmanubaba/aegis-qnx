#!/usr/bin/env python3
"""Write one formal/check.sh run as evidence (CONTRACT §7.1/§7.2).

Layout: codelab/evidence/qnx-formal/.tmp_<run_id>/ is filled, then renamed to <run_id> (PASS) or
<run_id>_FAILED (kept); codelab/evidence/qnx-formal/latest (a text file) moves only on PASS.

Contents: raw TLC logs (every config, counterexample traces included), summary.json, anchors.txt,
manifest.json (aegis.evidence.v2).  Interim writer: the contract's shared writer
scripts/evidence_manifest.py (harden) is not on this branch; this file emits the same schema so the
integrator can swap the call without changing the output.  Nothing here is typed by hand: every
number comes from the TLC logs of the run that just finished.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import pathlib
import platform
import re
import secrets
import shutil
import subprocess
import sys


def sh(repo: pathlib.Path, *cmd: str) -> str:
    return subprocess.run(cmd, cwd=repo, capture_output=True, text=True, check=False).stdout.strip()


def sha256(p: pathlib.Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tlc_facts(log: str) -> dict:
    """Facts parsed from one raw TLC log (never edited)."""
    facts = {}
    m = re.findall(r"(\d+) states generated, (\d+) distinct states found", log)
    if m:
        facts["states_generated"], facts["distinct_states"] = int(m[-1][0]), int(m[-1][1])
    m = re.search(r"The depth of the complete state graph search is (\d+)", log)
    if m:
        facts["depth"] = int(m.group(1))
    m = re.search(r"TLC2 Version (\S+)", log)
    if m:
        facts["tlc_version"] = m.group(1)
    errs = [l for l in log.splitlines() if l.startswith("Error:") and "behavior up to" not in l]
    if errs:
        facts["errors"] = errs[:3]
    facts["counterexample_states"] = len(re.findall(r"^State \d+:", log, flags=re.M))
    facts["no_error"] = "Model checking completed. No error has been found." in log
    return facts


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--logs", required=True)
    ap.add_argument("--summary", required=True)
    ap.add_argument("--anchors", required=True)
    ap.add_argument("--result", choices=["PASS", "FAIL"], required=True)
    ap.add_argument("--jar", required=True)
    ap.add_argument("--workers", required=True)
    ap.add_argument("--cmdline", required=True)
    ap.add_argument("--sweep", default=None, help="sweep.sh table output")
    ap.add_argument("--sweep-logs", default=None, help="sweep.sh raw log dir")
    a = ap.parse_args()

    repo = pathlib.Path(a.repo)
    sha = sh(repo, "git", "rev-parse", "HEAD")
    dirty = bool(sh(repo, "git", "status", "--porcelain", "--", "formal"))
    now = dt.datetime.now(dt.timezone.utc)
    run_id = f"{now:%Y%m%dT%H%M%SZ}_{sha[:7]}{'-dirty' if dirty else ''}_{secrets.token_hex(2)}"
    base = repo / "codelab" / "evidence" / "qnx-formal"
    tmp = base / f".tmp_{run_id}"
    (tmp / "tlc").mkdir(parents=True)

    configs = []
    for line in pathlib.Path(a.summary).read_text().splitlines():
        name, expect, verdict, states, secs = line.split("\t")
        src = pathlib.Path(a.logs) / f"{name}.log"
        dst = tmp / "tlc" / f"{name}.log"
        shutil.copyfile(src, dst)
        cfg = repo / "formal" / f"{name}.cfg"
        configs.append({
            "config": f"formal/{name}.cfg",
            "module": f"formal/{name.split('_')[0]}.tla",
            "negative_control": name.endswith("_NC"),
            "expect": expect,
            "verdict": verdict,
            "seconds": int(secs),
            "log": f"tlc/{name}.log",
            "config_text": cfg.read_text(),
            **tlc_facts(dst.read_text(errors="replace")),
        })
    shutil.copyfile(a.anchors, tmp / "anchors.txt")
    sweep_rows = []
    if a.sweep:
        shutil.copyfile(a.sweep, tmp / "sweep.txt")
        (tmp / "sweep").mkdir()
        for log in sorted(pathlib.Path(a.sweep_logs).glob("*.log")):
            shutil.copyfile(log, tmp / "sweep" / log.name)
        for line in pathlib.Path(a.sweep).read_text().splitlines()[1:]:
            f, x, h, e, b, r, n = line.split()
            sweep_rows.append({"faults": int(f), "exclusive_bind": x == "TRUE", "hang": int(h), "exit_ticks": int(e),
                               "undriven_bound": int(b), "result": r, "distinct_states": n})
    summary = {
        "schema": "aegis.formal.summary.v1",
        "run_id": run_id,
        "wording": "model-checked within the stated bounds (constants in each config); not a proof",
        "configs": configs,
        "negative_controls": {
            "total": sum(c["negative_control"] for c in configs),
            "showed_hazard": sum(c["negative_control"] and c["verdict"] == "PASS" for c in configs),
        },
        "bound_sweep": sweep_rows,
        "result": a.result,
    }
    (tmp / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")

    inputs = sorted(p for p in (repo / "formal").iterdir() if p.suffix in {".tla", ".cfg", ".sh", ".py", ".tsv"})
    outputs = sorted(p for p in tmp.rglob("*") if p.is_file())
    java = subprocess.run(["java", "-version"], capture_output=True, text=True).stderr.splitlines()
    manifest = {
        "schema": "aegis.evidence.v2",
        "run_id": run_id,
        "stream": "qnx-formal",
        "kind": "verify",
        "started_utc": os.environ.get("AEGIS_FORMAL_STARTED", now.strftime("%Y-%m-%dT%H:%M:%SZ")),
        "ended_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "git_sha": sha,
        "git_dirty": dirty,
        "cmdline": a.cmdline.split(),
        "host": {"cpus": os.cpu_count(), "platform": platform.platform(), "java": java[0] if java else "?",
                 "tlc_workers": int(a.workers)},
        "target": "none",
        "tool": {"name": "tla2tools.jar", "sha256": sha256(pathlib.Path(a.jar))},
        "inputs": [{"path": str(p.relative_to(repo)), "sha256": sha256(p)} for p in inputs],
        "outputs": [{"path": str(p.relative_to(tmp)), "sha256": sha256(p), "bytes": p.stat().st_size}
                    for p in outputs],
        "result": a.result,
        "verdict": "summary.json",
        "notes": "TLC model checking of formal/*.tla; bounded instances, see summary.json configs[].config_text",
    }
    (tmp / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")

    final = base / (run_id if a.result == "PASS" else f"{run_id}_FAILED")
    tmp.rename(final)
    if a.result == "PASS":
        (base / "latest").write_text(run_id + "\n")
    print(f"evidence: {final.relative_to(repo)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
