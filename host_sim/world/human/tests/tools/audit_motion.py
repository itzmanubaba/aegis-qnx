"""Audit of the scripted motion: max segment speed per script (pose continuity), sphere velocity range,
sphere counts, apply()/spheres() cost, and the patient landmarks vs contract §1.2.

    cd host_sim && python -m world.human.tests.tools.audit_motion --out ../codelab/evidence/human
"""
from __future__ import annotations

import argparse
import json
import platform
import subprocess
import time
from pathlib import Path

import mujoco
import numpy as np

from world.human import PATIENT_LANDMARKS, SCAN_WINDOWS, HumanAnimator, attach_humans
from world.human.animator import NURSE_SCRIPTS


def _model():
    s = mujoco.MjSpec()
    attach_humans(s)
    return s.compile()


def max_speeds(m, script, dt=0.001):
    a = HumanAnimator(m, seed=0)
    a.start(script, 0.0)
    T = a._nurse_runs[0][1].duration + 1.0
    prev, best = None, {}
    for t in np.arange(0.0, T, dt):
        P = a.exact_poses(float(t))["nurse"]
        cur = {k: v[0] for k, v in P.items()}
        if prev is not None:
            for k in cur:
                v = float(np.linalg.norm(cur[k] - prev[k]) / dt)
                if v > best.get(k, (0.0,))[0]:
                    best[k] = (round(v, 3), round(float(t), 3))
        prev = cur
    return {k: {"max_speed_m_s": v[0], "at_s": v[1]} for k, v in sorted(best.items(), key=lambda x: -x[1][0])}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    t0 = time.time()
    m = _model()
    res = {"what": "scripted human motion audit (SIMULATED, kinematic)", "scripts": {}}
    for sc in NURSE_SCRIPTS:
        if sc == "idle_outside":
            continue
        sp = max_speeds(m, sc)
        top = dict(list(sp.items())[:6])
        res["scripts"][sc] = {"top_segment_speeds": top}
    # patient events
    a = HumanAnimator(m, seed=0)
    a.trigger("arm_lift", 1.0)
    a.trigger("cough", 3.0)
    prev, best = None, 0.0
    for t in np.arange(0.0, 4.0, 0.001):
        P = a.exact_poses(float(t))["patient"]
        cur = np.array([v[0] for v in P.values()])
        if prev is not None:
            best = max(best, float(np.max(np.linalg.norm(cur - prev, axis=1)) / 0.001))
        prev = cur
    res["patient_events_max_segment_speed_m_s"] = round(best, 3)
    # timing at 1 kHz
    d = mujoco.MjData(m)
    a = HumanAnimator(m, seed=0)
    a.start("iv_reach", 0.0)
    n = 5000
    t1 = time.perf_counter()
    for k in range(n):
        a.apply(3.0 + k * 0.001, d)
    apply_us = (time.perf_counter() - t1) / n * 1e6
    t1 = time.perf_counter()
    for k in range(500):
        sph = a.spheres(3.0 + k * 0.001)
    sph_us = (time.perf_counter() - t1) / 500 * 1e6
    vmax = 0.0
    for t in np.arange(0.0, 14.0, 0.01):
        vmax = max(vmax, max(float(np.linalg.norm(s.v_w)) for s in a.spheres(float(t))))
    res["cost"] = {"apply_us_per_call_1khz_sweep": round(apply_us, 1), "spheres_us_per_call": round(sph_us, 1),
                   "cpu": platform.processor() or platform.machine()}
    res["spheres"] = {"count_patient": sum(1 for s in sph if s.human_id == 1),
                      "count_nurse": sum(1 for s in sph if s.human_id == 2),
                      "max_sphere_speed_iv_reach_m_s": round(vmax, 3)}
    res["patient_landmarks"] = PATIENT_LANDMARKS
    res["contract_landmarks"] = {"pelvis": [0.20, 0.0, 0.80], "head_centre": [-0.78, 0.0, 0.82],
                                 "abdomen_skin_top_z": 0.90, "tolerance_m": 0.10}
    res["scan_windows"] = SCAN_WINDOWS
    res["meta"] = {"tool": "world.human.tests.tools.audit_motion", "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   "git": subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True,
                                         text=True).stdout.strip(),
                   "mujoco": mujoco.__version__, "python": platform.python_version(),
                   "wall_s": round(time.time() - t0, 1)}
    txt = json.dumps(res, indent=1)
    if args.out:
        p = Path(args.out)
        p.mkdir(parents=True, exist_ok=True)
        (p / "motion_audit.json").write_text(txt + "\n")
    print(json.dumps({k: v for k, v in res.items() if k not in ("scan_windows",)}, indent=1)[:3000])


if __name__ == "__main__":
    main()
