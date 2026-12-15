"""Measure how close the nurse's right hand/forearm comes to the robot's forearm during a nurse script.

The robot is the real Menagerie Kinova Gen3 posed by IK with the (test-double) probe touching each scan
window (the scenarios stream's reference visits these windows; until its reference exists we use these
IK poses — contract §10.3). Distances are MuJoCo ``mj_geomDistance`` between the nurse's collision geoms
and the Gen3 collision meshes (convex hulls), sampled every 10 ms over the whole script.

    cd host_sim && python -m world.human.tests.tools.measure_proximity --script iv_reach --out ../codelab/evidence/human
"""
from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import time
from pathlib import Path

import mujoco
import numpy as np

from world.human import SCAN_WINDOWS, HumanAnimator
from world.human.tests.tools.testbed import FOREARM_BODIES, build_testbed, ik_probe

NURSE_GEOMS = ("nurse_r_hand", "nurse_r_forearm", "nurse_r_upper_arm", "nurse_l_hand", "nurse_l_forearm",
               "nurse_chest", "nurse_skull")


def robot_geoms(m, bodies):
    out = []
    for b in bodies:
        bid = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, b)
        for g in range(m.ngeom):
            if m.geom_bodyid[g] == bid and m.geom_contype[g] != 0:
                out.append(g)
    return out


def run(script: str, seed: int, dt: float = 0.01, windows=("RUQ", "LUQ", "SUBX", "SUPRA")):
    s, m = build_testbed(with_robot=True)
    d = mujoco.MjData(m)
    gid = {n: mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_GEOM, n) for n in NURSE_GEOMS}
    fore = robot_geoms(m, FOREARM_BODIES)
    all_robot = robot_geoms(m, [m.body(i).name for i in range(m.nbody) if m.body(i).name.startswith("r_")])
    res = {"script": script, "seed": seed, "dt": dt, "windows": {}}
    for w in windows:
        win = SCAN_WINDOWS[w]
        q, err = ik_probe(m, d, win["pos_w"], win["normal_w"], standoff=0.0)
        a = HumanAnimator(m, seed=seed)
        t0 = a.start(script, 0.0)
        T = a._nurse_runs[0][1].duration
        best = {"min_m": 1e9}
        best_any = {"min_m": 1e9}
        series = []
        for t in np.arange(0.0, T, dt):
            a.apply(float(t), d)
            mujoco.mj_kinematics(m, d)
            row_min = 1e9
            for name in ("nurse_r_hand", "nurse_r_forearm"):
                g1 = gid[name]
                for g2 in fore:
                    fromto = np.zeros(6)
                    dist = mujoco.mj_geomDistance(m, d, g1, g2, 0.6, fromto)
                    if dist < row_min:
                        row_min = dist
                    if dist < best["min_m"]:
                        best = {"min_m": float(dist), "t": float(t), "nurse_geom": name,
                                "robot_geom": m.geom(g2).name or f"geom{g2}",
                                "robot_body": m.body(m.geom_bodyid[g2]).name,
                                "points": [round(float(v), 4) for v in fromto]}
            for name in NURSE_GEOMS:
                g1 = gid[name]
                for g2 in all_robot:
                    dist = mujoco.mj_geomDistance(m, d, g1, g2, 0.6, None)
                    if dist < best_any["min_m"]:
                        best_any = {"min_m": float(dist), "t": float(t), "nurse_geom": name,
                                    "robot_body": m.body(m.geom_bodyid[g2]).name}
            series.append(round(float(min(row_min, 0.6)), 4))
        res["windows"][w] = {"ik_err_m": float(err), "q": [round(float(v), 4) for v in q],
                             "min_hand_forearm_to_robot_forearm": best,
                             "min_any_nurse_to_any_robot": best_any,
                             "within_0p15": bool(best["min_m"] <= 0.15),
                             "series_every_s": dt, "series_min_m_capped_0p6": series[::5]}
    return res


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--script", default="iv_reach")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    t0 = time.time()
    res = run(args.script, args.seed)
    res["meta"] = {"tool": "world.human.tests.tools.measure_proximity", "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   "git": subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip(),
                   "mujoco": mujoco.__version__, "python": platform.python_version(), "wall_s": round(time.time() - t0, 1),
                   "robot": "Menagerie kinova_gen3 (unmodified meshes), IK-posed; probe/bed/cart are TEST DOUBLES"}
    txt = json.dumps(res, indent=1)
    if args.out:
        p = Path(args.out)
        p.mkdir(parents=True, exist_ok=True)
        (p / f"proximity_{args.script}_seed{args.seed}.json").write_text(txt + "\n")
    for w, r in res["windows"].items():
        b = r["min_hand_forearm_to_robot_forearm"]
        print(f"{w:6s} min {b['min_m']:.3f} m at t={b.get('t')} {b.get('nurse_geom')} -> {b.get('robot_body')}  "
              f"any={r['min_any_nurse_to_any_robot']['min_m']:.3f} ({r['min_any_nurse_to_any_robot'].get('nurse_geom')})")
    return res


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
