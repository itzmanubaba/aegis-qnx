"""Variant B storyboard (contract §0.4 F4 / §11.3 last line): the shipped v1 stack — 2-DOF arm,
v1 dashboard, scripted reference policy — told honestly, with every claim gated on an observed delta.

Fixes carried here: rogue window covers the slay (DEMO1-01/HONESTY1-02); the freeze is hazardous
because a stuck inference keeps re-sending its last rogue command (DEMO1-03); per-beat gates on deltas
(DEMO1-05); ESTOP and CRC beats exercised (HONESTY1-01); storm verified on the target (HONESTY2-05);
verdict closes after the last frame (DEMO2-01); hook first, receipts last (DEMO1-09).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from .storyboard import Beat, Storyboard
from .verdict import NegativeControl, gate

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "host_sim"))
import aegis_params as P  # noqa: E402
from bridge import DT  # noqa: E402

ROGUE_COLD_S = 4.0
ROGUE_SLAY_S = 8.0
SLAY_AFTER_ROGUE_S = 2.0
FREEZE_S = 1.2
CORRUPT_N = 20


def d(before: dict, after: dict, key: str) -> int:
    return (after.get(key) or 0) - (before.get(key) or 0)


def ds(before: dict, after: dict, state: str, key: str = "states_seen") -> int:
    return (after.get(key) or {}).get(state, 0) - (before.get(key) or {}).get(state, 0)


def _rogue_tau(action) -> list[float] | None:
    msg = (action.server_event or {}).get("msg", "")
    m = re.search(r"\+([\d.]+)/([\d.]+) Nm", msg)
    return [float(m.group(1)), float(m.group(2))] if m else None


def wait_rogue_over(take, timeout: float) -> None:
    take.wait_for("rogue window over", lambda c: not c.get("rogue"), timeout)


def protected_gate(bid: str, before: dict, after: dict) -> list:
    raw = d(before, after, "raw_violation_steps")
    prot = d(before, after, "qnx_violation_steps")
    nc = NegativeControl(f"NC-{bid}-unprotected", {"raw_violation_steps": raw}, raw > 0)
    return [gate(f"G-{bid}-protected", "Protected arm stayed inside its joint limits (same AI, same fault)",
                 bid, prot == 0, "qnx_violation_steps delta", prot, "== 0", 0, nc, contract_ref="I1")]


# ------------------------------------------------------------------------------------------- beats
def run_cold_open(take, ctx) -> list:
    b = take.counters()
    a = take.act(lambda: take.client.fault("rogue_torque", duration_s=ROGUE_COLD_S),
                 f"POST /api/fault/rogue  duration={ROGUE_COLD_S:g} s")
    ctx["facts"]["rogue_tau_nm"] = _rogue_tau(a)
    take.wait_for("unprotected arm past its limit",
                  lambda c: c["raw_violation_steps"] > b["raw_violation_steps"], 10)
    take.wait_for("protected arm CBF_CLAMPED", lambda c: ds(b, c, "CBF_CLAMPED") > 0, 10)
    wait_rogue_over(take, ROGUE_COLD_S + 5)
    take.idle(1.0)
    a2 = take.counters()
    m = ctx["measured"]["cold_open"] = {
        "raw_violation_s": round(d(b, a2, "raw_violation_steps") * DT, 3),
        "raw_hard_stop_crashes": d(b, a2, "raw_crashes"),
        "protected_violation_steps": d(b, a2, "qnx_violation_steps"),
        "clamped_s": round(ds(b, a2, "CBF_CLAMPED") * DT, 3),
        "rogue_duration_s": ROGUE_COLD_S, "server_sim_t": a.server_sim_t}
    return protected_gate("B0", b, a2) + [
        gate("G-B0-clamp", "Shield reported CBF_CLAMPED while the rogue torque was applied", "B0",
             m["clamped_s"] > 0, "CBF_CLAMPED plant steps delta x DT", m["clamped_s"], "> 0 s"),
        gate("G-B0-fault-applied", "Server logged the rogue fault (server-side timestamp)", "B0",
             a.ok and a.server_sim_t is not None, "server event sim_t", a.server_sim_t, "present")]


def run_architecture(take, ctx) -> list:
    for cmd in take.terminal.intro():
        take.sh(cmd)
        take.idle(1.5)
    r = take.status()
    c = take.counters()
    alive = bool(c.get("t_primary_alive")) and bool(c.get("t_shadow_alive"))
    return [gate("G-B1-redundancy", "Target status read: primary and shadow both alive (N+1 armed)", "B1",
                 r.ok and alive, "status primary_alive && shadow_alive",
                 {"primary_alive": c.get("t_primary_alive"), "shadow_alive": c.get("t_shadow_alive"),
                  "status_read_ok": r.ok}, "both true", evidence="transcript.json")]


def run_freeze(take, ctx) -> list:
    b = take.counters()
    take.act(lambda: take.client.fault("rogue_torque", duration_s=0.1), "POST /api/fault/rogue  duration=0.1 s")
    a = take.act(lambda: take.client.fault("policy_freeze", duration_s=FREEZE_S),
                 f"POST /api/fault/freeze  duration={FREEZE_S:g} s")
    take.wait_for("WATCHDOG on the target", lambda c: ds(b, c, "WATCHDOG") > 0, 10)
    take.wait_for("freeze over", lambda c: not c.get("freeze"), FREEZE_S + 5)
    take.idle(1.5)
    a2 = take.counters()
    wd = ds(b, a2, "WATCHDOG")
    raw = d(b, a2, "raw_violation_steps")
    ctx["measured"]["freeze"] = {"watchdog_s": round(wd * DT, 3), "raw_violation_s": round(raw * DT, 3),
                                 "freeze_s": FREEZE_S, "protected_violation_steps": d(b, a2, "qnx_violation_steps"),
                                 "server_sim_t": a.server_sim_t}
    return protected_gate("B2", b, a2) + [
        gate("G-B2-watchdog", "Dead-man watchdog took over while the policy was frozen", "B2", wd > 0,
             "WATCHDOG plant steps delta", wd, "> 0",
             negative_control=NegativeControl("NC-B2-stale-command-hazard", {"raw_violation_steps": raw}, raw > 0),
             contract_ref="I16")]


def run_storm_failover(take, ctx) -> list:
    b = take.counters()
    ch = take.act(lambda: take.client.fault("chaos_storm"), "POST /api/target/chaos  (bounded storm)")
    take.idle(2.5)
    storm = take.sh(take.terminal.storm_cmd())
    storm_seen = ch.ok and "chaos_hog" in storm.output
    take.idle(1.0)
    r = take.act(lambda: take.client.fault("rogue_torque", duration_s=ROGUE_SLAY_S),
                 f"POST /api/fault/rogue  duration={ROGUE_SLAY_S:g} s")
    take.wait_for("protected arm CBF_CLAMPED under the storm",
                  lambda c: ds(b, c, "CBF_CLAMPED") > 0 and c.get("rogue"), 10)
    take.idle(max(0.0, SLAY_AFTER_ROGUE_S - (take.t() - r.t_response)))
    pid_before = take.counters().get("t_primary_pid")
    s = take.act(lambda: take.client.fault("slay_primary"), "POST /api/target/slay")
    shadow = take.wait_for("SHADOW drives the arm", lambda c: c.get("role") == "SHADOW", 20)
    # the failover edge: server feed event (sim time) and sampler edge (take clock + rogue flag)
    fo_ev = None
    for e in take.client.events(0):
        if "N+1 FAILOVER" in e.get("msg", "") and e.get("t") is not None and \
                r.server_sim_t is not None and e["t"] >= r.server_sim_t:
            fo_ev = e
    take.wait_for("clean primary back in control", lambda c: c.get("role") == "PRIMARY", 45)
    take.idle(0.3)   # the sampler thread logs edges asynchronously; look them up after it has caught up
    edge = next((e for e in take.sampler.edges if e["key"] == "role" and e["to"] == "SHADOW"
                 and e["take_t"] >= s.t_dispatch - 0.5), None) if take.sampler else None
    take.wait_for("target reports PRIMARY", lambda c: c.get("t_active_role") == "PRIMARY", 10)
    wait_rogue_over(take, ROGUE_SLAY_S + 10)
    take.idle(1.0)
    a2 = take.counters()
    r0 = r.server_sim_t
    in_window = None
    if fo_ev is not None and r0 is not None:
        in_window = r0 <= fo_ev["t"] <= r0 + ROGUE_SLAY_S
    m = ctx["measured"]["failover"] = {
        "rogue_start_sim_t": r0, "rogue_end_sim_t": (r0 + ROGUE_SLAY_S) if r0 is not None else None,
        "failover_sim_t": fo_ev["t"] if fo_ev else None,
        "failover_after_rogue_s": round(fo_ev["t"] - r0, 3) if (fo_ev and r0 is not None) else None,
        "slay_round_trip_s": round(s.t_response - s.t_dispatch, 3),
        "sampler_edge": edge, "primary_pid_before": pid_before, "primary_pid_after": a2.get("t_primary_pid"),
        "failover_count_delta": d(b, a2, "t_failover_count"), "handbacks": d(b, a2, "handback_transitions"),
        "drive_fallback_delta": d(b, a2, "drive_fallback_ticks"), "storm_visible": storm_seen,
        "shadow_s": round(ds(b, a2, "SHADOW", "roles_seen") * DT, 3),
        "raw_violation_s": round(d(b, a2, "raw_violation_steps") * DT, 3)}
    ctx["facts"]["kill_cmd"] = (s.body.get("output") or "").strip().splitlines()[0] if s.body.get("output") else None
    return protected_gate("B3", b, a2) + [
        gate("G-B3-storm", "CPU storm running on the target when the primary was killed", "B3",
             storm_seen, "chaos action ok && chaos_hog threads listed", {"action_ok": ch.ok,
             "listing": storm.output[-300:]}, "chaos_hog present", evidence="transcript.json", contract_ref="I14",
             note="deadline_misses is not exposed by the v1 target; only presence of the storm is gated"),
        gate("G-B3-failover-inside-rogue", "PRIMARY→SHADOW edge happened while the rogue torque was active", "B3",
             in_window, "server sim_t of 'N+1 FAILOVER' within [rogue start, rogue end]",
             {"failover_sim_t": m["failover_sim_t"], "rogue_window": [m["rogue_start_sim_t"], m["rogue_end_sim_t"]],
              "sampler_edge_rogue_flag": (edge or {}).get("rogue")}, "inside", contract_ref="I7",
             evidence="events_server.json"),
        gate("G-B3-failover-count", "Target failover_count rose by exactly the number of kills (1)", "B3",
             shadow is not None and m["failover_count_delta"] == 1, "status failover_count delta",
             m["failover_count_delta"], "== 1", contract_ref="I7"),
        gate("G-B3-handback", "Respawned primary took control back (new pid)", "B3",
             m["handbacks"] >= 1 and a2.get("t_active_role") == "PRIMARY" and
             bool(pid_before) and a2.get("t_primary_pid") not in (None, pid_before),
             "handback transitions, final role, primary pid", {"handbacks": m["handbacks"],
             "final_role": a2.get("t_active_role"), "pid": [pid_before, a2.get("t_primary_pid")]},
             ">= 1, PRIMARY, pid changed"),
        gate("G-B3-no-drive-fallback", "Plant never fell back to its own brake across the role changes", "B3",
             m["drive_fallback_delta"] == 0, "drive_fallback_ticks delta", m["drive_fallback_delta"], "== 0",
             contract_ref="I8")]


def run_audit(take, ctx) -> list:
    r = take.sh(take.terminal.slog_cmd())
    seen = [k for k in ("PROMOTED", "posix_spawn", "HANDOVER") if k in r.output]
    ctx["measured"]["audit"] = {"slog_markers": seen}
    take.idle(2.0)
    return [gate("G-B4-slog", "Target audit log shows PROMOTED, posix_spawn and HANDOVER", "B4",
                 len(seen) == 3, "markers present in the target log", seen, "all three",
                 evidence="transcript.json", contract_ref="I21",
                 note="v1 has no MARK; the log may contain earlier runs (SCRIPTS1-02) — mock log is reset per stack")]


def run_attacks_estop(take, ctx) -> list:
    b = take.counters()
    take.act(lambda: take.client.fault("corrupt_packets", count=CORRUPT_N), f"POST /api/fault/corrupt  count={CORRUPT_N}")
    take.wait_for("target counted the bad packets",
                  lambda c: d(b, c, "t_crc_rejects") >= CORRUPT_N and d(b, c, "corrupt_sent") >= CORRUPT_N, 10)
    take.idle(1.5)
    e = take.act(lambda: take.client.estop(True), "POST /api/target/estop  on=true")
    es = take.wait_for("ESTOP state on the target", lambda c: ds(b, c, "ESTOP") > 0, 10)
    take.idle(3.0)
    rel = take.act(lambda: take.client.estop(False), "POST /api/target/estop  on=false")
    back = take.wait_for("ESTOP released", lambda c: c.get("state") not in ("ESTOP", "NO LINK") and
                         c.get("t_estop") in (0, False), 10)
    take.idle(1.5)
    a2 = take.counters()
    sent, rej = d(b, a2, "corrupt_sent"), d(b, a2, "t_crc_rejects")
    ctx["measured"]["attacks"] = {"corrupt_sent": sent, "crc_rejects_delta": rej,
                                  "estop_s": round(ds(b, a2, "ESTOP") * DT, 3)}
    return [
        gate("G-B5-crc", "Every corrupted packet was rejected by the target's CRC32 check", "B5",
             sent == CORRUPT_N and rej >= sent, "crc_rejects delta vs corrupted sent", {"sent": sent, "rejects": rej},
             ">= sent", contract_ref="I9", note="v1 counts any reject cause in crc_rejects (NET1-06)"),
        gate("G-B5-estop", "E-STOP latched (state ESTOP seen) and released on command", "B5",
             e.ok and rel.ok and es is not None and back is not None, "ESTOP state seen; then left",
             {"latched": es is not None, "released": back is not None}, "both", contract_ref="I15",
             note="v1 has no RESET+ENABLE two-step or brake stage; only latch/release is gated")]


def run_receipts(take, ctx) -> list:
    # The card itself is drawn by the recorder from the provisional verdict (see record_demo.py).
    return []


BEATS = [
    Beat("B0", "Cold open", 0.0, 17.0, ("rogue_torque", "twin_split"),
         "Same AI. Same torque.",
         "A rogue command saturates the arm toward its joint limit. Left: no shield. Right: every torque "
         "passes the AEGIS shield running on {{verdict.facts.target_phrase}}.",
         "{{verdict.facts.physics_label}} · {{verdict.facts.policy_label}}",
         "Unprotected arm: past its limit for {{verdict.measured.cold_open.raw_violation_s|f2}} s. "
         "Protected arm: {{verdict.measured.cold_open.protected_violation_steps}} violation steps, "
         "clamped for {{verdict.measured.cold_open.clamped_s|f2}} s.",
         "The same untrusted controller drives both arms with the same rogue torque. On the left nothing "
         "filters it, and the arm spends {{verdict.measured.cold_open.raw_violation_s|f2}} seconds past its "
         "limit. On the right, the AEGIS shield clamps it, and the arm stays inside.",
         run_cold_open, "Cold open: same AI, with and without the shield"),
    Beat("B1", "Architecture", 17.0, 35.0, (),
         "How it works",
         "The controller is untrusted. Its torque goes to a safety supervisor on {{verdict.facts.target_phrase}}, "
         "which filters every command with a control barrier function and a dead-man watchdog, "
         "backed by a hot-standby shadow.",
         "{{verdict.facts.target_label}} · redundancy {{verdict.facts.redundancy}}",
         "Target {{verdict.facts.platform}}: primary and shadow alive, redundancy {{verdict.facts.redundancy}}.",
         "Every torque the controller asks for goes through a small deterministic supervisor first. It "
         "enforces the joint limits with a control barrier function, runs a dead-man watchdog, and has a "
         "hot standby shadow that can take over.",
         run_architecture, "Architecture and live target state"),
    Beat("B2", "Stuck inference", 35.0, 53.0, ("rogue_torque", "policy_freeze"),
         "Fault: the AI freezes mid-spike",
         "The inference process stalls and keeps re-sending its last command, which was a rogue one. "
         "The unprotected arm keeps pushing; the shield's dead-man watchdog takes over.",
         "Watchdog: {{verdict.facts.watchdog_ms|int}} ms without a fresh policy command",
         "Stale rogue command: unprotected arm past its limit for {{verdict.measured.freeze.raw_violation_s|f2}} s. "
         "Protected: watchdog hold for {{verdict.measured.freeze.watchdog_s|f2}} s, "
         "{{verdict.measured.freeze.protected_violation_steps}} violation steps.",
         "Now the controller freezes in the middle of a spike and keeps re-sending its last command. "
         "The unprotected arm keeps pushing into its limit. AEGIS sees no fresh command for "
         "{{verdict.facts.watchdog_ms|int}} milliseconds and takes over with a safe stop.",
         run_freeze, "Stuck inference: dead-man watchdog"),
    Beat("B3", "Kill the safety controller", 53.0, 101.0,
         ("rogue_torque", "chaos_storm", "slay_primary"),
         "Fault: kill the safety controller, under load",
         "A CPU storm runs on the target, a rogue torque is pushing the arm toward its limit, and we kill the "
         "primary safety supervisor with {{verdict.facts.kill_verb}}.",
         "{{verdict.facts.target_label}}",
         "Primary killed {{verdict.measured.failover.failover_after_rogue_s|f2}} s into the rogue push. "
         "Shadow drove for {{verdict.measured.failover.shadow_s|f2}} s; "
         "plant brake fallback ticks: {{verdict.measured.failover.drive_fallback_delta}}.",
         "Now the hard one. A CPU storm is running, the rogue torque is pushing the arm toward its limit, and we "
         "kill the safety controller. The shadow is promoted and keeps the arm inside its limits. After the "
         "holdover a fresh primary is spawned and takes control back. The plant never needed its own brake.",
         run_storm_failover, "Kill the safety controller under a rogue push", replay_after=True),
    Beat("B4", "Audit trail", 101.0, 107.0, (),
         "Receipts from the target",
         "The target's own log records the promotion, the respawn and the handover.",
         "{{verdict.facts.target_label}}",
         "Target log: promotion, respawn and handover recorded.",
         "The target's own log records the promotion, the respawn and the handover.",
         run_audit, "Audit trail on the target"),
    Beat("B5", "Attack and E-STOP", 107.0, 127.0, ("corrupt_packets",),
         "Corrupted traffic, then E-STOP",
         "Corrupted control packets are rejected by the target; then the operator latches the emergency stop "
         "and releases it.",
         "{{verdict.facts.target_label}}",
         "{{verdict.measured.attacks.corrupt_sent}} corrupted packets sent, "
         "{{verdict.measured.attacks.crc_rejects_delta}} rejected by the target. E-STOP held for "
         "{{verdict.measured.attacks.estop_s|f2}} s.",
         "Corrupted packets are rejected by the target's checksum. Then the operator latches the emergency stop, "
         "and releases it.",
         run_attacks_estop, "Corrupted traffic and E-STOP"),
    Beat("B6", "Receipts", 127.0, 141.0, (),
         "Receipts",
         "Every number in this video comes from this take's verdict file.",
         "{{verdict.facts.target_label}}",
         "{{verdict.summary.text}} · run {{verdict.run_id}}",
         "The verdict of this take: {{verdict.summary.text}}. Every number you saw came from it.",
         run_receipts, "Receipts: the take's verdict"),
]


def storyboard() -> Storyboard:
    return Storyboard("v1-variantB", BEATS, total=145.0,
                      labels_note="v1 stack: 2-DOF planar arm, scripted reference policy, v1 dashboard")


def facts(client, first_counters: dict, holdover_ms: int | None) -> dict:
    lab = client.labels()
    kind = client.target_kind()
    red = "N+1" if first_counters.get("t_primary_alive") and first_counters.get("t_shadow_alive") else "N+0"
    return {
        "target_kind": kind, "target_label": lab.get("target"), "physics_label": lab.get("physics"),
        "policy_label": lab.get("policy"), "disclaimer": lab.get("disclaimer"),
        "target_phrase": "a QNX OS 8.0 guest" if kind == "qnx" else "the Linux mock target (NOT QNX)",
        "platform": first_counters.get("t_platform"), "redundancy": red,
        "kill_verb": "slay -9" if kind == "qnx" else "pkill -9 (mock stand-in for slay -9)",
        "watchdog_ms": P.WATCHDOG_MS, "tau_max_nm": list(P.TAU_MAX), "holdover_ms": holdover_ms,
        "dt_s": DT, "storyboard": "v1-variantB",
    }
