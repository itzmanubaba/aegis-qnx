"""Run ids, manifests and atomic file writes for moonshot evidence (contract §0.5 run id, §7 layout)."""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def git_sha() -> tuple[str, bool]:
    try:
        sha = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True,
                             check=True).stdout.strip()
        dirty = bool(subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain", "--", "moonshot"],
                                    capture_output=True, text=True).stdout.strip())
        return sha, dirty
    except (OSError, subprocess.CalledProcessError):
        return "0" * 40, True


def run_id(git: tuple[str, bool] | None = None) -> str:
    sha, dirty = git or git_sha()
    ts = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{ts}_{sha[:7]}{'-dirty' if dirty else ''}_{secrets.token_hex(2)}"


def utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def write_json_atomic(path: Path, obj) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(obj, indent=1, sort_keys=True, allow_nan=False))
    os.replace(tmp, path)


def host_info() -> dict:
    gpus = []
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], capture_output=True,
                             text=True, timeout=10).stdout
        gpus = [x.strip() for x in out.splitlines() if x.strip()]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return {"cpus": os.cpu_count(), "gpus": gpus, "python": sys.version.split()[0]}


def manifest(rid: str, started: str, out_dir: Path, *, kind: str, target: str, robot: str, scenario: str,
             model: dict, result: str, notes: str, cmdline: list[str], inputs: list[Path],
             git: tuple[str, bool] | None = None) -> dict:
    """`git` = (sha, dirty) captured when the run STARTED (the tree can move while a long run executes)."""
    sha, dirty = git or git_sha()
    outputs = []
    for p in sorted(out_dir.rglob("*")):
        if p.is_file() and p.name != "manifest.json":
            outputs.append({"path": str(p.relative_to(out_dir)), "sha256": sha256_file(p), "bytes": p.stat().st_size})
    return {"schema": "aegis.evidence.v2", "run_id": rid, "stream": "moonshot", "kind": kind,
            "started_utc": started, "ended_utc": utc_now(), "git_sha": sha, "git_dirty": dirty,
            "cmdline": cmdline, "host": host_info(), "target": target, "robot": robot, "scenario": scenario,
            "seed": 0, "model": model, "binary_sha256": {}, "params_hash": None, "key_fp": {},
            "inputs": [{"path": str(p.relative_to(ROOT)) if p.is_relative_to(ROOT) else str(p),
                        "sha256": sha256_file(p)} for p in inputs],
            "outputs": outputs, "result": result, "verdict": "verdict.json", "notes": notes}
