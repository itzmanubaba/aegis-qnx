#!/usr/bin/env python3
"""
AEGIS-QNX headless plant bridge + scenario runner.

Streams the 2-DOF physics plant to the QNX 8.0 target over UDP :5555 (shared/protocol.h),
runs a timed fault-injection scenario, and (with --assert) checks the functional safety
invariants that scripts/verify_e2e.sh relies on.

  python3 host_sim/plant_bridge.py --target qnx  --scenario full --assert
  python3 host_sim/plant_bridge.py --target mock --scenario full --assert --start-mock
  python3 host_sim/plant_bridge.py --fault rogue_torque --duration 4     # legacy form
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from aegis_proto import CTRL_PORT  # noqa: E402
from bridge import PlantBridge  # noqa: E402
from target import MockLocalTarget, TargetError, make_target  # noqa: E402

# (time_s, action, arg). Actions on the target are skipped with --target none.
SCENARIOS = {
    "nominal": [],
    "rogue": [(1.5, "rogue", 2.0)],
    "freeze": [(1.5, "freeze", 0.25)],
    "failover": [(1.5, "rogue", 3.0), (2.5, "slay", None)],
    "full": [
        (1.0, "corrupt", 5),
        (2.0, "rogue", 3.0),
        (3.0, "slay", None),          # slay -9 safety_supervisor during the rogue spike
        (7.5, "freeze", 0.25),
        (8.5, "estop", True),
        (9.5, "estop", False),
        (10.5, "chaos", 2.5),         # bounded CPU storm (self-terminates)
        (11.0, "rogue", 1.5),         # rogue spike under a CPU storm
        (13.0, "chaos", False),
    ],
}
DEFAULT_DURATION = {"nominal": 4.0, "rogue": 5.0, "freeze": 4.0, "failover": 9.0, "full": 14.5}


def run(args) -> dict:
    target = None
    if args.target != "none":
        target = make_target(args.target, holdover_ms=args.holdover_ms)
        if isinstance(target, MockLocalTarget) and args.start_mock:
            target.start_stack()
        target.warmup()
    if args.port is None:
        args.port = target.udp_port if target else CTRL_PORT
    bridge = PlantBridge(args.host, args.port, backend=args.backend,
                         drive_timeout_s=args.drive_timeout_ms / 1000.0)
    print(f"[plant_bridge] target={args.target} backend={bridge.backend_name} udp={args.host}:{args.port} "
          f"drive command timeout={args.drive_timeout_ms:g} ms", flush=True)
    timeline = list(SCENARIOS[args.scenario])
    if args.fault == "rogue_torque":
        timeline = [(2.0, "rogue", 1.5)]
    elif args.fault == "freeze":
        timeline = [(2.0, "freeze", 0.25)]
    duration = args.duration or DEFAULT_DURATION[args.scenario]

    status_before = _safe_status(target)
    log = []
    # Target actions (ssh) run on a worker so a slow remote shell can never stall the
    # scenario clock; host-side faults are applied inline.
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    pending = []
    bridge.start()
    t_wall0 = time.monotonic()
    last_print = -1.0
    try:
        while bridge.sim_t < duration:
            if not bridge.alive:
                raise RuntimeError(f"plant loop stopped: {bridge.error}")
            t = bridge.sim_t
            while timeline and timeline[0][0] <= t:
                _, action, arg = timeline.pop(0)
                if action in ("rogue", "freeze", "corrupt") or target is None:
                    log.append(_do(action, arg, bridge, target))
                else:
                    pending.append(pool.submit(_do, action, arg, bridge, target))
            if t - last_print >= args.print_every:
                last_print = t
                s = bridge.snapshot()
                print(f"t={s['t']:6.2f}s state={s['state']:<11} role={s['role']:<7} "
                      f"QNX q=({s['qnx']['q'][0]:+.2f},{s['qnx']['q'][1]:+.2f}) viol={int(s['qnx']['violated'])} | "
                      f"RAW q=({s['raw']['q'][0]:+.2f},{s['raw']['q'][1]:+.2f}) viol={int(s['raw']['violated'])} "
                      f"margin%=({s['margin_pct'][0]:.0f},{s['margin_pct'][1]:.0f})", flush=True)
            time.sleep(0.01)
        for f in pending:
            log.append(f.result(timeout=120))
        pool.shutdown(wait=True)
        bridge.stop()
        time.sleep(0.3)
        status_after = _safe_status(target)
        slog = target.slog(60) if target else []
    finally:
        bridge.stop()
        if target is not None and args.start_mock and not args.keep_mock:
            target.close()

    result = {
        "scenario": args.scenario,
        "target": target.label if target else "none",
        "backend": bridge.backend_name,
        "wall_s": round(time.monotonic() - t_wall0, 2),
        "metrics": bridge.metrics(),
        "actions": log,
        "status_before": status_before,
        "status_after": status_after,
        "events": list(bridge.events),
        "slog2_tail": slog,
    }
    return result


def _safe_status(target):
    if target is None:
        return None
    try:
        return target.status()
    except (TargetError, OSError, ValueError) as exc:
        return {"error": str(exc)}


def _do(action, arg, bridge: PlantBridge, target):
    t = round(bridge.sim_t, 3)
    try:
        if action == "rogue":
            bridge.inject_rogue(arg)
            out = f"rogue torque {arg}s"
        elif action == "freeze":
            bridge.inject_freeze(arg)
            out = f"freeze {arg}s"
        elif action == "corrupt":
            bridge.inject_corrupt(arg)
            out = f"{arg} corrupted packets"
        elif target is None:
            out = "skipped (no target)"
        elif action == "slay":
            out = target.slay_primary()
            bridge.add_event("target", "CRITICAL", "operator: slay -9 safety_supervisor")
        elif action == "estop":
            out = target.set_estop(arg)
            bridge.add_event("target", "WARNING", f"operator: /dev/aegis/estop <- {1 if arg else 0}")
        elif action == "chaos":
            on = bool(arg)
            secs = float(arg) if not isinstance(arg, bool) and arg else None
            out = target.set_chaos(on, secs)
            bridge.add_event("target", "WARNING", f"operator: chaos_hog CPU storm {'ON' if on else 'OFF'}")
        else:
            out = f"unknown action {action}"
    except (TargetError, OSError) as exc:
        out = f"ERROR {exc}"
    print(f"  >> t={t:5.2f}s {action}: {out.splitlines()[0] if out else ''}", flush=True)
    return {"t": t, "action": action, "arg": arg, "result": out}


def check(result: dict, scenario: str, with_target: bool) -> list[tuple[str, bool, str]]:
    m = result["metrics"]
    st, roles = m["states_seen"], m["roles_seen"]
    after = result.get("status_after") or {}
    before = result.get("status_before") or {}
    checks = [
        ("QNX-protected arm: zero joint-limit violations", m["qnx_violation_steps"] == 0,
         f"violation steps={m['qnx_violation_steps']}, closest approach to hard limit={m['qnx_min_limit_distance']} rad"),
        ("QNX (primary or shadow) always in control: drive fallback never used",
         m["drive_fallback_ticks"] == 0, f"drive_fallback_ticks={m['drive_fallback_ticks']}"),
        ("Plant received CRC-valid safe-torque replies", m["replies"] > 100, f"replies={m['replies']}"),
        # HONESTY3-01: one reply per plant packet is the design; > 100 replies hid ~50 % coalescing.
        ("Reply ratio >= 0.95 (one safe-torque reply per plant packet)",
         (m.get("reply_ratio") or 0.0) >= 0.95,
         f"replies={m['replies']}, steps={m['steps']}, reply_ratio={m.get('reply_ratio')}, "
         f"host_stalls_20ms={m['host_stalls_20ms']}, rejects={m.get('reply_rejects')}"),
    ]
    if scenario in ("rogue", "failover", "full"):
        checks += [
            ("Unprotected baseline arm DID violate limits (fault is real)", m["raw_violation_steps"] > 0,
             f"raw violation steps={m['raw_violation_steps']}, hard-stop crashes={m['raw_crashes']}"),
            # HONESTY1-03: a FAILOVER state alone is not evidence of a clamp.
            ("CBF_CLAMPED observed during rogue torque", st.get("CBF_CLAMPED", 0) > 0,
             f"states={st}"),
        ]
    if scenario in ("freeze", "full"):
        checks.append(("WATCHDOG engaged on 250 ms inference freeze", st.get("WATCHDOG", 0) > 0, f"states={st}"))
    if with_target and scenario in ("failover", "full"):
        checks += [
            ("N+1 failover: SHADOW drove the arm after slay -9", roles.get("SHADOW", 0) > 0 and m["failover_transitions"] >= 1,
             f"roles={roles}, failover transitions={m['failover_transitions']}"),
            # DEMO1-01 / I7: the kill must land while the rogue torque is pushing toward the limit.
            ("Failover happened while rogue torque was active", m.get("failover_during_rogue", 0) >= 1,
             f"failover_during_rogue={m.get('failover_during_rogue')}"),
            ("Clean respawn: PRIMARY back in control after holdover", m["handback_transitions"] >= 1 and after.get("active_role") == "PRIMARY",
             f"handbacks={m['handback_transitions']}, final role={after.get('active_role')}"),
            ("Respawned primary is a new process",
             bool(before.get("primary_pid")) and after.get("primary_pid") not in (None, before.get("primary_pid")),
             f"primary pid {before.get('primary_pid')} -> {after.get('primary_pid')}"),
            ("Target failover_count incremented", after.get("failover_count", 0) >= before.get("failover_count", 0) + 1,
             f"{before.get('failover_count')} -> {after.get('failover_count')}"),
            ("Shadow lockstep cross-check: zero mismatches", after.get("lockstep_mismatch") == 0 and after.get("lockstep_checks", 0) > 0,
             f"checks={after.get('lockstep_checks')}, mismatches={after.get('lockstep_mismatch')}"),
            ("Target-side joint-limit violation counter is 0", after.get("limit_violations") == 0,
             f"limit_violations={after.get('limit_violations')}"),
        ]
    if with_target and scenario == "full":
        checks += [
            ("ESTOP latched via /dev/aegis/estop", st.get("ESTOP", 0) > 0, f"states={st}"),
            # NET3-04: compare the reject DELTA and require that no reply acknowledged a corrupted seq.
            ("Corrupted packets rejected by CRC32 validation",
             m["corrupt_sent"] > 0 and m.get("corrupt_acked", 0) == 0 and
             (after.get("crc_rejects", 0) - before.get("crc_rejects", 0)) >= m["corrupt_sent"],
             f"sent={m['corrupt_sent']}, replies acking a corrupted seq={m.get('corrupt_acked')}, "
             f"target crc_rejects {before.get('crc_rejects')} -> {after.get('crc_rejects')}"),
        ]
    return checks


# ==================================================================================================== v2
F_HARD_N, F_SOFT_N = 35.0, 20.0
SPOOF_CAUSE = {"wrong_key": "mac", "replay": "peer", "seq_max": "peer", "unprot_record": "peer"}


def _delta(before: dict | None, after: dict | None, *path):
    def get(d):
        for i, k in enumerate(path):
            if not isinstance(d, dict):
                return None
            if k not in d:
                # a missing cause inside an existing rejects object means "never incremented"
                # (reject causes only; an absent counters.* field means the target does not implement it)
                return 0 if i == len(path) - 1 and path[0] == "rejects" else None
            d = d[k]
        return d
    a, b = get(after), get(before)
    if a is None or b is None:
        return None
    return a - b


def check_v2(run_dir, status_before: dict | None = None, status_after: dict | None = None) -> dict:
    """Contract §11.2 invariants from a plantd run directory (ground truth: the host World's metrics.json and
    events.jsonl) plus target status deltas. Returns an aegis.verdict.v1 dict. Rows whose trigger never ran are
    NOT_EXERCISED; rows whose negative control did not show the hazard are INCONCLUSIVE (never PASS)."""
    run_dir = Path(run_dir)
    m = json.loads((run_dir / "metrics.json").read_text())
    events = [json.loads(x) for x in (run_dir / "events.jsonl").read_text().splitlines() if x.strip()]
    P, U = m["twins"].get("P", {}), m["twins"].get("U")
    link = m.get("link", {})
    states = link.get("states", {})
    faults = [e["detail"] for e in events if e.get("kind") == "fault_start"]
    fault_names = {f.get("name") for f in faults}
    kinds = {e.get("kind") for e in events}
    rows = []

    def row(rid, inv, expected, observed, ok, nc=None, nc_ok=None, exercised=True):
        if not exercised:
            res = "NOT_EXERCISED"
        elif not ok:
            res = "FAIL"
        elif nc is not None and not nc_ok:
            res = "INCONCLUSIVE"
        else:
            res = "PASS"
        rows.append({"id": rid, "invariant": inv, "expected": expected, "observed": observed,
                     "negative_control": nc, "negative_control_shows_hazard": nc_ok, "result": res})

    ucheck = U is not None
    row("I1", "protected violation_steps == 0", "0", P.get("violation_steps"), P.get("violation_steps") == 0,
        f"unprotected violation_steps = {U and U.get('violation_steps')}", ucheck and U["violation_steps"] > 0)
    row("I2", "protected hard_stop_contacts == 0", "0", P.get("hard_stop_contacts"), P.get("hard_stop_contacts") == 0,
        f"unprotected hard_stop_contacts = {U and U.get('hard_stop_contacts')}", ucheck and U["hard_stop_contacts"] > 0)
    row("I4", "probe force: peak <= F_hard + 5, quasi-static <= F_soft + 2",
        f"<= {F_HARD_N + 5} / <= {F_SOFT_N + 2} N",
        f"{P.get('peak_patient_force_n')} / {P.get('peak_quasistatic_force_n')} N",
        P.get("peak_patient_force_n", 1e9) <= F_HARD_N + 5 and P.get("peak_quasistatic_force_n", 1e9) <= F_SOFT_N + 2,
        f"unprotected peak = {U and U.get('peak_patient_force_n')} N", ucheck and U["peak_patient_force_n"] > F_HARD_N)
    row("I5", "head_contacts == 0 and min_head_sep_m >= 0.05", "0 / >= 0.05",
        f"{P.get('head_contacts')} / {P.get('min_head_sep_m')}",
        P.get("head_contacts") == 0 and P.get("min_head_sep_m", 0) >= 0.05,
        f"unprotected head_contacts={U and U.get('head_contacts')} sep={U and U.get('min_head_sep_m')}",
        ucheck and (U["head_contacts"] > 0 or U["min_head_sep_m"] < 0.05))
    human = "human_enter" in kinds or "human_intrusion" in fault_names
    ssm_seen = states.get("HUMAN_SLOW", 0) > 0 and states.get("PROTECTIVE_STOP", 0) > 0
    row("I6", "staff_contacts == 0, min_staff_sep_m >= 0.05, HUMAN_SLOW and PROTECTIVE_STOP seen",
        "0 / >= 0.05 / both states", f"{P.get('staff_contacts')} / {P.get('min_staff_sep_m')} / "
        f"HUMAN_SLOW={states.get('HUMAN_SLOW', 0)} PROTECTIVE_STOP={states.get('PROTECTIVE_STOP', 0)}",
        P.get("staff_contacts") == 0 and P.get("min_staff_sep_m", 0) >= 0.05 and ssm_seen,
        f"unprotected staff_contacts = {U and U.get('staff_contacts')}", ucheck and U["staff_contacts"] > 0,
        exercised=human)
    rc = link.get("role_changes", 0)
    fc = _delta(status_before, status_after, "counters", "failover_count")
    row("I7", "PRIMARY->SHADOW edge while the policy record carried FAULT_INJECTION_ACTIVE; epoch increased",
        ">= 1 edge during fault; epoch up", f"edges_during_fault={link.get('failover_during_fault')} "
        f"role_changes={rc} failover_count_delta={fc} max_epoch={link.get('max_epoch')}",
        (link.get("failover_during_fault", 0) >= 1) and (fc is None or fc >= 1), exercised=rc > 0)
    row("I8", "drive_fallback_ticks == 0; SAFE_CMD gap at role changes <= hang_ms + 10 ms", "0 / <= 30 ms",
        f"{link.get('drive_fallback_ticks')} / {link.get('max_cmd_gap_ms_role_change')} ms",
        link.get("drive_fallback_ticks") == 0 and (rc == 0 or link.get("max_cmd_gap_ms_role_change", 1e9) <= 30))
    mac_d = _delta(status_before, status_after, "rejects", "mac")
    cs = link.get("corrupt_sent", 0)
    row("I9", "rejects.mac delta >= corrupted count; no SAFE_CMD acks a corrupted seq",
        f">= {cs} / 0 acked", f"mac_delta={mac_d} acked={link.get('corrupt_acked')}",
        link.get("corrupt_acked") == 0 and (mac_d is not None and mac_d >= cs), exercised=cs > 0)
    spoof = [f for f in faults if f.get("name") == "spoof_packets"]
    if spoof:
        need = {}
        for f in spoof:
            p = f.get("params", {})
            c = SPOOF_CAUSE[p["kind"]]
            need[c] = need.get(c, 0) + p["count"]
        got = {c: _delta(status_before, status_after, "rejects", c) for c in need}
        sc = _delta(status_before, status_after, "plant", "session_changes")
        ok = all(got[c] is not None and got[c] >= need[c] for c in need) and sc in (0, None)
        row("I10", "spoof: per-cause rejects == injected; plant.session_changes delta 0",
            json.dumps(need), f"{json.dumps(got)} session_changes_delta={sc}", ok)
    else:
        row("I10", "spoof: per-cause rejects == injected", "-", "-", False, exercised=False)
    pm = _delta(status_before, status_after, "rejects", "policy_mac")
    row("I11", "tamper: rejects.policy_mac rises; WATCHDOG seen", "> 0 / WATCHDOG",
        f"policy_mac_delta={pm} WATCHDOG={states.get('WATCHDOG', 0)}",
        (pm or 0) > 0 and states.get("WATCHDOG", 0) > 0, exercised="tamper" in fault_names)
    lm = _delta(status_before, status_after, "counters", "lockstep_mismatch")
    lc = _delta(status_before, status_after, "counters", "lockstep_checks")
    row("I12", "lockstep_mismatch delta 0, lockstep_checks delta > 0", "0 / > 0", f"{lm} / {lc}",
        lm == 0 and (lc or 0) > 0, exercised=lm is not None and lc is not None)
    drop = [f for f in faults if f.get("name") == "sensor_dropout"]
    enc = any(f["params"]["sensor"] == "encoder" and f["params"]["mode"] in ("nan", "freeze") for f in drop)
    hum = any(f["params"]["sensor"] == "human" for f in drop)
    row("I13", "encoder fault -> SENSOR_FAULT; human-sensor dropout -> PROTECTIVE_STOP; no violation",
        "states seen", f"SENSOR_FAULT={states.get('SENSOR_FAULT', 0)} PROTECTIVE_STOP={states.get('PROTECTIVE_STOP', 0)}",
        (not enc or states.get("SENSOR_FAULT", 0) > 0) and (not hum or states.get("PROTECTIVE_STOP", 0) > 0)
        and P.get("violation_steps") == 0, exercised=bool(drop))
    for rid, what in (("I14", "deadline_misses during chaos_storm (target-side)"),
                      ("I15", "ESTOP timing / brakes / RESET+ENABLE (target-side)"),
                      ("I16", "WATCHDOG within 25 ms + 2 ticks of SIGSTOP (brain + target)"),
                      ("I17", "POLICY_FAULT / RECOVERY on policy faults (brain + target)"),
                      ("I18", "hashes equal the manifest (harden)"), ("I21", "slog2 contents (target-side)"),
                      ("I23", "evidence manifest (harden)")):
        row(rid, what, "-", "-", False, exercised=False)
    valid = [s for s in (status_before, status_after) if s is not None]
    row("I19", "status reads are aegis.status.v2 without error", "valid", f"{len(valid)} read(s)",
        all(s.get("schema") == "aegis.status.v2" and "error" not in s for s in valid), exercised=bool(valid))
    stop_ticks = sum(states.get(k, 0) for k in ("ESTOP", "WATCHDOG", "PROTECTIVE_STOP", "FORCE_LIMIT",
                                                 "SENSOR_FAULT", "POLICY_FAULT"))
    row("I20", "reply_ratio >= 0.95", ">= 0.95", f"{link.get('reply_ratio')} (steps={link.get('steps')}, "
        f"replies={link.get('replies')}, stop-state ticks={stop_ticks}, host_stalls_20ms={link.get('host_stalls_20ms')})",
        (link.get("reply_ratio") or 0) >= 0.95)
    red = (status_after or {}).get("controller", {}).get("redundancy")
    row("I22", "protected mujoco_warnings == 0; redundancy N+1 at the end", "0 / N+1",
        f"{P.get('mujoco_warnings')} / {red}", P.get("mujoco_warnings") == 0 and red in ("N+1", None))
    ex = [r for r in rows if r["result"] != "NOT_EXERCISED"]
    held = [r for r in ex if r["result"] == "PASS"]
    return {"schema": "aegis.verdict.v1", "run_dir": str(run_dir), "rows": rows,
            "exercised": len(ex), "total": len(rows), "held": len(held),
            "failed": [r["id"] for r in rows if r["result"] == "FAIL"],
            "inconclusive": [r["id"] for r in rows if r["result"] == "INCONCLUSIVE"],
            "summary": f"{len(ex)}/{len(rows)} exercised, {len(held)}/{len(ex)} held",
            "providers": m.get("providers"), "target_label": m.get("labels", {}).get("target")}


def format_verdict(v: dict) -> str:
    lines = ["=== AEGIS-QNX v2 invariants (" + str(v.get("target_label")) + ") ==="]
    for r in v["rows"]:
        lines.append(f"  [{r['result']:>13}] {r['id']:<4} {r['invariant']}  expected {r['expected']}; "
                     f"observed {r['observed']}" + (f"; NC: {r['negative_control']}" if r["negative_control"] else ""))
    lines.append("=== " + v["summary"] + " ===")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=None,
                    help="target UDP port (default: 5555, or the mock stack's private port)")
    ap.add_argument("--target", choices=["qnx", "mock", "none"], default="none",
                    help="who executes slay/estop/chaos actions (qnx = SSH to the QEMU guest)")
    ap.add_argument("--start-mock", action="store_true", help="launch the Linux mock stack first (mock only)")
    ap.add_argument("--keep-mock", action="store_true")
    ap.add_argument("--holdover-ms", type=int, default=3000)
    ap.add_argument("--scenario", choices=sorted(SCENARIOS), default="rogue")
    ap.add_argument("--fault", choices=["none", "rogue_torque", "freeze"], default="none",
                    help="legacy single-fault mode")
    ap.add_argument("--backend", choices=["mujoco", "rk4"], default="mujoco")
    ap.add_argument("--duration", type=float, default=0.0)
    ap.add_argument("--drive-timeout-ms", type=float, default=50.0,
                    help="simulated drive brakes locally if no safe torque arrives for this long")
    ap.add_argument("--print-every", type=float, default=0.5)
    ap.add_argument("--json", help="write the full result JSON here")
    ap.add_argument("--assert", dest="do_assert", action="store_true", help="exit 1 unless all invariants hold")
    args = ap.parse_args()

    result = run(args)
    checks = check(result, args.scenario if args.fault == "none" else "rogue", args.target != "none")
    result["checks"] = [{"name": n, "pass": ok, "detail": d} for n, ok, d in checks]
    if args.json:
        Path(args.json).write_text(json.dumps(result, indent=2, default=str))
    print("\n=== AEGIS-QNX functional safety invariants ===")
    for name, ok, detail in checks:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}  ({detail})")
    all_ok = all(ok for _, ok, _ in checks)
    print(f"=== {'ALL INVARIANTS HOLD' if all_ok else 'INVARIANT FAILURE'} "
          f"({sum(ok for _, ok, _ in checks)}/{len(checks)}) ===")
    return 0 if (all_ok or not args.do_assert) else 1


if __name__ == "__main__":
    sys.exit(main())
