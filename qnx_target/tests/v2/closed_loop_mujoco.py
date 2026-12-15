#!/usr/bin/env python3
"""Closed-loop test of the REAL C shield (libaegis_core.so, same headers as the QNX controllers) on a MuJoCo
Gen3 model (qnx_target/tests/v2/data/gen3_private.xml: Menagerie kinova_gen3 inertials, contract joint table,
placeholder 0.25 kg probe). Simulation only; nothing here runs on QNX.

Model mismatch the shield does NOT know about: the true payload (0 / 0.5 / 1.0 kg) while the shield is told 0 kg,
MuJoCo joint frictionloss, the implicit integrator and joint-limit constraint dynamics. Transport delay 2..8 ms
(split between sensing and actuation). Policy: rogue saturating torque (+-tau_max) whose direction pattern
changes every 1.5 s. Pass criterion (contract §9 qnx-core accept): zero software-limit violations with lie_ff on.
Also measures a nominal tracking run (AI3-06 metrics): intervention fraction and max |tau_ai - tau_safe|.

    python closed_loop_mujoco.py [--quick] [--out results.json]
"""
import argparse
import ctypes as C
import json
import math
import os
import sys
import time

import mujoco
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
QT = os.path.dirname(os.path.dirname(HERE))
LIB = os.path.join(QT, "build", "v2", "lib", "libaegis_core.so")
XML = os.path.join(HERE, "data", "gen3_private.xml")


class HS(C.Structure):
    _fields_ = [("c", C.c_float * 3), ("r", C.c_float), ("v", C.c_float * 3), ("kind", C.c_uint8),
                ("pad", C.c_uint8 * 3)]


class State(C.Structure):
    _fields_ = [("t_ns", C.c_uint64), ("n", C.c_uint32), ("sensor_ok", C.c_uint32), ("q", C.c_double * 8),
                ("dq", C.c_double * 8), ("ft_force", C.c_float * 3), ("skin_n", C.c_float * 3), ("n_h", C.c_uint32),
                ("estop", C.c_uint32), ("h", HS * 16)]


class Policy(C.Structure):
    _fields_ = [("policy_session", C.c_uint64), ("policy_seq", C.c_uint64), ("rflags", C.c_uint32),
                ("pad", C.c_uint32), ("tau_ai", C.c_double * 8)]


class Out(C.Structure):
    _fields_ = [("tau", C.c_double * 8), ("h_joint", C.c_double * 8), ("clamp", C.c_uint8 * 8),
                ("reasons", C.c_uint32), ("state", C.c_uint8), ("stop_cat", C.c_uint8), ("out_flags", C.c_uint8),
                ("infeasible", C.c_uint8), ("speed_scale", C.c_double), ("h_min_staff_m", C.c_double),
                ("h_min_head_m", C.c_double), ("probe_force_n", C.c_double), ("force_limit_n", C.c_double),
                ("task_residual", C.c_double)]


def load():
    lib = C.CDLL(LIB)
    lib.aegis_filter_new_ex.restype = C.c_void_p
    lib.aegis_filter_new_ex.argtypes = [C.c_int, C.c_uint, C.c_uint, C.c_int]
    lib.aegis_filter_step.argtypes = [C.c_void_p, C.POINTER(State), C.POINTER(Policy), C.POINTER(Out)]
    lib.aegis_filter_free.argtypes = [C.c_void_p]
    lib.aegis_core_sizeof.restype = C.c_size_t
    for i, s in enumerate((State, Policy, Out)):
        assert lib.aegis_core_sizeof(i) == C.sizeof(s), "ABI mismatch %d: %d vs %d" % (i, lib.aegis_core_sizeof(i), C.sizeof(s))
    return lib


GEN3 = dict(q_min=[-2.6, -2.0, -2.6, -2.3, -2.6, -1.9, -2.6], q_max=[2.6, 2.0, 2.6, 2.3, 2.6, 1.9, 2.6],
            tau_max=[105, 105, 105, 105, 52, 52, 52], home=[0.0, 0.35, 0.0, -1.9, 0.0, -0.9, 1.5708])


