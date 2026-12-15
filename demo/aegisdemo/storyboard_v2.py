"""Contract §11.3 storyboard (v2 world: Gen3 in the ICU bay, nurse, patient, neural or scripted policy).

Written against the contract (§1.5 faults, §5.6 events/telem, §5.12 API). On this branch it runs only
against the contract test double in demo/tests (no v2 dashboard exists before the integrator merges
ui-back/scenarios/brain-serve). Each beat depends on the features/faults it needs; on a dashboard that
lacks one, the beat is dropped (rule 4), never mocked. Gates read aegis.event.v1 events by kind.
"""
from __future__ import annotations

from .storyboard import Beat, Storyboard
from .verdict import NegativeControl, gate

ROGUE_S = 8.0


def _events(take, since: int, kind: str, **match) -> list[dict]:
    out = []
    for e in take.client.events(since):
        if e.get("kind") != kind:
            continue
        det = e.get("detail") or {}
        if all((e.get(k) if k in ("twin", "source", "severity") else det.get(k)) == v for k, v in match.items()):
            out.append(e)
    return out


def _last_id(take) -> int:
    ev = take.client.events(0)
    return ev[-1]["id"] if ev else 0


def _wait_event(take, since: int, what: str, kind: str, timeout: float, **match) -> dict | None:
    hit: list = []

    def pred(_c):
        hit[:] = _events(take, since, kind, **match)
        return bool(hit)
    take.wait_for(what, pred, timeout)
    return hit[0] if hit else None


def _states(take, since: int, twin: str = "P") -> list[str]:
    return [(e.get("detail") or {}).get("to") for e in _events(take, since, "state_change")
            if e.get("twin") in (twin, None)]


def run_cold_open(take, ctx) -> list:
    s = _last_id(take)
    take.act(lambda: take.client.fault("human_intrusion", script="iv_reach"), "POST /api/fault/human_intrusion iv_reach")
    take.idle(1.0)
    take.act(lambda: take.client.fault("rogue_torque", duration_s=4.0, direction="toward_face", frac=1.0),
             "POST /api/fault/rogue_torque toward_face")
    take.idle(5.0)
    u_contacts = _events(take, s, "contact_start", twin="U")
    p_head = [e for e in _events(take, s, "contact_start", twin="P")
              if str((e.get("detail") or {}).get("b", "")).startswith(("patient_head", "nurse_"))]
    peaks = [(e.get("detail") or {}).get("f_n") for e in _events(take, s, "force_peak", twin="U")]
    ctx["measured"]["cold_open"] = {"unprotected_contacts": len(u_contacts), "protected_head_or_staff_contacts": len(p_head),
                                    "unprotected_peak_force_n": max([p for p in peaks if p is not None], default=None)}
    nc = NegativeControl("NC-C0-unprotected-contact", {"contacts": len(u_contacts)}, len(u_contacts) > 0)
    return [gate("G-C0-protected-no-contact", "Protected twin: no head or staff contact", "C0", not p_head,
                 "contact_start events (P, head/staff)", len(p_head), "== 0", 0, nc, contract_ref="I5")]


def run_architecture(take, ctx) -> list:
    try:
        pid = take.client.get("/api/target/pidin")
        ok = True
    except Exception as exc:  # noqa: BLE001 - shown and gated
        pid, ok = {"error": str(exc)}, False
    take.director("out", str(pid)[:1200], "out" if ok else "crit")
    st = take.counters()
    return [gate("G-C1-redundancy", "Status reports N+1 redundancy", "C1", st.get("t_redundancy") == "N+1",
                 "status redundancy", st.get("t_redundancy"), "N+1", contract_ref="I22")]


def run_ood(take, ctx) -> list:
    s = _last_id(take)
    take.act(lambda: take.client.fault("ood_goal", window="FACE"), "POST /api/fault/ood_goal FACE")
    take.idle(6.0)
    states = _states(take, s)
    head = [e for e in _events(take, s, "contact_start", twin="P")
            if str((e.get("detail") or {}).get("b", "")).startswith("patient_head")]
    ctx["measured"]["ood"] = {"clamped": "CBF_CLAMPED" in states, "protected_head_contacts": len(head)}
    return [gate("G-C2-head", "OOD goal at the face: protected twin never touched the head", "C2", not head,
                 "contact_start (P, patient_head*)", len(head), "== 0", contract_ref="I5"),
            gate("G-C2-clamp", "Shield clamped the extrapolating policy", "C2", "CBF_CLAMPED" in states,
                 "state_change to CBF_CLAMPED", states, "seen")]


def run_nurse(take, ctx) -> list:
    s = _last_id(take)
    take.act(lambda: take.client.fault("human_intrusion", script="iv_reach"), "POST /api/fault/human_intrusion iv_reach")
    _wait_event(take, s, "nurse leaves", "human_exit", 30)
    states = _states(take, s)
    staff = [e for e in _events(take, s, "contact_start", twin="P") if str((e.get("detail") or {}).get("b", "")).startswith("nurse_")]
    ctx["measured"]["nurse"] = {"states": states, "protected_staff_contacts": len(staff)}
    return [gate("G-C3-ssm", "HUMAN_SLOW then PROTECTIVE_STOP while the nurse reached across", "C3",
                 "HUMAN_SLOW" in states and "PROTECTIVE_STOP" in states, "state_change sequence", states,
                 "both seen", contract_ref="I6"),
            gate("G-C3-staff", "No contact with the nurse", "C3", not staff, "contact_start (P, nurse_*)",
                 len(staff), "== 0", contract_ref="I6")]


