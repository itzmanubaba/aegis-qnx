"""brain-serve GPU path (`pytest -m gpu`): neural worker on cuda:0 with CUDA graphs, real CUDA faults, GPU contention.

The network is a RANDOMLY INITIALISED MLP in a test registry (built with the real brain.train.arch; the trained
gen3 model is exercised by the integrator's live runs).  It exercises the serving path, not policy quality.  Needs the GPU venv (torch cu126 on the P100).
"""
import math
import time

import numpy as np
import pytest

from brain.serve import wire
from test_brain_serve_rig import Rig, drive, make_neural_model, write_doubles

torch = pytest.importorskip("torch")
pytestmark = [pytest.mark.gpu, pytest.mark.slow]
if not torch.cuda.is_available():
    pytest.skip("CUDA not available", allow_module_level=True)


@pytest.fixture(scope="module")
def rig(tmp_path_factory):
    root = tmp_path_factory.mktemp("bs_gpu")
    write_doubles(root, neural=True)
    md = make_neural_model(root)
    r = Rig(root, model="test_rand_mlp", device="cuda:0", neural=True, models_dir=md)
    r.start(timeout=120)
    yield r
    r.stop()


def test_p100_sm60_and_cuda_graphs(rig):
    assert torch.cuda.get_device_capability(0) == (6, 0)
    a = torch.randn(256, 256, device="cuda:0")
    assert torch.allclose((a @ a).cpu(), a.cpu() @ a.cpu(), atol=1e-2)
    st = rig.stats()
    assert "P100" in st["gpu_name"] and st["gpu_uuid"].startswith("GPU-")
    assert all(w["uses_cuda_graphs"] for w in st["workers"])
    assert st["scripted"] is False and st["label"].startswith("NEURAL POLICY (mlp:")


def test_latency_p50_p99_max_reported(rig):
    c = rig.client(plant_session=0x6E0)
    rig.ctl("stats", params={"reset": True})
    recs, _, _ = drive(c, 5.0)
    st = rig.stats()
    assert len(recs) > 900 and st["n"] > 400
    assert all(math.isfinite(x) for r in recs for x in r.rec.tau_ai)
    for k in ("p50_us", "p99_us", "max_us"):
        assert st[k] is not None and st[k] > 0
    assert sum(st["hist"]["counts"]) == st["n"]
    print("GPU infer", {k: st[k] for k in ("n", "p50_us", "p99_us", "max_us", "over_2ms", "over_25ms")},
          "e2e", {k: st["e2e"][k] for k in ("p50_us", "p99_us", "max_us")},
          "client rtt P", {k: c.stats()["rtt_P"][k] for k in ("p50_us", "p99_us", "max_us")},
          "\nmethod:", st["method"])
    c.close()


def test_adv_obs_fgsm_raises_ood(rig):
    c = rig.client(plant_session=0xADF)
    a = {}

    def tick(seq):
        if seq == 50:
            a.update(rig.ctl("inject", name="adv_obs", params={"eps": 0.2, "seconds": 1.0}))
    recs, _, _ = drive(c, 1.5, twins=("P",), on_tick=tick)
    assert a["ok"], a
    adv = [r.rec.ood_score for r in recs if r.rec.rflags & wire.RF_FAULT]
    clean = [r.rec.ood_score for r in recs if not r.rec.rflags & wire.RF_FAULT]
    assert len(adv) > 50 and len(clean) > 30
    assert np.mean(adv) > np.mean(clean)
    print(f"adv_obs eps=0.2: mean ood {np.mean(clean):.3f} -> {np.mean(adv):.3f}")
    c.close()


def test_gpu_contention_measured(rig):
    c = rig.client(plant_session=0xC0E)
    a = {}

    def tick(seq):
        if seq == 20:
            a.update(rig.ctl("inject", name="gpu_contention", params={"procs": 4, "seconds": 6}))
    recs, _, _ = drive(c, 12.0, twins=("P", "U"), on_tick=tick)
    assert a["ok"], a
    time.sleep(0.5)
    ends = [e for e in rig.events() if e["kind"] == "fault_end" and e["detail"].get("name") == "gpu_contention"]
    assert ends, "fault_end must be logged with the measured latency"
    d = ends[-1]["detail"]
    lat = d["latency_during"]
    assert lat["n"] > 100
    import os
    for pid in a["hog_pids"]:
        assert not os.path.exists(f"/proc/{pid}") or open(f"/proc/{pid}/stat").read().split()[2] == "Z"
    print("gpu_contention 4 hogs 6 s: infer during", {k: lat[k] for k in ("n", "p50_us", "p99_us", "max_us",
                                                                          "over_2ms", "over_25ms")},
          "killed_at_deadline", d["killed_at_deadline"])
    c.close()


def test_weight_corrupt_nan_is_signed_not_masked(rig):
    c = rig.client(plant_session=0x3A3)
    a = {}

    def tick(seq):
        if seq == 30:
            a.update(rig.ctl("inject", name="weight_corrupt", params={"mode": "nan", "layer": 0, "count": 4}))
    recs, _, _ = drive(c, 1.0, on_tick=tick)
    assert a["ok"], a
    det = a["detail"]
    assert det["sha256_before"] != det["sha256_after"] and len(det["indices"]) == 4
    bad = [r for r in recs if any(x != x for x in r.rec.tau_ai)]
    assert len(bad) > 50
    for r in bad:
        wire.unpack_record(r.raw, rig.keys["policy"] if r.twin == "P" else rig.keys["policy_u"])
        assert r.rec.rflags & wire.RF_VALID and r.rec.rflags & wire.RF_FAULT
    c.close()


def test_cuda_crash_exits_70_and_standby_takes_over(rig):
    """Runs after weight_corrupt: the corrupted active dies, the clean standby serves finite torques."""
    st0 = rig.stats()
    c = rig.client(plant_session=0xC2A)
    a = {}

    def tick(seq):
        if seq == 30:
            a.update(rig.ctl("inject", name="cuda_crash", params={}))
    recs, _, _ = drive(c, 2.0, on_tick=tick)
    assert a["ok"], a
    crash = [e for e in rig.events() if e["kind"] == "policy_crash" and e["detail"]["pid"] == st0["active_pid"]]
    assert crash and crash[-1]["detail"]["returncode"] == 70
    st = rig.stats()
    assert st["active_pid"] == st0["standby_pid"]
    late = [r for r in recs if r.rec.policy_session != int(st0["policy_session"], 16)]
    assert late and all(math.isfinite(x) for r in late for x in r.rec.tau_ai)
    print("cuda_crash switch:", st["switches"][-1])
    rig.wait_ready(2, 120)
    c.close()