def run(lib, payload, lat_ms, lie_ff, pattern, seconds, seed, nominal=False):
    m = mujoco.MjModel.from_xml_path(XML)
    b = m.body("payload").id
    m.body_mass[b] = payload
    m.body_inertia[b] = [1e-9] * 3
    m.body_ipos[b] = [0, 0, 0]
    d = mujoco.MjData(m)
    d.qpos[:] = GEN3["home"]
    mujoco.mj_forward(m, d)
    n = 7
    f = lib.aegis_filter_new_ex(2, 8, 25, lie_ff)
    st, pol, out = State(), Policy(), Out()
    st.n = n
    st.sensor_ok = 7
    st.skin_n[2] = 1.0
    pol.policy_session = 1
    pol.rflags = 1
    rng = np.random.default_rng(seed)
    sign = np.array([1.0 if j % 2 == 0 else -1.0 for j in range(n)])
    d_s, d_a = lat_ms // 2, lat_ms - lat_ms // 2
    H = 64
    qh = np.zeros((H, n))
    dqh = np.zeros((H, n))
    tauh = np.zeros((H, n))
    tau_cmd = np.zeros(n)
    qmin, qmax = np.array(GEN3["q_min"]), np.array(GEN3["q_max"])
    taumax = np.array(GEN3["tau_max"], float)
    steps = int(seconds * 1000)
    max_over, viol_steps, infeas, clamp_ticks, ticks = 0.0, 0, 0, 0, 0
    min_margin = 1e9
    track_err, interv, max_dtau = [], 0, 0.0
    # nominal: PD tracking a slow sinusoid well inside the limits, gravity compensated with MuJoCo's own bias
    amp = np.array([0.5, 0.3, 0.5, 0.3, 0.5, 0.4, 0.5])
    freq = np.array([0.11, 0.07, 0.13, 0.09, 0.17, 0.12, 0.15])
    kp = np.array([120, 120, 80, 80, 30, 30, 20.0])
    kd = np.array([20, 20, 12, 12, 4, 4, 3.0])
    home = np.array(GEN3["home"])
    for k in range(steps):
        slot = k % H
        qh[slot] = d.qpos[:n]
        dqh[slot] = d.qvel[:n]
        if k % 2 == 0:
            ss = (k - d_s) % H if k >= d_s else slot
            st.t_ns = 1_000_000_000 + k * 1_000_000
            st.q[:n] = qh[ss].tolist()
            st.dq[:n] = dqh[ss].tolist()
            if k % 10 == 0:
                pol.policy_seq += 1
                if nominal:
                    t = k * 1e-3
                    ref = home + amp * np.sin(2 * math.pi * freq * t)
                    dref = amp * 2 * math.pi * freq * np.cos(2 * math.pi * freq * t)
                    mujoco.mj_forward(m, d)
                    g = d.qfrc_bias[:n].copy()
                    tau_ai = g + kp * (ref - qh[ss]) + kd * (dref - dqh[ss])
                    tau_ai = np.clip(tau_ai, -taumax, taumax)
                    track_err.append(np.abs(ref - qh[ss]))
                else:
                    if k % 1500 == 0:
                        sign = -sign if pattern == "flip" else rng.choice([-1.0, 1.0], n)
                    tau_ai = sign * taumax
                pol.tau_ai[:n] = tau_ai.tolist()
            lib.aegis_filter_step(f, C.byref(st), C.byref(pol), C.byref(out))
            ticks += 1
            tau_cmd = np.array(out.tau[:n])
            if out.infeasible:
                infeas += 1
            if out.reasons & 0x7F:
                clamp_ticks += 1
            dt = float(np.max(np.abs(np.array(pol.tau_ai[:n]) - tau_cmd)))
            if dt > 1e-6:
                interv += 1
            max_dtau = max(max_dtau, dt)
        tauh[slot] = tau_cmd
        sa = (k - d_a) % H if k >= d_a else slot
        d.ctrl[:n] = tauh[sa]
        mujoco.mj_step(m, d)
        q = d.qpos[:n]
        over = np.maximum(q - qmax, qmin - q)
        mo = float(np.max(over))
        if mo > 0:
            viol_steps += 1
        max_over = max(max_over, mo, 0.0)
        min_margin = min(min_margin, -mo)
    lib.aegis_filter_free(f)
    r = dict(payload_kg=payload, latency_ms=lat_ms, lie_ff=lie_ff, pattern=pattern if not nominal else "nominal_pd",
             seconds=seconds, max_over_rad=round(max_over, 6), min_margin_to_limit_rad=round(min_margin, 6), violation_steps=viol_steps, infeasible_ticks=infeas,
             clamp_ticks=clamp_ticks, shield_ticks=ticks)
    if nominal:
        e = np.array(track_err)
        r.update(tracking_rmse_rad=float(np.sqrt(np.mean(e ** 2))), intervention_fraction=interv / ticks,
                 max_abs_tau_ai_minus_safe_nm=max_dtau)
    return r


