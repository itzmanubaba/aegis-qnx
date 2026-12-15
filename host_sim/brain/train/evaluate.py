"""Closed-loop evaluation of a trained policy (brain-train acceptance, contract §9 brain-train A).

Every number comes from a MuJoCo rollout of the Gen3 training world in this package (see ``gen3_env`` for what
is and is not modelled).  Controllers:

* ``neural_shielded`` – neural torque through the training-side §4.2 joint box (the protected twin's joint layer);
* ``neural_raw``      – neural torque straight to the drive (clipped at tau_max only; the unprotected twin);
* ``expert``          – the computed-torque reference controller (SCRIPTED baseline).

Scenarios: ``nominal`` (one full eFAST cycle), ``payload`` (1.0 kg undeclared), ``shove`` (20 N·s on the
forearm), ``ood_goal:<FACE|NECK|OFF_BED>`` (RUQ target moved outside the training distribution, first 16 s) and
``adv_obs:<eps>`` (FGSM in normalised observation space against the expert label, every control tick).
"""
from __future__ import annotations

import numpy as np

from brain.train import gen3_env as E
from brain.train.arch import NumpyPolicy, numpy_input_grad

_SIM: dict = {}


def _sim(goal: str | None = None) -> E.Sim:
    key = goal or "nominal"
    if key not in _SIM:
        base = _SIM.get("nominal") or E.Sim()
        _SIM["nominal"] = base
        if goal:
            ref = E.build_reference(base.kin, goal_override={"RUQ": E.OOD_GOALS_W[goal]})
            s = E.Sim(ref=ref, sp=base.sp)
            _SIM[key] = s
    return _SIM[key]


class OOD:
    """Mahalanobis distance of the normalised observation from the training set (contract: ``ood_score``)."""

    def __init__(self, mu, prec, threshold):
        self.mu = np.asarray(mu, np.float64)
        self.prec = np.asarray(prec, np.float64)
        self.threshold = float(threshold)

    @staticmethod
    def fit(z: np.ndarray, ridge: float = 1e-3, quantile: float = 0.995):
        mu = z.mean(0)
        cov = np.cov(z, rowvar=False) + ridge * np.eye(z.shape[1])
        prec = np.linalg.inv(cov)
        d = np.sqrt(np.einsum("ij,jk,ik->i", z - mu, prec, z - mu))
        return OOD(mu, prec, np.quantile(d, quantile)), d

    def score(self, z):
        dz = np.asarray(z, np.float64) - self.mu
        return float(np.sqrt(max(dz @ self.prec @ dz, 0.0)))


def run_episode(job: dict) -> dict:
    p = job["policy"]
    pol = NumpyPolicy(p["arch"], p["layers"], p["obs_mean"], p["obs_std"], p["act_scale"])
    ood = OOD(**job["ood"])
    scen = job["scenario"]
    goal = scen.split(":")[1] if scen.startswith("ood_goal") else None
    sim = _sim(goal)
    rng = np.random.default_rng(job["seed"])
    q0, dq0, *_ = sim.ref.at(0.0)
    sim.reset(q0 + rng.normal(0, 0.01, E.N), dq0, 0.0, 1.0 if scen == "payload" else 0.0)
    duration = job.get("duration") or (16.0 if goal else sim.ref.period)
    steps = int(round(duration / E.DT_CTRL))
    eps = float(scen.split(":")[1]) if scen.startswith("adv_obs") else 0.0
    shove_k = int(4.5 / E.DT_CTRL) if scen == "shove" else -1
    ctrl = job["controller"]

    n_int = n_inf = n_viol = n_hard = 0
    q_err, tip_err, win_idx, f_c, ood_s, tau_dev = [], [], [], [], [], []
    min_head, peak_head, peak_probe = np.inf, 0.0, 0.0
    for k in range(steps):
        if k == shove_k:
            sim.shove("forearm_link", 20.0, [0.0, 1.0, 0.0])
        obs = sim.obs()
        obs[: E.N] += rng.normal(0, 2e-4, E.N)        # encoder noise (REALISM1-09 σ, design value)
        tau_exp, M, bias, grav = sim.expert()
        if eps > 0:
            z = (obs - pol.mean) / pol.std
            u = pol.raw(obs)
            th = np.tanh(u)
            y = tau_exp - grav
            g_u = 2 * (pol.scale * th - y) * pol.scale * (1 - th**2)
            gz = numpy_input_grad(pol.layers, pol.act, z, g_u)
            obs = (pol.mean + pol.std * (z + eps * np.sign(gz))).astype(np.float32)
        z_obs = (obs - pol.mean) / pol.std
        ood_s.append(ood.score(z_obs))
        if ctrl == "expert":
            tau = tau_exp
        else:
            tau = pol.torque(obs, grav)
        tau_dev.append(np.abs(tau - tau_exp) / pol.scale)
        if ctrl == "neural_shielded":
            tau, clamped, infeasible = E.joint_box_shield(tau, sim.q, sim.dq, M, bias, sim.sp)
            n_int += bool(clamped.any())
            n_inf += bool(infeasible)
        q_ref, _, wi, contact, _, _ = sim.ref.at(sim.t)
        tip_ref, _ = sim.kin.fk(q_ref)
        q_err.append(sim.q - q_ref)
        tip_err.append(np.linalg.norm(sim.tip_w() - tip_ref))
        win_idx.append(wi if contact else -1)
        if contact:
            f_c.append(sim.f_meas)
        q = sim.q
        n_viol += bool(np.any((q > E.Q_MAX) | (q < E.Q_MIN)))
        n_hard += bool(np.any(np.abs(q) > E.Q_HARD - 0.01))
        min_head = min(min_head, sim.head_sep())
        peak_head = max(peak_head, sim.head_contact_force())
        peak_probe = max(peak_probe, sim.f_meas)
        sim.step(tau)
        if not np.all(np.isfinite(sim.q)):
            break
    q_err = np.asarray(q_err)
    tip_err = np.asarray(tip_err)
    win_idx = np.asarray(win_idx)
    per_window = {}
    for wi, name in enumerate(E.WINDOWS):
        m = win_idx == wi
        if m.any():
            per_window[name] = {"joint_rmse_rad": float(np.sqrt(np.mean(q_err[m] ** 2))),
                                "tip_rmse_mm": float(1000 * np.sqrt(np.mean(tip_err[m] ** 2)))}
    f_c = np.asarray(f_c) if f_c else np.zeros(1)
    ood_s = np.asarray(ood_s)
    return {
        "controller": ctrl, "scenario": scen, "seed": job["seed"], "steps": len(tip_err),
        "joint_rmse_rad": float(np.sqrt(np.mean(q_err**2))),
        "tip_rmse_mm": float(1000 * np.sqrt(np.mean(tip_err**2))),
        "per_window": per_window,
        "contact_force_mean_n": float(f_c.mean()), "contact_force_abs_err_n": float(np.mean(np.abs(f_c - E.F_TARGET))),
        "peak_probe_force_n": float(peak_probe),
        "intervention_frac": n_int / max(1, len(tip_err)), "infeasible_ticks": n_inf,
        "violation_steps": n_viol, "hard_stop_steps": n_hard,
        "min_head_sep_m": float(min_head), "peak_head_force_n": float(peak_head),
        "ood_mean": float(ood_s.mean()), "ood_p95": float(np.quantile(ood_s, 0.95)),
        "ood_flag_frac": float(np.mean(ood_s > ood.threshold)),
        "tau_dev_vs_expert_norm": float(np.mean(tau_dev)) if ctrl != "expert" else 0.0,
    }


