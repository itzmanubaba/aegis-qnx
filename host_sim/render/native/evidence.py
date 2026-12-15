"""Produce render-native evidence (contract §7): ``python -m render.native.evidence --run-dir RUN``.

Runs the real CLI (selftest, a 0.25x split-screen failover replay at 1920x1080/60, ghost stills), then writes
``codelab/evidence/render-native/<run_id>[_FAILED]/manifest.json`` (aegis.evidence.v2) built in ``.tmp_<run_id>`` and
renamed at the end. MP4s larger than 5 MB stay in ``host_sim/runs/render-native/<run_id>/`` and are referenced by
sha256. ``latest`` is updated only on PASS. Nothing here edits any output after the tool wrote it.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

HOST_SIM = Path(__file__).resolve().parents[2]
REPO = HOST_SIM.parent
BIG = 5 * 1024 * 1024


def _sha(p: Path) -> str:
    from .core import sha256
    return sha256(p)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", default=str(HOST_SIM / "render" / "fixtures" / "v1_mock_full"))
    ap.add_argument("--speed", type=float, default=0.25)
    ap.add_argument("--size", default="1920x1080")
    ap.add_argument("--fps", type=float, default=60)
    a = ap.parse_args(argv)
    sys.path.insert(0, str(HOST_SIM))
    from render.native.capture_v1 import run_id as mk_run_id
    from render.native.plantlog import load_run

    rid = mk_run_id()
    base = REPO / "codelab" / "evidence" / "render-native"
    tmp = base / f".tmp_{rid}"
    big = HOST_SIM / "runs" / "render-native" / rid
    tmp.mkdir(parents=True)
    big.mkdir(parents=True)
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    tr = load_run(a.run_dir)
    fo = [s for s in tr.state_segments() if s[2] == "FAILOVER"]
    if not fo:
        raise SystemExit("run has no FAILOVER segment")
    t0, t1 = max(tr.t0, fo[0][0] - 1.0), min(tr.t1, fo[0][0] + 1.5)
    env = dict(os.environ, PYTHONPATH=str(HOST_SIM))
    steps = []

    def run(name, args, out=None):
        cmd = [sys.executable, "-m", "render.native", *args]
        t = time.monotonic()
        r = subprocess.run(cmd, cwd=HOST_SIM, env=env, capture_output=True, text=True, timeout=3600)
        (tmp / f"{name}.log").write_text(r.stdout + r.stderr)
        steps.append({"name": name, "cmdline": ["python", "-m", "render.native", *args], "rc": r.returncode,
                      "wall_s": round(time.monotonic() - t, 2), "log": f"{name}.log"})
        if name == "selftest" and r.returncode == 0:
            (tmp / "selftest.json").write_text(r.stdout)
        return r.returncode

    run("selftest", ["selftest", "--gpu", "1"])
    mp4 = big / "failover_split_0.25x.mp4"
    run("replay_failover", ["replay", "--run-dir", a.run_dir, "--t0", f"{t0:.3f}", "--t1", f"{t1:.3f}",
                            "--speed", f"{a.speed:g}", "--camera", "cam_hero", "--twins", "split", "--fps",
                            f"{a.fps:g}", "--size", a.size, "--out", str(mp4)])
    for cam, t in (("cam_hero", fo[0][0] - 0.95), ("cam_side", fo[0][0] + 0.5)):
        run(f"still_{cam}", ["still", "--run-dir", a.run_dir, "--t", f"{t:.3f}", "--camera", cam,
                             "--twins", "ghost" if cam == "cam_side" else "split", "--size", a.size,
                             "--out", str(tmp / f"still_{cam}.png")])
    side = mp4.with_suffix(".json")
    if side.exists():
        shutil.copy(side, tmp / "replay_failover.json")
    ok = all(s["rc"] == 0 for s in steps)
    sd = json.loads(side.read_text()) if side.exists() else {}
    if sd:
        pr = sd.get("ffprobe", {})
        ok = ok and pr.get("frames") == sd.get("frames_written") and sd["gpu_placement"]["indices"] == [1]
    outputs = []
    for p in sorted(tmp.iterdir()):
        outputs.append({"path": p.name, "sha256": _sha(p), "bytes": p.stat().st_size})
    for p in sorted(big.iterdir()):
        outputs.append({"path": str(p.relative_to(REPO)), "sha256": _sha(p), "bytes": p.stat().st_size,
                        "stored": "host_sim/runs (gitignored, > 5 MB)" if p.stat().st_size > BIG else "host_sim/runs"})
    from render.native.core import git_info
    gi = git_info()
    man = {"schema": "aegis.evidence.v2", "run_id": rid, "stream": "render-native", "kind": "render",
           "started_utc": started, "ended_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "git_sha": gi.get("git_sha"), "git_dirty": gi.get("git_dirty"), "cmdline": ["python", "-m", "render.native.evidence",
                                                                             *(argv or sys.argv[1:])],
           "host": {"cpus": os.cpu_count(), "platform": platform.platform(),
                    "gpus": subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                                           capture_output=True, text=True).stdout.split("\n")[:-1]},
           "target": "linux-mock", "robot": "planar2", "scenario": "v1_full (recorded run, replayed)", "seed": None,
           "model": None, "inputs": tr.inputs, "outputs": outputs, "steps": steps,
           "replay_window_s": [round(t0, 3), round(t1, 3)], "source_run_id": tr.run_id,
           "result": "PASS" if ok else "FAIL", "verdict": None,
           "notes": ("Renders of a run recorded against the LINUX MOCK TARGET (not QNX), scripted reference policy, "
                     "planar 2-DOF v1 physics. PASS means: every render command exited 0, the MP4 frame count from "
                     "ffprobe equals the frames written, and the EGL context was found on GPU 1 only.")}
    (tmp / "manifest.json").write_text(json.dumps(man, indent=1, allow_nan=False) + "\n")
    final = base / (rid if ok else f"{rid}_FAILED")
    tmp.rename(final)
    if ok:
        (base / "latest").write_text(rid + "\n")
    print(f"[evidence] {man['result']} -> {final}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