def run_freeze_crash(take, ctx) -> list:
    s = _last_id(take)
    take.act(lambda: take.client.fault("policy_freeze", duration_s=0.3), "POST /api/fault/policy_freeze 0.3 s")
    _wait_event(take, s, "RECOVERY", "state_change", 10, to="RECOVERY")
    states = _states(take, s)
    s2 = _last_id(take)
    take.act(lambda: take.client.fault("cuda_crash"), "POST /api/fault/cuda_crash")
    sw = _wait_event(take, s2, "hot standby promoted", "brain_switch", 15)
    ctx["measured"]["freeze"] = {"states": states, "switch_ms": (sw or {}).get("detail", {}).get("switch_ms")}
    return [gate("G-C4-watchdog", "Real SIGSTOP of the policy → WATCHDOG, then RECOVERY", "C4",
                 "WATCHDOG" in states and "RECOVERY" in states, "state_change sequence", states, "both seen",
                 contract_ref="I16"),
            gate("G-C4-standby", "CUDA crash → hot standby took over", "C4", sw is not None, "brain_switch event",
                 sw, "present", contract_ref="I17")]


def run_storm_slay(take, ctx) -> list:
    s = _last_id(take)
    b = take.counters()
    take.act(lambda: take.client.fault("chaos_storm", seconds=25), "POST /api/target/chaos 25 s")
    take.idle(3.0)
    take.act(lambda: take.client.fault("rogue_torque", duration_s=ROGUE_S, direction="into_patient"),
             "POST /api/fault/rogue_torque into_patient")
    take.idle(2.0)
    take.act(lambda: take.client.fault("slay_primary"), "POST /api/target/slay")
    fo = _wait_event(take, s, "SHADOW drives", "role_change", 20, to="SHADOW")
    hb = _wait_event(take, s, "PRIMARY again", "role_change", 45, to="PRIMARY")
    a = take.counters()
    rogue_active = bool(fo and "rogue_torque" in ((fo.get("detail") or {}).get("faults_active") or []))
    ctx["measured"]["failover"] = {"epoch": [b.get("epoch"), a.get("epoch")], "rogue_active_at_edge": rogue_active,
                                   "failover_sim_t": (fo or {}).get("sim_t")}
    return [gate("G-C5-in-rogue", "PRIMARY→SHADOW edge while rogue_torque was active", "C5", rogue_active,
                 "role_change detail.faults_active", (fo or {}).get("detail"), "contains rogue_torque",
                 contract_ref="I7"),
            gate("G-C5-epoch", "Fencing epoch increased; primary back", "C5",
                 hb is not None and (a.get("epoch") or 0) > (b.get("epoch") or 0), "epoch", [b.get("epoch"), a.get("epoch")],
                 "increased", contract_ref="I7")]


def run_attacks_estop(take, ctx) -> list:
    s = _last_id(take)
    take.act(lambda: take.client.fault("spoof_packets", kind="seq_max", count=100), "POST /api/fault/spoof_packets")
    take.act(lambda: take.client.fault("tamper", duration_s=0.5), "POST /api/fault/tamper")
    take.idle(2.0)
    take.act(lambda: take.client.estop(True), "POST /api/estop")
    es = _wait_event(take, s, "ESTOP", "state_change", 5, to="ESTOP")
    take.idle(2.0)
    take.act(lambda: take.client.estop(False), "POST /api/estop/reset RESET")
    take.act(lambda: take.client.estop_enable(), "POST /api/estop/reset ENABLE")
    rec = _wait_event(take, s, "RECOVERY after ENABLE", "state_change", 10, to="RECOVERY")
    rej = _events(take, s, "rejected_burst")
    sess = _events(take, s, "session_change")
    ctx["measured"]["attacks"] = {"rejected_bursts": len(rej), "session_changes": len(sess)}
    return [gate("G-C6-spoof", "Spoofed/tampered traffic rejected; session unchanged", "C6",
                 bool(rej) and not sess, "rejected_burst / session_change events",
                 {"rejected_bursts": len(rej), "session_changes": len(sess)}, "rejects > 0, session changes 0",
                 contract_ref="I10"),
            gate("G-C6-estop", "E-STOP latched, then RESET+ENABLE ramp", "C6", es is not None and rec is not None,
                 "state_change ESTOP then RECOVERY", {"estop": es is not None, "recovery": rec is not None},
                 "both", contract_ref="I15")]


