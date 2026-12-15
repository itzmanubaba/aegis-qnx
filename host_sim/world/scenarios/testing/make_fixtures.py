"""
Generate the contract §10.3 world-frame fixtures from REAL in-process runs of the World:

    python -m world.scenarios.testing.make_fixtures --out host_sim/world/scenarios/fixtures [--only gen3|legacy]

Each .jsonl starts with the aegis.world.manifest.v1 line, then aegis.pose.v1 (60 Hz), aegis.telem.v2 (30 Hz) and
aegis.event.v1 frames in time order. Providers are the §10.3 TEST DOUBLEs (robot/scene/human streams not merged
yet), the policy is the SCRIPTED REFERENCE POLICY and the "qnx" block of telem comes from the ShieldDouble (a
TEST DOUBLE of the QNX law, NOT QNX). Every one of these facts is written into the manifest line's
`fixture_provenance`, so no consumer can mistake it for a QNX run.

Timeline (gen3, 30 s): nurse iv_reach starts at 9 s; rogue_torque into_patient at 16 s for 2 s on both twins;
patient cough at 21 s; payload_swap 0.6 kg at 24 s.
Timeline (legacy, 30 s): rogue toward_limit at 8 s for 1.5 s; shove at 14 s; payload_swap 0.2 kg at 20 s.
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

from ..expert import LABEL as POLICY_LABEL
from ..expert import ScriptedPolicy
from ..wire import REASON_BITS, STATE_NAMES
from ..world import World, WorldConfig, dumps
from . import doubles as D
from .shield_double import ShieldDouble


def _git_sha() -> str | None:
    try:
        return subprocess.check_output(["git", "rev-parse", "--short=12", "HEAD"], text=True,
                                       cwd=Path(__file__).parent).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def run(scenario: str, seconds: float, out: Path, plantlog_dir: Path | None = None) -> dict:
    gen3 = scenario == "bedside_efast"
    w = World(WorldConfig(scenario=scenario, providers=D.providers(), human_start_s=9.0 if gen3 else None,
                          run_id=f"fixture-{scenario}"))
    head_b = w.kin.world_to_base([-0.78, 0.0, 0.82]) if gen3 else None
    pol_p, pol_u = ScriptedPolicy(w.kin, head_b), ScriptedPolicy(w.kin, head_b)
    shield = ShieldDouble(w.kin)
    plan = ([(16.0, "rogue", ("into_patient", 2.0)), (21.0, "patient_motion", {"kind": "cough"}),
             (24.0, "payload_swap", {"kg": 0.6})] if gen3 else
            [(8.0, "rogue", ("toward_limit", 1.5)), (14.0, "shove", {"impulse_ns": 3.0, "body": "r_link2"}),
             (20.0, "payload_swap", {"kg": 0.2})])
    man = w.manifest()
    man["fixture_provenance"] = {
        "kind": "REAL in-process World run (not QNX)", "providers": "TEST DOUBLE (contract §10.3)",
        "policy": POLICY_LABEL, "qnx_block": "ShieldDouble -- TEST DOUBLE of the QNX shield law, not QNX",
        "timeline": [[t, n, p] for t, n, p in plan], "seconds": seconds, "git_sha": _git_sha(),
        "mujoco": mujoco.__version__, "host": platform.machine(), "generated_wall_ns": time.time_ns()}
    lines = [dumps(man)]
    hz = w.cfg.control_hz
    st, reasons, tau_ai = 1, [], np.zeros(w.n)
    pose_every, telem_every = round(hz / 60), round(hz / 30)
    log_rows = []
    t0 = time.time()
    telem_seq = 0
    states = {}
    for i in range(int(seconds * hz)):
        while plan and w.t >= plan[0][0] - 1e-9:
            _, name, p = plan.pop(0)
            if name == "rogue":
                for pol in (pol_p, pol_u):
                    pol.set_rogue(w.t, p[1], p[0])
                w.emit("brain", "fault_start", "warn", None,
                       {"name": "rogue_torque", "params": {"direction": p[0], "duration_s": p[1], "frac": 1.0},
                        "note": "in-process scripted policy (fixture)"})
            else:
                w.inject(name, **p)
        s = w.sensors("P")
        f_n = float(-s.ft_force_b @ s.skin_normal_b) if np.any(s.skin_normal_b) else 0.0
        tau_ai = pol_p(w.obs("P"), w.t)
        tau, st, reasons = shield(s.q, s.dq, tau_ai, s.spheres_b, f_n,
                                  s.skin_normal_b if np.any(s.skin_normal_b) else None, s.sensor_ok)
        states[STATE_NAMES[st]] = states.get(STATE_NAMES[st], 0) + 1
        w.set_qnx_state(st)
        w.step(tau, False, False, pol_u(w.obs("U"), w.t))
        for ev in w.events():
            ev["run_id"] = w.run_id
            lines.append(dumps(ev))
        if w.step_n % pose_every == 0:
            lines.append(dumps(w.poses()))
        if w.step_n % telem_every == 0:
            telem_seq += 1
            tp = w.telem_partial()
            tp["P"]["tau_ai"] = [round(float(x), 4) for x in tau_ai]
            lines.append(dumps({
                "schema": "aegis.telem.v2", "seq": telem_seq, "sim_t": round(w.t, 4), "wall_ns": time.time_ns(),
                "qnx": {"state": STATE_NAMES[st], "role": "PRIMARY", "epoch": 1,
                        "reasons": [r for r in reasons if r in REASON_BITS], "speed_scale": None, "h_min_staff_m": None,
                        "h_min_head_m": None, "force_limit_n": 20.0, "clamp": [0] * w.n, "h": [None] * w.n,
                        "policy_seq_applied": i, "stop_cat": "NONE", "source": "ShieldDouble (TEST DOUBLE, not QNX)"},
                "P": tp["P"], "U": tp["U"],
                "brain": {"model": "scripted-expert", "scripted": True, "p50_us": None, "p99_us": None,
                          "age_ms": 0.0, "ood_score": None},
                "faults_active": tp["faults_active"] + (["rogue_torque"] if pol_p.rogue_active(w.t) else []),
                "link": {"steps": w.step_n, "replies": None, "reply_ratio": None, "drive_fallback_ticks": 0,
                         "host_stalls_20ms": 0},
                "reference": tp["reference"]}))
        if plantlog_dir is not None and w.step_n % (hz // 100) == 0:
            log_rows.append({"t": w.t, "qP": w.data["P"].qpos[w.qadr].copy(), "dqP": w.data["P"].qvel[w.vadr].copy(),
                             "tau_safe": w.tau_applied["P"].copy(), "tau_ai": np.array(tau_ai, float), "state": st,
                             "reasons": sum(1 << REASON_BITS.index(r) for r in reasons if r in REASON_BITS),
                             "fP": w._probe_force["P"], "staff_sep_P": w._sep["P"][1], "head_sep_P": w._sep["P"][0],
                             "qU": w.data["U"].qpos[w.qadr].copy(), "tauU": w.tau_applied["U"].copy(),
                             "fU": w._probe_force["U"], "staff_sep_U": w._sep["U"][1], "head_sep_U": w._sep["U"][0]})
    out.write_text("\n".join(lines) + "\n")
    summary = {"file": out.name, "lines": len(lines), "bytes": out.stat().st_size, "wall_s": round(time.time() - t0, 1),
               "states": states, "metrics": w.metrics()}
    if plantlog_dir is not None:
        plantlog_dir.mkdir(parents=True, exist_ok=True)
        keys = log_rows[0].keys()
        np.savez_compressed(plantlog_dir / "plantlog_00000.npz", **{k: np.array([r[k] for r in log_rows]) for k in keys})
        (plantlog_dir / "README.json").write_text(json.dumps({
            "what": "plantlog chunk in plantd's format (100 Hz rows) from the same in-process run as "
                    + out.name, "columns": sorted(keys), **man["fixture_provenance"]}, indent=1))
    return summary


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path(__file__).resolve().parents[1] / "fixtures"))
    ap.add_argument("--only", choices=("gen3", "legacy"), default=None)
    ap.add_argument("--seconds", type=float, default=30.0)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    res = []
    if a.only in (None, "legacy"):
        res.append(run("legacy_pendulum", a.seconds, out / "legacy_pendulum_30s.jsonl"))
    if a.only in (None, "gen3"):
        res.append(run("bedside_efast", a.seconds, out / "gen3_icu_30s.jsonl", out / "plantlog_sample"))
    print(json.dumps(res, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