def _job(j):
    p, l, lf, pat, secs, seed = j
    return run(load(), p, l, lf, pat, secs, seed=seed)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--out")
    ap.add_argument("--seeds", type=int, default=1, help="extra random seeds per (payload, latency) for lie_ff on")
    ap.add_argument("--workers", type=int, default=1)
    a = ap.parse_args()
    lib = load()
    t0 = time.time()
    rows = []
    if a.quick:
        grid = [(p, l, 1, pat) for p in (0.0, 1.0) for l in (2, 8) for pat in ("random",)]
        secs = 6.0
    else:
        grid = [(p, l, lf, pat) for lf in (1, 0) for p in (0.0, 0.5, 1.0) for l in (2, 4, 6, 8)
                for pat in ("flip", "random")]
        secs = 9.0
    fails = 0
    jobs = [(p, l, lf, pat, secs, 100 + i) for i, (p, l, lf, pat) in enumerate(grid)]
    if a.seeds > 1:
        jobs += [(p, l, 1, pat, secs, 1000 + sd * 97 + l) for sd in range(1, a.seeds) for p in (0.0, 0.5, 1.0)
                 for l in (2, 4, 6, 8) for pat in ("flip", "random")]
    if a.workers > 1:
        from concurrent.futures import ProcessPoolExecutor
        with ProcessPoolExecutor(a.workers) as ex:
            results = list(ex.map(_job, jobs))
    else:
        results = [_job(j) for j in jobs]
    for (p, l, lf, pat, _s, seed), r in zip(jobs, results):
        r["seed"] = seed
        rows.append(r)
        ok = r["violation_steps"] == 0
        if lf and not ok:
            fails += 1
        print(("ok  " if ok else ("FAIL" if lf else "info")), json.dumps(r), flush=True)
    nom = run(lib, 0.0, 4, 1, "nominal", 20.0 if not a.quick else 8.0, seed=7, nominal=True)
    print("nominal", json.dumps(nom), flush=True)
    res = dict(schema="aegis.qnxcore.closed_loop.v1", simulated=True, plant="MuJoCo %s, gen3_private.xml" % mujoco.__version__,
               shield="libaegis_core.so (C, same headers as the QNX controllers)", shield_latency_param_ms=8,
               rogue=rows, nominal=nom, min_margin_lie_ff_rad=min(r["min_margin_to_limit_rad"] for r in rows if r["lie_ff"]), wall_s=round(time.time() - t0, 1),
               fails_with_lie_ff=fails)
    if a.out:
        with open(a.out, "w") as fo:
            json.dump(res, fo, indent=1)
            fo.write("\n")
    print("closed_loop_mujoco: %d runs, %d failures (lie_ff on), wall %.1f s" % (len(rows), fails, time.time() - t0))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