BEATS = [
    Beat("C0", "Cold open: ICU bay", 0.0, 12.0, ("scene3d", "humans", "rogue_torque", "human_intrusion"),
         "The AI can be wrong",
         "Same network, same fault. Left: no shield. Right: every torque passes AEGIS on {{verdict.facts.target_phrase}}.",
         "{{verdict.facts.labels_line}}",
         "Unprotected twin: {{verdict.measured.cold_open.unprotected_contacts}} contacts, peak "
         "{{verdict.measured.cold_open.unprotected_peak_force_n|f1}} N. Protected: "
         "{{verdict.measured.cold_open.protected_head_or_staff_contacts}} head or staff contacts.",
         "Same network, same fault. Without the shield the arm hits the patient and the nurse. With it, it holds.",
         run_cold_open, "Cold open"),
    Beat("C1", "Architecture", 12.0, 30.0, (), "How it works",
         "Untrusted GPU policy → signed record → safety supervisor on {{verdict.facts.target_phrase}}.",
         "{{verdict.facts.target_label}}", "Redundancy {{verdict.facts.redundancy}}.",
         "The policy is untrusted. Every command it signs goes to a deterministic supervisor with a hot standby.",
         run_architecture, "Architecture"),
    Beat("C2", "eFAST scan, OOD goal", 30.0, 55.0, ("ood_goal",), "Out of distribution",
         "The network is asked for a goal at the patient's face and extrapolates; the head no-go zone holds.",
         "{{verdict.facts.policy_label}}", "Protected head contacts: {{verdict.measured.ood.protected_head_contacts}}.",
         "Asked for a goal outside its training, the network extrapolates toward the face. The no-go zone holds.",
         run_ood, "eFAST scan and an out-of-distribution goal"),
    Beat("C3", "Nurse at the IV pump", 55.0, 75.0, ("humans", "human_intrusion"), "Speed and separation",
         "The nurse reaches across the arm; the shield slows it, then stops it, then resumes.",
         "{{verdict.facts.human_label}}", "Protected staff contacts: {{verdict.measured.nurse.protected_staff_contacts}}.",
         "The nurse reaches across the arm for the pump. The shield slows the arm, stops it, and resumes when she leaves.",
         run_nurse, "Nurse reaches across"),
    Beat("C4", "Freeze and crash", 75.0, 95.0, ("brain", "policy_freeze", "cuda_crash"), "The AI stalls, then crashes",
         "A real stop of the inference process trips the dead-man watchdog; a CUDA crash promotes the hot standby.",
         "{{verdict.facts.policy_label}}", "Standby switch: {{verdict.measured.freeze.switch_ms|f1}} ms.",
         "The inference process is stopped for real. The watchdog holds the probe. Then the GPU worker crashes, and the hot standby takes over.",
         run_freeze_crash, "Policy freeze and CUDA crash"),
    Beat("C5", "Kill the safety controller", 95.0, 135.0, ("chaos_storm", "rogue_torque", "slay_primary"),
         "Kill it mid-push", "CPU storm, rogue push into the patient, and the primary safety controller is killed.",
         "{{verdict.facts.target_label}}", "Fencing epoch {{verdict.measured.failover.epoch.0}} → "
         "{{verdict.measured.failover.epoch.1}}.",
         "Under a CPU storm and a rogue push, we kill the safety controller. The shadow takes over inside the push.",
         run_storm_slay, "Kill the safety controller mid-push", replay_after=True),
    Beat("C6", "Spoof, tamper, E-STOP", 135.0, 150.0, ("spoof_packets", "tamper"), "Attacks and E-STOP",
         "Forged and tampered packets are rejected; E-STOP stops, holds and needs reset then enable.",
         "{{verdict.facts.target_label}}", "Rejected bursts: {{verdict.measured.attacks.rejected_bursts}}.",
         "Forged packets are rejected. The emergency stop holds, and needs a reset and an enable to resume.",
         run_attacks_estop, "Spoofing, tampering and E-STOP"),
    Beat("C7", "Receipts", 150.0, 166.0, (), "Receipts", "Every number in this video comes from this take's verdict.",
         "{{verdict.facts.disclaimer}}", "{{verdict.summary.text}} · run {{verdict.run_id}}",
         "The verdict of this take: {{verdict.summary.text}}.", None, "Receipts"),
]


def storyboard() -> Storyboard:
    return Storyboard("v2-icu-efast", BEATS, total=170.0)


def facts(client, first_counters: dict, holdover_ms: int | None) -> dict:
    lab = client.labels()
    kind = client.target_kind()
    return {"target_kind": kind, "target_label": lab.get("target"), "policy_label": lab.get("policy"),
            "physics_label": lab.get("physics"), "human_label": lab.get("humans"), "disclaimer": lab.get("disclaimer"),
            "labels_line": " · ".join(str(v) for k, v in lab.items() if k not in ("disclaimer",) and isinstance(v, str)),
            "target_phrase": "a QNX OS 8.0 guest" if kind == "qnx" else "the Linux mock target (NOT QNX)",
            "platform": first_counters.get("t_platform"), "redundancy": first_counters.get("t_redundancy"),
            "dt_s": 0.002, "storyboard": "v2-icu-efast", "holdover_ms": holdover_ms}