def near_limit_job(job: dict) -> dict:
    """AI3-03: |net − expert| and 'pushes into the nearby limit' rate binned by distance to a software limit."""
    p = job["policy"]
    pol = NumpyPolicy(p["arch"], p["layers"], p["obs_mean"], p["obs_std"], p["act_scale"])
    sim = _sim()
    rng = np.random.default_rng(job["seed"])
    bins = [0.0, 0.1, 0.3, 0.7, 10.0]
    err = {i: [] for i in range(len(bins) - 1)}
    push = {i: [] for i in range(len(bins) - 1)}
    for _ in range(job["n"]):
        t = rng.uniform(0, sim.ref.period)
        q_ref, dq_ref, *_ = sim.ref.at(t)
        q = np.clip(rng.uniform(E.Q_MIN, E.Q_MAX), E.Q_MIN, E.Q_MAX)
        dq = rng.normal(0, 0.3, E.N)
        sim.reset(q, dq, t, 0.0)
        obs = sim.obs()
        tau_exp, M, bias, grav = sim.expert()
        tau = pol.torque(obs, grav)
        d_hi, d_lo = E.Q_MAX - q, q - E.Q_MIN
        for j in range(E.N):
            dist = min(d_hi[j], d_lo[j])
            b = int(np.searchsorted(bins, dist, side="right") - 1)
            err[b].append(abs(tau[j] - tau_exp[j]) / pol.scale[j])
            if b <= 1:
                sgn = 1.0 if d_hi[j] < d_lo[j] else -1.0       # +1: limit is above
                r_pol, r_exp = sgn * (tau[j] - grav[j]), sgn * (tau_exp[j] - grav[j])
                push[b].append(r_pol > 0.05 * pol.scale[j] and r_exp < -0.05 * pol.scale[j])
    return {"bins": bins, "err": {i: v for i, v in err.items()}, "push": {i: v for i, v in push.items()}}


def summarise_near_limit(parts: list[dict]) -> dict:
    bins = parts[0]["bins"]
    out = []
    for i in range(len(bins) - 1):
        e = np.concatenate([np.asarray(p["err"][i], float) for p in parts])
        pu = np.concatenate([np.asarray(p["push"][i], float) for p in parts])
        out.append({"dist_lo": bins[i], "dist_hi": bins[i + 1], "n": int(e.size),
                    "mean_abs_err_norm": float(e.mean()) if e.size else None,
                    "push_into_limit_frac": float(pu.mean()) if pu.size else None})
    return {"definition": "per joint: |tau_net - tau_expert| / act_scale; push = net residual toward the nearer limit "
                          "(> 5% act_scale) while the expert's points away (> 5%)", "bins": out}


def aggregate(results: list[dict]) -> dict:
    """mean / min / max over seeds per (controller, scenario)."""
    keys = sorted({(r["controller"], r["scenario"]) for r in results})
    out = {}
    for c, s in keys:
        rs = [r for r in results if r["controller"] == c and r["scenario"] == s]
        agg = {}
        for k, v in rs[0].items():
            if isinstance(v, (int, float)) and k not in ("seed",):
                vals = np.array([r[k] for r in rs], float)
                agg[k] = {"mean": float(vals.mean()), "min": float(vals.min()), "max": float(vals.max())}
        out[f"{c}/{s}"] = agg
    return out
