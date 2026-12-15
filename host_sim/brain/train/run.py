"""Train the Gen3 eFAST neural policy: BC from the computed-torque expert, then DAgger with the shield in the loop.

    cd host_sim && flock -s /tmp/aegis-evidence.lock ../host_sim/.venv-gpu/bin/python -m brain.train.run

Outputs (contract §5.9 / §9 brain-train):
  models/<name>.pt, models/<name>.ood.json, models/<name>.md, models/registry.json
  codelab/evidence/brain-train/<run_id>/{env.json,train_log.jsonl,dagger.json,eval.json,curves.png,...}
"""
from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing as mp
import os
import platform
import secrets
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

HOST_SIM = Path(__file__).resolve().parents[2]
ROOT = HOST_SIM.parent
if str(HOST_SIM) not in sys.path:
    sys.path.insert(0, str(HOST_SIM))

from brain.train import evaluate as EV  # noqa: E402
from brain.train import gen3_env as E  # noqa: E402
from brain.train import rollouts as R  # noqa: E402
from brain.train.arch import build, state_to_numpy  # noqa: E402

FIELDS = ("obs", "tau_exp", "grav", "M", "Minv", "bias", "a_lo", "a_hi")


def git_sha() -> str:
    try:
        sha = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short=7", "HEAD"], capture_output=True,
                             text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain", "--untracked-files=no"],
                               capture_output=True, text=True).stdout.strip()
        return sha + ("-dirty" if dirty else "")
    except Exception:
        return "nogit"


def new_run_id() -> str:
    return f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{git_sha()}_{secrets.token_hex(2)}"


def sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def concat(parts: list[dict]) -> dict:
    return {k: np.concatenate([p[k] for p in parts if len(p[k])]) for k in FIELDS}


def policy_payload(arch, net, mean, std, scale) -> dict:
    return {"arch": arch, "layers": state_to_numpy(net.state_dict()), "obs_mean": mean, "obs_std": std,
            "act_scale": scale}


