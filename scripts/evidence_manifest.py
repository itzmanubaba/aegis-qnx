#!/usr/bin/env python3
"""Evidence run directories and manifests (contract §7, schema `aegis.evidence.v2`).

Lifecycle (§7.1): a run writes into `codelab/evidence/<stream>/.tmp_<run_id>/`, then `finalize`
renames it to `<run_id>` (PASS/INCONCLUSIVE) or `<run_id>_FAILED` (FAIL; failed runs are kept),
and moves `codelab/evidence/<stream>/latest` (a text file holding the run id) only on PASS.
Nothing in a run directory is ever edited by hand; the manifest records sha256 and size of every
output so later edits are detectable (`check`).

CLI
    evidence_manifest.py run-id                          print a new run id
    evidence_manifest.py begin --stream S                create the temp dir, print its path
    evidence_manifest.py write --dir D --stream S --kind K [--target T] [--robot R] [--scenario X]
        [--seed N] [--model-name M --model-sha256 H [--scripted]] [--binary NAME=PATH ...]
        [--status FILE] [--input PATH ...] [--started UTC] [--result R] [--notes TEXT] [-- CMD...]
    evidence_manifest.py finalize --dir D --result PASS|FAIL|INCONCLUSIVE
    evidence_manifest.py check [--root codelab/evidence] [--rev HEAD]
                                                         every manifest valid, outputs unchanged,
                                                         git_sha an ancestor of REV (L-19, §7.2)
Library: run_id(), begin(stream), write_manifest(dir, ...), finalize(dir, result), check_tree(root, rev).
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVIDENCE = ROOT / "codelab" / "evidence"
SCHEMA = "aegis.evidence.v2"
KINDS = ("verify", "campaign", "train", "fuzz", "demo", "render", "bench")
RESULTS = ("PASS", "FAIL", "INCONCLUSIVE")
TARGETS = ("qnx", "linux-mock", "none")
RUN_ID_RE = re.compile(r"^\d{8}T\d{6}Z_[0-9a-f]{7}(-dirty)?_[0-9a-f]{4}$")
STREAM_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
REQUIRED = ("schema", "run_id", "stream", "kind", "started_utc", "ended_utc", "git_sha", "git_dirty",
            "cmdline", "host", "target", "outputs", "result")


def _git(*args: str, cwd: Path = ROOT) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def git_state() -> tuple[str, bool]:
    sha = _git("rev-parse", "HEAD")
    dirty = bool(_git("status", "--porcelain", "--untracked-files=no"))
    return sha, dirty


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_id() -> str:
    """`<UTC YYYYmmddTHHMMSSZ>_<gitsha7>[-dirty]_<4 hex>` (contract §0.5)."""
    sha, dirty = git_state()
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}_{sha[:7]}{'-dirty' if dirty else ''}_{secrets.token_hex(2)}"


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _check_stream(stream: str) -> None:
    if not STREAM_RE.match(stream):
        raise ValueError(f"bad stream name {stream!r}")


def begin(stream: str, root: Path = EVIDENCE, rid: str | None = None) -> Path:
    _check_stream(stream)
    rid = rid or run_id()
    d = root / stream / f".tmp_{rid}"
    d.mkdir(parents=True, exist_ok=False)
    return d


def host_info() -> dict:
    info: dict = {"cpus": os.cpu_count(), "machine": platform.machine(), "kernel": platform.release(),
                  "python": platform.python_version()}
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                info["cpu_model"] = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    gpus: list[str] = []
    if shutil.which("nvidia-smi"):
        try:
            out = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                                 capture_output=True, text=True, timeout=20)
            gpus = [g.strip() for g in out.stdout.splitlines() if g.strip()]
        except (OSError, subprocess.TimeoutExpired):
            pass
    info["gpus"] = gpus
    return info


def _no_nan(obj):
    """Manifests are JSON without NaN/Inf (contract §0.6)."""
    if isinstance(obj, float) and not math.isfinite(obj):
        raise ValueError("non-finite number in manifest")
    if isinstance(obj, dict):
        for v in obj.values():
            _no_nan(v)
    elif isinstance(obj, list):
        for v in obj:
            _no_nan(v)
    return obj


def outputs_of(d: Path) -> list[dict]:
    outs = []
    for p in sorted(d.rglob("*")):
        if p.is_file() and p.name != "manifest.json":
            outs.append({"path": p.relative_to(d).as_posix(), "sha256": sha256_file(p), "bytes": p.stat().st_size})
    return outs


def _status_fields(status_file: Path | None) -> dict:
    if not status_file or not status_file.is_file():
        return {}
    try:
        s = json.loads(status_file.read_text())
    except ValueError:
        return {}
    if not isinstance(s, dict) or s.get("schema") != "aegis.status.v2":
        return {}
    out: dict = {}
    if isinstance(s.get("params_hash"), str):
        out["params_hash"] = s["params_hash"]
    if isinstance(s.get("keys"), dict):
        out["key_fp"] = {k: v for k, v in s["keys"].items() if isinstance(v, str)}
    if isinstance(s.get("binary_sha256"), str):
        out["binary_sha256"] = {"status.binary_sha256": s["binary_sha256"]}
    return out


def write_manifest(d: Path, *, stream: str, kind: str, cmdline: list[str], started_utc: str,
                   result: str = "INCONCLUSIVE", target: str = "none", robot: str | None = None,
                   scenario: str | None = None, seed: int | None = None, model: dict | None = None,
                   binaries: dict[str, Path] | None = None, status_file: Path | None = None,
                   inputs: list[Path] | None = None, notes: str = "", verdict: str | None = None,
                   rid: str | None = None) -> Path:
    _check_stream(stream)
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    if result not in RESULTS:
        raise ValueError(f"result must be one of {RESULTS}")
    if target not in TARGETS:
        raise ValueError(f"target must be one of {TARGETS}")
    sha, dirty = git_state()
    if rid is None:
        rid = d.name[len(".tmp_"):] if d.name.startswith(".tmp_") else d.name.removesuffix("_FAILED")
    m: dict = {
        "schema": SCHEMA, "run_id": rid, "stream": stream, "kind": kind,
        "started_utc": started_utc, "ended_utc": utc_now(), "git_sha": sha, "git_dirty": dirty,
        "cmdline": list(cmdline), "host": host_info(), "target": target, "robot": robot,
        "scenario": scenario, "seed": seed, "model": model,
        "binary_sha256": {n: sha256_file(Path(p)) for n, p in (binaries or {}).items()},
        "params_hash": None, "key_fp": {},
        "inputs": [{"path": str(p), "sha256": sha256_file(Path(p))} for p in (inputs or [])],
        "outputs": outputs_of(d), "result": result,
        "verdict": verdict if verdict is not None else ("verdict.json" if (d / "verdict.json").is_file() else None),
        "notes": notes,
    }
    st = _status_fields(status_file)
    if "binary_sha256" in st:
        m["binary_sha256"].update(st.pop("binary_sha256"))
    m.update(st)
    path = d / "manifest.json"
    tmp = d / ".manifest.json.tmp"
    tmp.write_text(json.dumps(_no_nan(m), indent=2, allow_nan=False) + "\n")
    tmp.replace(path)
    return path


def finalize(d: Path, result: str) -> Path:
    """Rename the temp dir to its final name; move `latest` only on PASS. Returns the final path."""
    if result not in RESULTS:
        raise ValueError(f"result must be one of {RESULTS}")
    if not d.name.startswith(".tmp_"):
        raise ValueError(f"{d} is not a temp run dir (.tmp_<run_id>)")
    mpath = d / "manifest.json"
    if not mpath.is_file():
        raise ValueError(f"{d} has no manifest.json")
    m = json.loads(mpath.read_text())
    if m.get("result") != result:
        # The result is part of the hashed record; rewrite it through the same writer path.
        m["result"] = result
        m["ended_utc"] = utc_now()
        m["outputs"] = outputs_of(d)
        mpath.write_text(json.dumps(_no_nan(m), indent=2, allow_nan=False) + "\n")
    rid = d.name[len(".tmp_"):]
    final = d.with_name(rid + ("_FAILED" if result == "FAIL" else ""))
    if final.exists():
        raise FileExistsError(final)
    d.rename(final)
    if result == "PASS":
        latest = final.parent / "latest"
        tmp = final.parent / ".latest.tmp"
        tmp.write_text(rid + "\n")
        tmp.replace(latest)
    return final


def is_ancestor(sha: str, rev: str = "HEAD") -> bool:
    r = subprocess.run(["git", "merge-base", "--is-ancestor", sha, rev], cwd=ROOT, capture_output=True)
    return r.returncode == 0


def _gitignored(path: Path) -> bool:
    r = subprocess.run(["git", "check-ignore", "-q", "--no-index", str(path)], cwd=ROOT, capture_output=True)
    return r.returncode == 0


def _external_output(m: dict, p: str) -> Path | None:
    """Contract §7.1: big binaries stay in host_sim/runs/ or demo/out/ (gitignored) and are referenced by sha256.
    Returns where a listed-but-absent output legitimately lives (checked against its sha256 when it is present on
    this machine), or None if the manifest gives no such place."""
    cands = []
    if p.startswith(("host_sim/runs/", "demo/out/")):
        cands.append(ROOT / p)
    if m.get("take_dir"):
        cands.append(ROOT / m["take_dir"] / p)
    for c in cands:
        if c.resolve().is_relative_to(ROOT) and _gitignored(c):
            return c
    return None


# Evidence directories that predate the checker's rules and cannot be fixed without editing a manifest or an
# output by hand (forbidden, §7.2). Listed with the owner and reason so they stay visible; anything else fails.
KNOWN_LAYOUT_DEBT = {
    "codelab/evidence/campaign/20261215T121808Z_b285b77_b089_FAILED": (
        "campaign: fullstack run wrote target 'mock' (contract: 'linux-mock')", ("bad result/kind/target",)),
    "codelab/evidence/moonshot/20261215T130206Z_c3bf75e_e2ed_ui_FAILED": (
        "moonshot: browser smoke runs use run_id suffix '_ui', kind 'ui_smoke', and list the console log kept in "
        "~/.cache", ("bad run_id", "bad result/kind/target", "listed but missing")),
    "codelab/evidence/moonshot/20261215T131240Z_814b038_7c48_ui": (
        "moonshot: as above", ("bad run_id", "bad result/kind/target", "listed but missing")),
    "codelab/evidence/moonshot/20261215T131856Z_e1099da_88ad_ui_FAILED": (
        "moonshot: as above", ("bad run_id", "bad result/kind/target", "listed but missing")),
    "codelab/evidence/moonshot/20261215T132112Z_119ae9b_29b0_ui": (
        "moonshot: as above", ("bad run_id", "bad result/kind/target", "listed but missing")),
}
# manifest.json files that are not evidence-run manifests (a world manifest, a screenshot index), in directories
# whose names are not run ids
NOT_EVIDENCE_RUNS = {
    "codelab/evidence/scenarios/mock_v2": "aegis.world.manifest.v1 of the scenarios mock run (scenarios stream)",
    "codelab/evidence/ui-front/20261215T132009Z_uifront_synthetic": "ui-front screenshot index, SYNTHETIC frames",
    "codelab/evidence/ui-front/20261215T144510Z_uifront_render3d_synthetic": "ui-front screenshot index, SYNTHETIC",
}


def check_manifest(mpath: Path, rev: str = "HEAD") -> list[str]:
    errs: list[str] = []
    d = mpath.parent
    where = mpath.relative_to(ROOT) if mpath.is_relative_to(ROOT) else mpath
    try:
        m = json.loads(mpath.read_text(), parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
    except ValueError as e:
        return [f"{where}: not valid JSON ({e})"]
    for k in REQUIRED:
        if k not in m:
            errs.append(f"{where}: missing key {k!r}")
    if errs:
        return errs
    if m["schema"] != SCHEMA:
        errs.append(f"{where}: schema {m['schema']!r} != {SCHEMA!r}")
    if not RUN_ID_RE.match(str(m["run_id"])):
        errs.append(f"{where}: bad run_id {m['run_id']!r}")
    expect_dirs = {m["run_id"], m["run_id"] + "_FAILED", ".tmp_" + m["run_id"]}
    if d.name not in expect_dirs:
        errs.append(f"{where}: directory name does not match run_id {m['run_id']!r}")
    if (m["result"] == "FAIL") != d.name.endswith("_FAILED"):
        errs.append(f"{where}: result {m['result']} but directory is {d.name}")
    if m["result"] not in RESULTS or m["kind"] not in KINDS or m["target"] not in TARGETS:
        errs.append(f"{where}: bad result/kind/target")
    if not re.fullmatch(r"[0-9a-f]{40}", str(m["git_sha"])):
        errs.append(f"{where}: bad git_sha")
    elif not is_ancestor(m["git_sha"], rev):
        errs.append(f"{where}: git_sha {m['git_sha'][:12]} is not an ancestor of {rev}")
    rel_dir = d.relative_to(ROOT).as_posix() + "/" if d.is_relative_to(ROOT) else None
    listed = {}
    for o in m["outputs"]:
        p = o["path"]
        if rel_dir and p.startswith(rel_dir):      # repo-relative path into this run dir (fuzz runner)
            p = p[len(rel_dir):]
        listed[p] = o
    actual = {o["path"]: o for o in outputs_of(d)}
    for p in sorted(set(listed) | set(actual)):
        if p not in actual:
            ext = _external_output(m, p)
            if ext is None:
                errs.append(f"{where}: output {p} listed but missing")
            elif ext.is_file() and sha256_file(ext) != listed[p]["sha256"]:
                errs.append(f"{where}: external output {p} ({ext.relative_to(ROOT)}) sha256 mismatch")
        elif p not in listed:
            errs.append(f"{where}: file {p} not in the manifest (added after the run)")
        elif listed[p]["sha256"] != actual[p]["sha256"]:
            errs.append(f"{where}: output {p} changed after the run (sha256 mismatch)")
    return errs


def check_tree(root: Path = EVIDENCE, rev: str = "HEAD") -> tuple[int, list[str]]:
    """Validate every manifest under root. Returns (manifests checked, errors)."""
    errs: list[str] = []
    n = 0
    for mpath in sorted(root.rglob("manifest.json")):
        if any(part.startswith(".tmp_") for part in mpath.relative_to(root).parts):
            errs.append(f"{mpath.relative_to(ROOT) if mpath.is_relative_to(ROOT) else mpath}: unfinalized temp run dir")
            continue
        rel = mpath.parent.relative_to(ROOT).as_posix() if mpath.is_relative_to(ROOT) else ""
        if rel in NOT_EVIDENCE_RUNS:
            continue
        n += 1
        e = check_manifest(mpath, rev)
        if rel in KNOWN_LAYOUT_DEBT:
            why, allowed = KNOWN_LAYOUT_DEBT[rel]
            e = [x for x in e if not any(a in x for a in allowed)]
        errs += e
    for latest in sorted(root.rglob("latest")):
        if latest.is_file():
            rid = latest.read_text().strip()
            if not (latest.parent / rid / "manifest.json").is_file():
                errs.append(f"{latest}: points at {rid!r}, which has no manifest")
            else:
                r = json.loads((latest.parent / rid / "manifest.json").read_text()).get("result")
                if r != "PASS":
                    errs.append(f"{latest}: points at a {r} run (latest moves only on PASS)")
    return n, errs


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="AEGIS evidence manifests (contract §7)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run-id")
    b = sub.add_parser("begin")
    b.add_argument("--stream", required=True)
    b.add_argument("--root", type=Path, default=EVIDENCE)
    w = sub.add_parser("write")
    w.add_argument("--dir", type=Path, required=True)
    w.add_argument("--stream", required=True)
    w.add_argument("--kind", required=True, choices=KINDS)
    w.add_argument("--target", default="none", choices=TARGETS)
    w.add_argument("--robot")
    w.add_argument("--scenario")
    w.add_argument("--seed", type=int)
    w.add_argument("--model-name")
    w.add_argument("--model-sha256")
    w.add_argument("--scripted", action="store_true")
    w.add_argument("--binary", action="append", default=[], metavar="NAME=PATH")
    w.add_argument("--status", type=Path)
    w.add_argument("--input", action="append", default=[], type=Path)
    w.add_argument("--started", default=None)
    w.add_argument("--result", default="INCONCLUSIVE", choices=RESULTS)
    w.add_argument("--notes", default="")
    w.add_argument("cmdline", nargs="*")
    f = sub.add_parser("finalize")
    f.add_argument("--dir", type=Path, required=True)
    f.add_argument("--result", required=True, choices=RESULTS)
    c = sub.add_parser("check")
    c.add_argument("--root", type=Path, default=EVIDENCE)
    c.add_argument("--rev", default="HEAD")
    a = ap.parse_args(argv)

    if a.cmd == "run-id":
        print(run_id())
    elif a.cmd == "begin":
        print(begin(a.stream, a.root))
    elif a.cmd == "write":
        bins = {}
        for spec in a.binary:
            name, sep, path = spec.partition("=")
            if not sep or not name:
                ap.error(f"--binary wants NAME=PATH, got {spec!r}")
            bins[name] = Path(path)
        model = None
        if a.model_name:
            model = {"name": a.model_name, "sha256": a.model_sha256, "scripted": a.scripted}
        print(write_manifest(a.dir, stream=a.stream, kind=a.kind, cmdline=a.cmdline,
                             started_utc=a.started or utc_now(), result=a.result, target=a.target,
                             robot=a.robot, scenario=a.scenario, seed=a.seed, model=model, binaries=bins,
                             status_file=a.status, inputs=a.input, notes=a.notes))
    elif a.cmd == "finalize":
        print(finalize(a.dir, a.result))
    elif a.cmd == "check":
        n, errs = check_tree(a.root, a.rev)
        for e in errs:
            print(e)
        print(f"evidence_manifest check: {n} manifest(s), {len(errs)} error(s)")
        return 1 if errs else 0
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
