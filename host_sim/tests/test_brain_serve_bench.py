"""Runs the brain-serve bench (`brain.serve.bench`) end to end with the test doubles.

Default: `--quick` into tmp_path (checks the campaign works).  With BRAIN_SERVE_BENCH_OUT=<dir> it does the full
campaign into that directory (this is how codelab/evidence/brain-serve/<run_id>/ is produced; see the report).
world.robot and brain.train.arch are TEST DOUBLES and the network is a random-init MLP: the manifest says so.
"""
import json
import os
import shutil
import subprocess
import sys

import pytest

from test_brain_serve_rig import HOST_SIM, make_keyring, make_neural_model, write_doubles

torch = pytest.importorskip("torch")
pytestmark = [pytest.mark.gpu, pytest.mark.slow]

NOTE = ("world.robot = TEST DOUBLE planar 2-link point-mass arm (tests/test_brain_serve_rig.py); "
        "brain.train.arch = TEST DOUBLE MLP builder; GPU model 'test_rand_mlp' = RANDOMLY INITIALISED "
        "mlp:20-256-256-2 (not trained). Measures the serving path, not policy quality.")


def test_bench_campaign(tmp_path):
    if not torch.cuda.is_available():
        pytest.skip("CUDA not available")
    pp = write_doubles(tmp_path, neural=True)
    md = make_neural_model(tmp_path)
    make_keyring(tmp_path / "keys")
    full = os.environ.get("BRAIN_SERVE_BENCH_OUT")
    out = full or str(tmp_path / "evid")
    cmd = [sys.executable, "-m", "brain.serve.bench", "--model", "expert", "--gpu-model", "test_rand_mlp",
           "--robot", "planar2", "--key-dir", str(tmp_path / "keys"), "--models-dir", str(md),
           "--extra-pythonpath", str(pp), "--doubles-note", NOTE, "--out", out]
    pw = os.environ.get("BRAIN_SERVE_CHROMIUM_PYTHON")
    if pw:
        cmd += ["--chromium-python", pw]
    if not full:
        cmd.append("--quick")
    env = dict(os.environ, PYTHONPATH=str(pp))
    r = subprocess.run(cmd, cwd=str(HOST_SIM), env=env, capture_output=True, text=True, timeout=1800)
    print(r.stdout[-6000:], r.stderr[-3000:])
    assert r.returncode == 0
    latest = open(os.path.join(out, "latest")).read().strip()
    b = json.load(open(os.path.join(out, latest, "bench.json")))
    m = json.load(open(os.path.join(out, latest, "manifest.json")))
    assert m["result"] == "PASS" and m["kind"] == "bench" and "TEST DOUBLE" in m["notes"]
    labels = [row["label"] for row in b["rows"]]
    assert any("CUDA graphs" in x for x in labels) and any("gpu_contention" in x for x in labels)
    for row in b["rows"]:
        if "infer" in row:
            assert row["infer"]["p50_us"] and row["infer"]["p99_us"] and row["infer"]["max_us"]
