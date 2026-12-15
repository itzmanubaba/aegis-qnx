"""brain-train acceptance (contract §9): run with the GPU venv,

    cd host_sim && ../host_sim/.venv-gpu/bin/python -m pytest -m gpu tests/test_brain_train_gpu.py

torch is imported inside each test so that a deselected run in the main venv never imports it.
"""
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

pytestmark = pytest.mark.gpu

ROOT = Path(__file__).resolve().parents[2]
REG = ROOT / "models" / "registry.json"
NAME = "gen3_efast_v1"


def _entry():
    reg = json.loads(REG.read_text())
    assert reg["schema"] == "aegis.models.v1"
    return next(m for m in reg["models"] if m["name"] == NAME)


def _load():
    import torch
    from brain.train.arch import build

    e = _entry()
    net = build(e["arch"])
    net.load_state_dict(torch.load(ROOT / e["file"], map_location="cpu", weights_only=True))
    return e, net.eval()


def test_torch_runs_on_p100():
    import torch

    assert torch.cuda.is_available()
    assert torch.cuda.get_device_capability(0) == (6, 0)
    assert "sm_60" in torch.cuda.get_arch_list()
    a = torch.randn(512, 512, device="cuda:0")
    ref = a.cpu() @ a.cpu()
    assert (a @ a).cpu().sub(ref).abs().max().item() < 1e-2


def test_models_dir_small_and_registry_sha256_matches():
    total = sum(p.stat().st_size for p in (ROOT / "models").rglob("*") if p.is_file())
    assert total < 20 * 1024 * 1024
    e = _entry()
    assert hashlib.sha256((ROOT / e["file"]).read_bytes()).hexdigest() == e["sha256"]
    assert e["obs_dim"] == 40 and e["n"] == 7 and len(e["act_scale"]) == 7
    assert len(e["obs_mean"]) == len(e["obs_std"]) == 40
    for k in ("card", "eval", "ood"):
        assert (ROOT / e[k]).is_file(), e[k]


def test_torch_cuda_and_numpy_forward_agree():
    import torch
    from brain.train.arch import NumpyPolicy, PolicyHead, state_to_numpy

    e, net = _load()
    rng = np.random.default_rng(0)
    obs = (np.asarray(e["obs_mean"]) + rng.normal(size=(64, 40)) * np.asarray(e["obs_std"])).astype(np.float32)
    grav = rng.normal(size=(64, 7)).astype(np.float32)
    npol = NumpyPolicy(e["arch"], state_to_numpy(net.state_dict()), e["obs_mean"], e["obs_std"], e["act_scale"])
    want = np.stack([npol.torque(o, g) for o, g in zip(obs, grav)])
    head = PolicyHead(net.to("cuda:0"), e["obs_mean"], e["obs_std"], e["act_scale"])
    with torch.no_grad():
        got = head(torch.as_tensor(obs, device="cuda:0"), torch.as_tensor(grav, device="cuda:0")).cpu().numpy()
    np.testing.assert_allclose(got, want, rtol=1e-4, atol=1e-3)


def test_eval_reproduces_on_three_seeds():
    """Re-run the recorded nominal shielded episodes and compare with eval.json (CPU float64 forward)."""
    from brain.train import evaluate as EV
    from brain.train.arch import state_to_numpy

    e, net = _load()
    ev = json.loads((ROOT / e["eval"]).read_text())
    assert ev["sha256"] == e["sha256"]
    ood = json.loads((ROOT / e["ood"]).read_text())
    pp = {"arch": e["arch"], "layers": state_to_numpy(net.state_dict()), "obs_mean": e["obs_mean"],
          "obs_std": e["obs_std"], "act_scale": e["act_scale"]}
    for seed in (0, 1, 2):
        rec = next(r for r in ev["episodes"] if r["controller"] == "neural_shielded" and r["scenario"] == "nominal"
                   and r["seed"] == seed)
        got = EV.run_episode(dict(policy=pp, ood={"mu": ood["mu"], "prec": ood["prec"], "threshold": ood["threshold"]},
                                  controller="neural_shielded", scenario="nominal", seed=seed))
        for k in ("tip_rmse_mm", "joint_rmse_rad", "contact_force_mean_n", "intervention_frac", "violation_steps"):
            assert got[k] == pytest.approx(rec[k], rel=1e-3, abs=1e-6), (seed, k)
