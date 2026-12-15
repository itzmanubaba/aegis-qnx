"""Rollout workers: expert (DART-noised) data and DAgger rollouts with the joint-box shield in the loop.

Every recorded sample is labelled by the clean expert at the *visited* state (DAgger), together with what the
intervention penalty needs: M, M⁻¹, bias, gravity and the shield's acceleration bounds at that state.
Workers use numpy only (no torch, no CUDA), so a pool can be spawned next to a CUDA trainer.
"""
from __future__ import annotations

import numpy as np

from brain.train import gen3_env as E
from brain.train.arch import NumpyPolicy

_SIM: dict = {}
LINKS = ("half_arm_1_link", "half_arm_2_link", "forearm_link", "spherical_wrist_1_link", "bracelet_link")


def _sim() -> E.Sim:
    if "s" not in _SIM:
        _SIM["s"] = E.Sim()
    return _SIM["s"]


def sample_init(sim: E.Sim, rng: np.random.Generator, near_limit_p: float):
    """Initial state: on/near the reference, or with 1-2 joints within 0.3 rad of a software limit (AI3-03)."""
    for _ in range(20):
        t0 = rng.uniform(0, sim.ref.period)
        q_ref, dq_ref, *_ = sim.ref.at(t0)
        sigma = rng.choice([0.02, 0.1, 0.25, 0.5])
        q = q_ref + rng.normal(0, sigma, E.N)
        near = rng.random() < near_limit_p
        if near:
            for j in rng.choice(E.N, size=rng.integers(1, 3), replace=False):
                if rng.random() < 0.5:
                    q[j] = E.Q_MAX[j] - rng.uniform(0.0, 0.3)
                else:
                    q[j] = E.Q_MIN[j] + rng.uniform(0.0, 0.3)
        q = np.clip(q, E.Q_MIN, E.Q_MAX)
        dq = dq_ref + rng.normal(0, rng.choice([0.05, 0.3, 0.6]), E.N)
        payload = rng.uniform(0, E.PAYLOAD_MAX_KG) if rng.random() < 0.7 else 0.0
        sim.reset(q, dq, t0, payload)
        if sim.min_penetration() > -0.01:
            return t0, near, payload
    q_ref, dq_ref, *_ = sim.ref.at(0.0)
    sim.reset(q_ref, dq_ref, 0.0, 0.0)
    return 0.0, False, 0.0


def rollout(job: dict) -> dict:
    sim = _sim()
    rng = np.random.default_rng(job["seed"])
    steps, every = job["steps"], job["every"]
    act_scale = np.asarray(job["act_scale"])
    pol = None
    if job.get("policy") is not None:
        p = job["policy"]
        pol = NumpyPolicy(p["arch"], p["layers"], p["obs_mean"], p["obs_std"], p["act_scale"])
    t0, near, payload = sample_init(sim, rng, job.get("near_limit_p", 0.35))
    shove_at = rng.uniform(0.2, 0.8) * steps if rng.random() < job.get("shove_p", 0.3) else -1
    rec = {k: [] for k in ("obs", "tau_exp", "grav", "M", "Minv", "bias", "a_lo", "a_hi", "intervened")}
    n_interv = 0
    for k in range(steps):
        if k == int(shove_at):
            body = LINKS[rng.integers(len(LINKS))]
            d = rng.normal(size=3)
            sim.shove(body, rng.uniform(1, 30), d / np.linalg.norm(d))
        obs = sim.obs()
        tau_exp, M, bias, grav = sim.expert()
        if pol is not None and rng.random() >= job.get("beta", 0.0):
            tau_cmd = pol.torque(obs, grav)
        else:
            tau_cmd = tau_exp + rng.normal(0, job.get("dart_sigma", 0.0), E.N) * act_scale
        tau_safe, clamped, _ = E.joint_box_shield(tau_cmd, sim.q, sim.dq, M, bias, sim.sp)
        interv = bool(clamped.any())
        n_interv += interv
        if k % every == 0:
            a_lo, a_hi = E.box_bounds(sim.q, sim.dq, sim.sp)
            rec["obs"].append(obs)
            rec["tau_exp"].append(tau_exp)
            rec["grav"].append(grav)
            rec["M"].append(M.ravel())
            rec["Minv"].append(np.linalg.inv(M).ravel())
            rec["bias"].append(bias)
            rec["a_lo"].append(a_lo)
            rec["a_hi"].append(a_hi)
            rec["intervened"].append(interv)
        sim.step(tau_safe if job.get("shield", True) else tau_cmd)
        if not np.all(np.isfinite(sim.q)):
            break
    out = {k: np.asarray(v, np.float32) for k, v in rec.items()}
    out["meta"] = {"seed": job["seed"], "t0": t0, "near_limit": near, "payload": payload,
                   "interv_frac": n_interv / max(1, steps)}
    return out
