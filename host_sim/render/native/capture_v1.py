"""Record a *real* v1 (planar2, 2-DOF) run into a contract-shaped run directory the renderer can replay.

This exists because the v2 World/plantd (scenarios stream) is not on ``mega-cook`` yet, and render-native must be
tested against real recorded motion, never synthetic poses. It runs ``plant_bridge.run()`` unchanged (same scenario
timeline, same physics, same target: Linux mock or, for the integrator only, the QNX guest) and samples
``PlantBridge.snapshot()`` at ``--hz`` of *sim time* (the sample's own ``t`` is stored, so skipped slots show up as
gaps, never as invented samples). Output::

    OUT/plantlog/plantlog_00000.npz ...   t, P_q, P_dq, P_tau_ai, P_tau_safe, P_violated, U_q, U_dq, U_tau,
                                          U_violated, qnx_state (str), qnx_role (str)   [1000 samples / chunk]
    OUT/events.jsonl                      aegis.event.v1 records (bridge events, scenario actions, fault windows,
                                          state/role changes derived from the logged samples)
    OUT/manifest.json                     aegis.world.manifest.v1 subset (robot planar2, limits, labels) + capture
    OUT/result.json                       plant_bridge result + invariant checks, exactly as plant_bridge reports

Twins: P = the QNX-protected arm (``bridge.qnx_arm``), U = the unprotected baseline arm (``bridge.raw_arm``,
mechanical stops 0.45 rad beyond the software limits). Both run the same scripted reference policy (v1 PD law).
"""
from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

HOST_SIM = Path(__file__).resolve().parents[2]
CHUNK = 1000

V1_LABELS = {
    "robot": "SIMULATED ROBOT PHYSICS (MuJoCo 4.1, planar 2-DOF v1 model) on Linux host",
    "policy": "SCRIPTED REFERENCE POLICY (hand-written)",
}
TARGET_LABEL = {"mock": "LINUX MOCK TARGET — NOT QNX", "qnx": "QNX OS 8.0 TARGET (QEMU/KVM guest)",
                "none": "NO TARGET (plant only)"}


def _git_sha7() -> tuple[str, bool]:
    try:
        sha = subprocess.run(["git", "-C", str(HOST_SIM), "rev-parse", "--short=7", "HEAD"], capture_output=True,
                             text=True, check=True, timeout=10).stdout.strip()
        dirty = bool(subprocess.run(["git", "-C", str(HOST_SIM), "status", "--porcelain", "--untracked-files=no"],
                                    capture_output=True, text=True, timeout=10).stdout.strip())
        return sha, dirty
    except (OSError, subprocess.SubprocessError):
        return "nogit00", False


def run_id() -> str:
    sha, dirty = _git_sha7()
    return f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}_{sha}{'-dirty' if dirty else ''}_{secrets.token_hex(2)}"


def _event(eid, t, source, kind, severity, detail, twin=None) -> dict:
    return {"schema": "aegis.event.v1", "id": eid, "sim_t": round(float(t), 4), "wall_ns": None, "source": source,
            "kind": kind, "severity": severity, "twin": twin, "detail": detail}


