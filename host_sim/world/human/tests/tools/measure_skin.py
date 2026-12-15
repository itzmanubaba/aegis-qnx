"""Measure the patient's skin force-indentation curve in MuJoCo (contract §9 human acceptance).

Configuration A (the one that matters for the scenario): the real, unmodified Menagerie Kinova Gen3
(gravity-compensated, no actuators, joint damping) with a 0.25 kg probe-sized box (TEST DOUBLE of the
robot stream's probe) is IK-posed so the probe face is 10 mm above a scan window, then a constant force
F is applied to the probe along the inward skin normal. After settling (2.5 s simulated) the contact
normal force and the penetration depth are averaged over the last 0.5 s.

Configuration B (documents MuJoCo's acceleration-unit soft contacts): a rigid box with the probe's
face and a fixed mass (0.25 / 1 / 3 kg) on a slide joint along the RUQ normal, pressed with the same
forces, gravity off.

The patient is posed once at t = 0 and held (no breathing) during the measurement so the skin does
not move under the probe.

    cd host_sim && python -m world.human.tests.tools.measure_skin --out ../codelab/evidence/human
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

from world.human import SCAN_WINDOWS, SKIN_PARAMS, HumanAnimator, attach_humans
from world.human.tests.tools.testbed import PROBE_HALF, build_testbed, effective_mass_along, ik_probe

FORCES = (1.0, 2.0, 4.0, 6.0, 8.0, 12.0, 16.0, 20.0)
SETTLE_S, AVG_S = 2.5, 0.5


def _patient_geoms(m):
    return {g for g in range(m.ngeom) if m.geom(g).name.startswith("patient_") and m.geom_contype[g]}


def _contact_stats(m, d, probe_geoms, patient):
    f_n, depth = 0.0, 0.0
    f6 = np.zeros(6)
    for i in range(d.ncon):
        c = d.contact[i]
        a, b = c.geom1, c.geom2
        if (a in probe_geoms and b in patient) or (b in probe_geoms and a in patient):
            mujoco.mj_contactForce(m, d, i, f6)
            f_n += f6[0]
            depth = max(depth, -c.dist)
    return f_n, depth


def _settled(F, f, sd) -> bool:
    """Static equilibrium reached: contact force within 5 % of the applied force, depth jitter < 0.2 mm."""
    return bool(abs(f - F) <= 0.05 * F and sd < 2e-4)


def press(m, d, body_id, probe_geoms, normal, F, nsteps, navg):
    patient = _patient_geoms(m)
    d.xfrc_applied[:] = 0.0
    d.xfrc_applied[body_id, :3] = -F * np.asarray(normal)
    fs, ds = [], []
    for k in range(nsteps):
        mujoco.mj_step(m, d)
        if k >= nsteps - navg:
            f, dep = _contact_stats(m, d, probe_geoms, patient)
            fs.append(f)
            ds.append(dep)
    d.xfrc_applied[:] = 0.0
    return float(np.mean(fs)), float(np.mean(ds)), float(np.std(ds))


def measure_gen3(windows=("RUQ", "LUQ", "SUBX", "SUPRA"), forces=FORCES):
    s, m = build_testbed(with_robot=True, cast=("patient",))
    for j in range(m.njnt):
        if m.joint(j).name.startswith("r_joint_"):
            m.dof_damping[m.jnt_dofadr[j]] = 20.0
    d = mujoco.MjData(m)
    anim = HumanAnimator(m, seed=0)
    probe = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, "r_probe")
    probe_geoms = {mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_GEOM, "r_probe_body")}
    nsteps, navg = int(SETTLE_S / m.opt.timestep), int(AVG_S / m.opt.timestep)
    out = {}
    for w in windows:
        win = SCAN_WINDOWS[w]
        rows = []
        for F in forces:
            mujoco.mj_resetData(m, d)
            anim.apply(0.0, d)
            q, err = ik_probe(m, d, win["pos_w"], win["normal_w"], standoff=0.010)
            d.qvel[:] = 0.0
            mujoco.mj_forward(m, d)
            meff = effective_mass_along(m, d, "r_probe_tip", win["normal_w"])
            f, dep, sd = press(m, d, probe, probe_geoms, win["normal_w"], F, nsteps, navg)
            rows.append({"applied_n": F, "contact_force_n": round(f, 3), "indentation_m": round(dep, 5),
                         "indentation_std_m": round(sd, 6), "ik_err_m": round(err, 6), "m_eff_kg": round(meff, 3),
                         "settled": _settled(F, f, sd)})
        out[w] = rows
    return out


def measure_free(masses=(0.25, 1.0, 3.0), forces=FORCES, window="RUQ"):
    res = {}
    win = SCAN_WINDOWS[window]
    n = np.asarray(win["normal_w"])
    z = -n
    x = np.cross(z, [0.0, 1.0, 0.0])
    x /= np.linalg.norm(x)
    y = np.cross(z, x)
    R = np.column_stack([x, y, z])
    q = np.zeros(4)
    mujoco.mju_mat2Quat(q, R.flatten())
    for mass in masses:
        s = mujoco.MjSpec()
        s.option.timestep = 0.001
        s.option.gravity = [0, 0, 0]
        attach_humans(s, cast=("patient",))
        b = s.worldbody.add_body(name="ind", pos=list(np.asarray(win["pos_w"]) + n * (PROBE_HALF[2] + 0.01)),
                                 quat=list(q))
        # 1-DOF indenter: slides along the window normal only (a free box tips off the curved skin)
        b.add_joint(name="ind_slide", type=mujoco.mjtJoint.mjJNT_SLIDE, axis=[0.0, 0.0, 1.0])
        b.add_geom(name="ind_g", type=mujoco.mjtGeom.mjGEOM_BOX, size=list(PROBE_HALF), mass=mass)
        m = s.compile()
        m.dof_damping[:] = 0.0
        d = mujoco.MjData(m)
        bid = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, "ind")
        gset = {mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_GEOM, "ind_g")}
        anim = HumanAnimator(m, seed=0)
        rows = []
        for F in forces:
            mujoco.mj_resetData(m, d)
            anim.apply(0.0, d)
            mujoco.mj_forward(m, d)
            # light linear damping via a velocity-proportional applied force is not available; MuJoCo's
            # contact damping settles the box. Average the second half.
            f, dep, sd = press(m, d, bid, gset, n, F, int(SETTLE_S / 0.001), int(AVG_S / 0.001))
            rows.append({"applied_n": F, "contact_force_n": round(f, 3), "indentation_m": round(dep, 5),
                         "indentation_std_m": round(sd, 6), "settled": _settled(F, f, sd)})
        res[f"{mass:g}kg"] = rows
    return res


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    ap.add_argument("--quick", action="store_true")
    args = ap.parse_args(argv)
    t0 = time.time()
    windows = ("RUQ",) if args.quick else ("RUQ", "LUQ", "SUBX", "SUPRA")
    gen3 = measure_gen3(windows)
    free = {} if args.quick else measure_free()
    res = {
        "what": "patient skin force-indentation, MuJoCo soft contact (SIMULATED; DESIGN VALUES, not tissue data)",
        "skin_params": {k: {kk: list(vv) for kk, vv in v.items()} for k, v in SKIN_PARAMS.items()},
        "config_A_gen3_probe": gen3,
        "config_B_free_rigid_indenter": free,
        "method": {"settle_s": SETTLE_S, "avg_s": AVG_S, "timestep": 0.001,
                   "robot": "Menagerie kinova_gen3 unmodified, actuators removed, gravcomp=1, joint damping 20",
                   "probe": "TEST DOUBLE box 0.065x0.022x0.14 m, 0.25 kg",
                   "patient": "posed once at t=0 (seed 0) and held"},
        "meta": {"tool": "world.human.tests.tools.measure_skin",
                 "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                 "git": subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True,
                                       text=True).stdout.strip(),
                 "mujoco": mujoco.__version__, "python": platform.python_version(),
                 "wall_s": round(time.time() - t0, 1)},
    }
    if args.out:
        p = Path(args.out)
        p.mkdir(parents=True, exist_ok=True)
        (p / "skin_force_curve.json").write_text(json.dumps(res, indent=1) + "\n")
    for w, rows in gen3.items():
        print(w, "m_eff=%.2f kg" % rows[0]["m_eff_kg"],
              " ".join(f"{r['applied_n']:g}N:{r['contact_force_n']:.2f}N@{1000 * r['indentation_m']:.2f}mm"
                       + ("" if r["settled"] else "(UNSETTLED)") for r in rows))
    for k, rows in free.items():
        print("rigid", k, " ".join(f"{r['applied_n']:g}N:{r['contact_force_n']:.2f}N@{1000 * r['indentation_m']:.2f}mm"
                                   + ("" if r["settled"] else "(UNSETTLED)") for r in rows))
    return res


if __name__ == "__main__":
    main()