def train(net, data, val, scale, mean, std, epochs, lr, lam, device, log, tag, batch=4096, seed=0):
    import torch

    torch.manual_seed(seed)
    dev = torch.device(device)

    def T(a):
        return torch.as_tensor(a, dtype=torch.float32, device=dev)

    D = {k: T(v) for k, v in data.items()}
    V = {k: T(v) for k, v in val.items()}
    sc, mu, sd = T(scale), T(mean), T(std)
    net.to(dev)
    opt = torch.optim.Adam(net.parameters(), lr=lr)
    n = D["obs"].shape[0]
    steps_per = max(1, n // batch)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=epochs * steps_per, eta_min=lr * 0.05)

    def losses(B):
        u = net((B["obs"] - mu) / sd)
        th = torch.tanh(u)
        y = torch.clamp((B["tau_exp"] - B["grav"]) / sc, -1.0, 1.0)
        bc = ((th - y) ** 2).mean()
        tau = B["grav"] + sc * th
        Minv = B["Minv"].view(-1, E.N, E.N)
        Mm = B["M"].view(-1, E.N, E.N)
        ddq = torch.bmm(Minv, (tau - B["bias"]).unsqueeze(-1)).squeeze(-1)
        viol = torch.relu(ddq - B["a_hi"]) - torch.relu(B["a_lo"] - ddq)
        dtau = torch.bmm(Mm, viol.unsqueeze(-1)).squeeze(-1) / sc
        pen = (dtau**2).mean()
        return bc, pen

    for ep in range(epochs):
        t0 = time.time()
        net.train()
        perm = torch.randperm(n, device=dev)
        tot_bc = tot_pen = 0.0
        for i in range(steps_per):
            idx = perm[i * batch:(i + 1) * batch]
            B = {k: v[idx] for k, v in D.items()}
            bc, pen = losses(B)
            loss = bc + lam * pen
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
            sched.step()
            tot_bc += bc.item()
            tot_pen += pen.item()
        if dev.type == "cuda":
            torch.cuda.synchronize()
        dt = time.time() - t0
        net.eval()
        with torch.no_grad():
            vb, vp = [], []
            for i in range(0, V["obs"].shape[0], 65536):
                b, p = losses({k: v[i:i + 65536] for k, v in V.items()})
                vb.append(b.item())
                vp.append(p.item())
        rec = {"stage": tag, "epoch": ep, "n_train": int(n), "train_bc": tot_bc / steps_per,
               "train_pen": tot_pen / steps_per, "val_bc": float(np.mean(vb)), "val_pen": float(np.mean(vp)),
               "lr": sched.get_last_lr()[0], "epoch_s": dt}
        log(rec)
    return net


def bench_gpu_vs_cpu(arch, data, scale, mean, std, steps=60, batch=4096) -> dict:
    """Same training step on cuda:0 and on CPU (torch threads = 16) – AI1-06: say if GPU is not faster."""
    import torch

    res = {}
    for dev in ("cuda:0", "cpu"):
        if dev == "cpu":
            torch.set_num_threads(16)
        net = build(arch).to(dev)
        opt = torch.optim.Adam(net.parameters(), lr=1e-3)
        X = torch.as_tensor(data["obs"][: batch * 8], device=dev)
        Y = torch.as_tensor(np.clip((data["tau_exp"] - data["grav"])[: batch * 8] / scale, -1, 1), device=dev)
        mu = torch.as_tensor(mean, device=dev)
        sd = torch.as_tensor(std, device=dev)
        for warm in (True, False):
            t0 = time.time()
            for i in range(5 if warm else steps):
                j = i % 8
                loss = ((torch.tanh(net((X[j * batch:(j + 1) * batch] - mu) / sd)) - Y[j * batch:(j + 1) * batch]) ** 2).mean()
                opt.zero_grad()
                loss.backward()
                opt.step()
            if dev.startswith("cuda"):
                torch.cuda.synchronize()
            if not warm:
                res[dev] = {"steps": steps, "batch": batch, "s_per_step": (time.time() - t0) / steps}
    res["gpu_speedup"] = res["cpu"]["s_per_step"] / res["cuda:0"]["s_per_step"]
    # batch-1 inference latency (eager, fp32, synchronised, including H2D/D2H) – informational, brain-serve owns
    # the served path (CUDA graphs).
    lat = {}
    for dev in ("cuda:0", "cpu"):
        net = build(arch).to(dev).eval()
        x = np.zeros((1, len(mean)), np.float32)
        ts = []
        with torch.no_grad():
            for i in range(600):
                t0 = time.perf_counter_ns()
                out = net(torch.as_tensor(x, device=dev)).cpu().numpy()
                ts.append(time.perf_counter_ns() - t0)
        ts = np.asarray(ts[100:]) / 1000.0
        lat[dev] = {"p50_us": float(np.median(ts)), "p99_us": float(np.quantile(ts, 0.99)), "max_us": float(ts.max()),
                    "n": int(ts.size), "method": "perf_counter_ns around forward + .cpu(), batch 1, torch eager fp32"}
        del out
    res["batch1_latency"] = lat
    return res


def plot_curves(log_rows, dagger_rows, path: Path):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(1, 3, figsize=(15, 4.2))
    x = np.arange(len(log_rows))
    ax[0].plot(x, [r["train_bc"] for r in log_rows], label="train BC loss")
    ax[0].plot(x, [r["val_bc"] for r in log_rows], label="val BC loss")
    stages = [r["stage"] for r in log_rows]
    for i in range(1, len(stages)):
        if stages[i] != stages[i - 1]:
            ax[0].axvline(i, color="0.7", lw=0.8)
            ax[0].text(i, ax[0].get_ylim()[1] * 0.9, stages[i], fontsize=7, rotation=90)
    ax[0].set_yscale("log")
    ax[0].set_xlabel("epoch (all stages)")
    ax[0].set_title("Behaviour-cloning loss (normalised torque, per joint)")
    ax[0].legend()
    ax[1].plot(x, [r["train_pen"] for r in log_rows], label="train")
    ax[1].plot(x, [r["val_pen"] for r in log_rows], label="val")
    ax[1].set_yscale("log")
    ax[1].set_title("Intervention penalty (shield torque change)²")
    ax[1].legend()
    if dagger_rows:
        rr = [d["round"] for d in dagger_rows]
        ax[2].plot(rr, [d["rollout_interv_frac"] for d in dagger_rows], "o-", label="shield intervention fraction")
        ax[2].plot(rr, [d["rollout_tau_dev_norm"] for d in dagger_rows], "s-", label="|policy - expert| / act_scale")
        ax[2].set_xlabel("DAgger round (policy rollouts, shield in loop)")
        ax[2].legend()
        ax[2].set_title("DAgger rollouts")
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="gen3_efast_v1")
    ap.add_argument("--arch", default="mlp:40-256-256-256-7:elu")
    ap.add_argument("--episodes", type=int, default=2400)
    ap.add_argument("--episode-steps", type=int, default=1000)
    ap.add_argument("--every", type=int, default=2)
    ap.add_argument("--dagger-rounds", type=int, default=4)
    ap.add_argument("--dagger-episodes", type=int, default=800)
    ap.add_argument("--epochs", type=int, default=40)
    ap.add_argument("--dagger-epochs", type=int, default=15)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--lam", type=float, default=0.05, help="intervention penalty weight")
    ap.add_argument("--workers", type=int, default=min(40, (os.cpu_count() or 8) - 6))
    ap.add_argument("--device", default="cuda:0")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--eval-seeds", default="0,1,2")
    ap.add_argument("--models-dir", default=str(ROOT / "models"))
    ap.add_argument("--evidence-root", default=str(ROOT / "codelab" / "evidence" / "brain-train"))
    ap.add_argument("--no-register", action="store_true")
    args = ap.parse_args(argv)

    import torch

    run_id = new_run_id()
    ev_dir = Path(args.evidence_root) / run_id
    ev_dir.mkdir(parents=True, exist_ok=True)
    models = Path(args.models_dir)
    models.mkdir(parents=True, exist_ok=True)
    logf = open(ev_dir / "train_log.jsonl", "w")
    log_rows: list[dict] = []

    def log(rec):
        rec = {"t_wall": time.time(), **rec}
        log_rows.append(rec)
        logf.write(json.dumps(rec) + "\n")
        logf.flush()
        print(json.dumps(rec), flush=True)

    t_start = time.time()
    env = {"run_id": run_id, "argv": sys.argv, "args": vars(args), "python": platform.python_version(),
           "torch": torch.__version__, "torch_cuda": torch.version.cuda, "mujoco": __import__("mujoco").__version__,
           "cuda_available": torch.cuda.is_available(), "arch_list": torch.cuda.get_arch_list(),
           "menagerie_dir": str(E.menagerie_dir()), "menagerie_commit": E.MENAGERIE_COMMIT,
           "gen3_xml_sha256": sha256_file(E.menagerie_dir() / "gen3.xml"),
           "cudnn_benchmark": False, "deterministic_eval": "numpy float64 CPU forward"}
    if torch.cuda.is_available():
        env.update(gpu_name=torch.cuda.get_device_name(0), capability=list(torch.cuda.get_device_capability(0)))
        try:
            env["nvidia_smi"] = subprocess.run(["nvidia-smi", "--query-gpu=index,name,driver_version,persistence_mode,"
                                                "compute_mode", "--format=csv,noheader"], capture_output=True,
                                               text=True).stdout.strip().splitlines()
        except Exception:
            pass
    torch.backends.cudnn.benchmark = False

    ctx = mp.get_context("spawn")
    pool = ctx.Pool(args.workers)
    sim0 = E.Sim()
    env["a_brake_used"] = sim0.sp.a_brake.tolist()
    env["reference_period_s"] = sim0.ref.period
    env["windows_w"] = E.scan_windows()

    # ---- Stage 0: expert data (DART noise) ------------------------------------------------------------------
    prelim_scale = 0.1 * E.TAU_MAX
    jobs = [dict(seed=args.seed * 1_000_000 + i, steps=args.episode_steps, every=args.every, act_scale=prelim_scale,
                 dart_sigma=[0.0, 0.1, 0.3][i % 3], near_limit_p=0.35, shove_p=0.3) for i in range(args.episodes)]
    t0 = time.time()
    parts = pool.map(R.rollout, jobs, chunksize=4)
    env["stage0_rollout_s"] = time.time() - t0
    rng = np.random.default_rng(args.seed)
    is_val = rng.random(len(parts)) < 0.05
    data = concat([p for p, v in zip(parts, is_val) if not v])
    val = concat([p for p, v in zip(parts, is_val) if v])
    env["stage0_samples"] = int(data["obs"].shape[0])
    env["stage0_interv_frac_expert"] = float(np.mean([p["meta"]["interv_frac"] for p in parts]))
    env["stage0_near_limit_episodes"] = int(sum(p["meta"]["near_limit"] for p in parts))

    resid = np.abs(data["tau_exp"] - data["grav"])
    act_scale = np.clip(np.quantile(resid, 0.99, axis=0), 2.0, E.TAU_MAX).astype(np.float32)
    obs_mean = data["obs"].mean(0).astype(np.float32)
    obs_std = np.maximum(data["obs"].std(0), 1e-3).astype(np.float32)
    obs_mean[-4:], obs_std[-4:] = 0.0, 1.0                                    # one-hot passes through
    env["act_scale"] = act_scale.tolist()
    env["resid_quantiles"] = {q: np.quantile(resid, q, axis=0).tolist() for q in (0.5, 0.9, 0.99)}

    if torch.cuda.is_available() and args.device.startswith("cuda"):
        env["bench"] = bench_gpu_vs_cpu(args.arch, data, act_scale, obs_mean, obs_std)
        print("bench", json.dumps(env["bench"]), flush=True)

    net = build(args.arch)
    t0 = time.time()
    net = train(net, data, val, act_scale, obs_mean, obs_std, args.epochs, args.lr, args.lam, args.device, log,
                "bc", seed=args.seed)
    env["bc_train_s"] = time.time() - t0

    # ---- DAgger rounds with the shield in the loop -----------------------------------------------------------
    dagger_rows = []
    betas = np.linspace(0.5, 0.0, args.dagger_rounds) if args.dagger_rounds > 1 else [0.0]
    for r, beta in enumerate(betas):
        pp = policy_payload(args.arch, net.cpu(), obs_mean, obs_std, act_scale)
        jobs = [dict(seed=args.seed * 1_000_000 + 100_000 * (r + 1) + i, steps=args.episode_steps, every=args.every,
                     act_scale=act_scale, policy=pp, beta=float(beta), near_limit_p=0.35, shove_p=0.3, shield=True)
                for i in range(args.dagger_episodes)]
        t0 = time.time()
        new = pool.map(R.rollout, jobs, chunksize=2)
        dt = time.time() - t0
        nd = concat(new)
        # how far the *executed* policy is from the expert on its own states (beta-mixed steps included)
        with torch.no_grad():
            u = net(torch.as_tensor((nd["obs"] - obs_mean) / obs_std))
            pred = nd["grav"] + act_scale * np.tanh(u.numpy())
        row = {"round": r + 1, "beta": float(beta), "episodes": len(new), "samples": int(nd["obs"].shape[0]),
               "rollout_interv_frac": float(np.mean([p["meta"]["interv_frac"] for p in new])),
               "rollout_tau_dev_norm": float(np.mean(np.abs(pred - nd["tau_exp"]) / act_scale)), "rollout_s": dt}
        dagger_rows.append(row)
        print("dagger", json.dumps(row), flush=True)
        data = {k: np.concatenate([data[k], nd[k]]) for k in FIELDS}
        net = train(net, data, val, act_scale, obs_mean, obs_std, args.dagger_epochs, args.lr * 0.5, args.lam,
                    args.device, log, f"dagger{r + 1}", seed=args.seed + r + 1)
    net = net.cpu().eval()

    # ---- save ----------------------------------------------------------------------------------------------
    wpath = models / f"{args.name}.pt"
    torch.save(net.state_dict(), wpath)
    w_sha = sha256_file(wpath)
    zfit = (data["obs"][:: max(1, data["obs"].shape[0] // 400_000)] - obs_mean) / obs_std
    ood, d_train = EV.OOD.fit(zfit.astype(np.float64))
    ood_rec = {"schema": "aegis.ood.v1", "kind": "mahalanobis(normalised obs)", "mu": ood.mu.tolist(),
               "prec": ood.prec.tolist(), "threshold": ood.threshold, "threshold_quantile": 0.995,
               "train_d_quantiles": {q: float(np.quantile(d_train, q)) for q in (0.5, 0.9, 0.99, 0.995)}}
    (models / f"{args.name}.ood.json").write_text(json.dumps(ood_rec))

    # ---- evaluation ----------------------------------------------------------------------------------------
    pp = policy_payload(args.arch, net, obs_mean, obs_std, act_scale)
    ood_job = {"mu": ood.mu, "prec": ood.prec, "threshold": ood.threshold}
    seeds = [int(s) for s in args.eval_seeds.split(",")]
    plan = [(c, "nominal") for c in ("neural_shielded", "neural_raw", "expert")]
    plan += [(c, s) for s in ("payload", "shove") for c in ("neural_shielded", "expert")]
    plan += [(c, f"ood_goal:{g}") for g in E.OOD_GOALS_W for c in ("neural_shielded", "neural_raw", "expert")]
    plan += [(c, f"adv_obs:{e}") for e in (0.05, 0.2) for c in ("neural_shielded", "neural_raw")]
    ejobs = [dict(policy=pp, ood=ood_job, controller=c, scenario=s, seed=sd) for c, s in plan for sd in seeds]
    t0 = time.time()
    results = pool.map(EV.run_episode, ejobs, chunksize=1)
    nl = pool.map(EV.near_limit_job, [dict(policy=pp, seed=1000 + i, n=500) for i in range(40)])
    env["eval_s"] = time.time() - t0
    pool.close()
    pool.join()
    eval_doc = {"schema": "aegis.brain.eval.v1", "run_id": run_id, "model": args.name, "sha256": w_sha,
                "seeds": seeds, "aggregate": EV.aggregate(results), "episodes": results,
                "near_limit": EV.summarise_near_limit(nl), "ood_threshold": ood.threshold,
                "notes": ["Joint-box shield is the training-side numpy copy of contract §4.2; task rows (head no-go, "
                          "SSM, force rows) are QNX-side and NOT in this evaluation.",
                          "Patient = soft-box/sphere proxy; windows approximate (see gen3_env.DEFAULT_WINDOWS_W)."]}
    (ev_dir / "eval.json").write_text(json.dumps(eval_doc, indent=1))
    (ev_dir / "dagger.json").write_text(json.dumps(dagger_rows, indent=1))
    plot_curves(log_rows, dagger_rows, ev_dir / "curves.png")
    env["total_s"] = time.time() - t_start
    env["weights_sha256"] = w_sha
    env["n_params"] = int(sum(p.numel() for p in net.parameters()))
    env["final_train_samples"] = int(data["obs"].shape[0])
    (ev_dir / "env.json").write_text(json.dumps(env, indent=1, default=float))

    if not args.no_register:
        reg_path = models / "registry.json"
        reg = json.loads(reg_path.read_text()) if reg_path.exists() else {"schema": "aegis.models.v1", "models": []}
        entry = {"name": args.name, "file": f"models/{args.name}.pt", "sha256": w_sha, "arch": args.arch,
                 "obs_dim": E.OBS_DIM, "n": E.N, "robot": "gen3", "act_scale": act_scale.tolist(),
                 "obs_mean": obs_mean.tolist(), "obs_std": obs_std.tolist(), "card": f"models/{args.name}.md",
                 "eval": str((ev_dir / "eval.json").relative_to(ROOT)), "trained_run": run_id,
                 "ood": f"models/{args.name}.ood.json", "head": "tau_ai = gravity(q) + act_scale * tanh(net((obs - obs_mean)/obs_std))",
                 "label": f"NEURAL POLICY ({args.arch}, sha256:{w_sha[:12]}) on GPU 0"}
        reg["models"] = [m for m in reg["models"] if m["name"] != args.name] + [entry]
        reg_path.write_text(json.dumps(reg, indent=1) + "\n")
    print("RUN", run_id, "weights", w_sha, "evidence", ev_dir, flush=True)
    return run_id


if __name__ == "__main__":
    main()