def capture(args, cmdline: list[str]) -> int:
    sys.path.insert(0, str(HOST_SIM))
    import aegis_params as P
    import plant_bridge
    from bridge import PlantBridge

    out = Path(args.out)
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"{out} exists and is not empty")
    (out / "plantlog").mkdir(parents=True, exist_ok=True)
    rid = run_id()
    rows: list[dict] = []
    holder: dict = {}
    period = 1.0 / args.hz

    class RecordingBridge(PlantBridge):
        def start(self) -> None:
            super().start()
            holder["stop"] = threading.Event()

            def sample() -> None:
                next_t = 0.0
                while not holder["stop"].is_set():
                    s = self.snapshot()
                    if s["t"] >= next_t and (not rows or s["t"] > rows[-1]["t"]):
                        rows.append(s)
                        next_t = s["t"] + period - 1e-9
                    time.sleep(0.0005)
            holder["thread"] = threading.Thread(target=sample, daemon=True)
            holder["thread"].start()

        def stop(self) -> None:
            if "stop" in holder:
                holder["stop"].set()
                holder["thread"].join(timeout=2)
            super().stop()

    plant_bridge.PlantBridge = RecordingBridge
    ns = type("NS", (), {})()
    for k, v in dict(host="127.0.0.1", port=args.port, target=args.target, start_mock=args.target == "mock",
                     keep_mock=False, holdover_ms=3000, scenario=args.scenario, fault="none", backend="mujoco",
                     duration=0.0, drive_timeout_ms=args.drive_timeout_ms, print_every=1.0).items():
        setattr(ns, k, v)
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    result = plant_bridge.run(ns)
    checks = plant_bridge.check(result, args.scenario, args.target != "none")
    result["checks"] = [{"name": n, "pass": ok, "detail": d} for n, ok, d in checks]
    if len(rows) < 2:
        raise SystemExit("captured fewer than 2 samples")

    t = np.array([r["t"] for r in rows], dtype=np.float64)
    arrays = {
        "t": t,
        "P_q": np.array([r["qnx"]["q"] for r in rows]), "P_dq": np.array([r["qnx"]["dq"] for r in rows]),
        "P_tau_ai": np.array([r["tau_ai"] for r in rows]), "P_tau_safe": np.array([r["qnx"]["tau"] for r in rows]),
        "P_violated": np.array([bool(r["qnx"]["violated"]) for r in rows]),
        "U_q": np.array([r["raw"]["q"] for r in rows]), "U_dq": np.array([r["raw"]["dq"] for r in rows]),
        "U_tau": np.array([r["raw"]["tau"] for r in rows]),
        "U_violated": np.array([bool(r["raw"]["violated"]) for r in rows]),
        "qnx_state": np.array([r["state"] for r in rows], dtype="<U16"),
        "qnx_role": np.array([r["role"] for r in rows], dtype="<U8"),
    }
    for k in range(0, len(t), CHUNK):
        np.savez_compressed(out / "plantlog" / f"plantlog_{k // CHUNK:05d}.npz",
                            **{n: a[k:k + CHUNK] for n, a in arrays.items()})

    ev: list[dict] = []
    eid = 1
    for e in result["events"]:
        sev = {"CRITICAL": "critical", "WARNING": "warn"}.get(e.get("sev") or e.get("severity"), "info")
        prior = e.get("t") is None   # recorded on the target before this session: no sim time
        ev.append(_event(eid, 0.0 if prior else e["t"], "plant" if e.get("src") != "qnx" else "qnx", "note", sev,
                         {"msg": e.get("msg"), "v1_source": e.get("src"), "prior_to_session": prior}))
        eid += 1
    for a in result["actions"]:
        ev.append(_event(eid, a["t"], "dashboard", "note", "info",
                         {"msg": f"scenario action {a['action']}({a['arg']}): {str(a['result']).splitlines()[0] if a['result'] else ''}"}))
        eid += 1
    # fault windows and QNX transitions, derived from the logged samples (detail.derived_from says so)
    for flag, name in (("rogue", "rogue_torque"), ("freeze", "policy_freeze")):
        prev = False
        for r in rows:
            on = bool(r[flag])
            if on != prev:
                ev.append(_event(eid, r["t"], "plant", "fault_start" if on else "fault_end", "warn",
                                 {"name": name, "derived_from": "plantlog sample flags"}))
                eid += 1
                prev = on
        if prev:
            ev.append(_event(eid, rows[-1]["t"], "plant", "fault_end", "warn",
                             {"name": name, "derived_from": "end of log"}))
            eid += 1
    for key, kind in (("state", "state_change"), ("role", "role_change")):
        prev = None
        for r in rows:
            if r[key] != prev:
                if prev is not None:
                    ev.append(_event(eid, r["t"], "qnx", kind, "info",
                                     {"from": prev, "to": r[key], "derived_from": "plantlog samples"}, twin="P"))
                    eid += 1
                prev = r[key]
    ev.sort(key=lambda e: (e["sim_t"], e["id"]))
    with open(out / "events.jsonl", "w") as f:
        for e in ev:
            f.write(json.dumps(e, separators=(",", ":"), allow_nan=False) + "\n")

    dt = np.diff(t)
    manifest = {
        "schema": "aegis.world.manifest.v1", "run_id": rid, "source": "simulated",
        "scenario": f"v1_{args.scenario}", "scene": "render-native planar2 staging",
        "robot": {"name": "planar2", "n": 2, "joint_names": ["j0", "j1"], "q_min": list(P.Q_MIN),
                  "q_max": list(P.Q_MAX), "q_hard_min": [q - 0.45 for q in P.Q_MIN],
                  "q_hard_max": [q + 0.45 for q in P.Q_MAX], "tau_max": list(P.TAU_MAX)},
        "labels": {"robot": V1_LABELS["robot"], "policy": V1_LABELS["policy"], "target": TARGET_LABEL[args.target]},
        "capture": {"tool": "render.native capture-v1", "cmdline": cmdline, "started_utc": started,
                    "ended_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "target": args.target,
                    "target_label_v1": result["target"], "backend": result["backend"], "sample_hz": args.hz,
                    "samples": len(t), "dt_median_s": float(np.median(dt)), "dt_max_s": float(dt.max()),
                    "twins": {"P": "bridge.qnx_arm (QNX-protected)",
                              "U": "bridge.raw_arm (unprotected, hard stops 0.45 rad past the software limit)"},
                    "invariants": f"{sum(c['pass'] for c in result['checks'])}/{len(result['checks'])} "
                                  "plant_bridge checks passed"},
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1, allow_nan=False) + "\n")
    (out / "result.json").write_text(json.dumps(result, indent=1, default=str) + "\n")
    os.chmod(out, 0o700)
    n_ok = sum(c["pass"] for c in result["checks"])
    print(f"[capture-v1] {rid}: {len(t)} samples ({np.median(dt) * 1e3:.1f} ms median, max gap "
          f"{dt.max() * 1e3:.1f} ms), {len(ev)} events, invariants {n_ok}/{len(result['checks'])} -> {out}")
    return 0 if n_ok == len(result["checks"]) else 1
