"""YouTube title/description/chapters and Devpost text for the human (agents never upload).

Generated from the verdict, the cut plan and the edit's own facts (master sha256, duration).
Chapters use the real position of each played beat in the final cut.
"""
from __future__ import annotations

from . import cutplan
from .storyboard import Storyboard
from .templating import render


def _mmss(t: float) -> str:
    t = int(round(t))
    return f"{t // 60}:{t % 60:02d}"


def chapters(verdict: dict, sb: Storyboard, segs: list[cutplan.Seg]) -> list[tuple[str, str]]:
    by_id = {b.id: b for b in sb.beats}
    out = []
    for vb in verdict["beats"]:
        if vb["status"] == "played":
            t = 0.0 if not out else cutplan.out_time(segs, vb["t_start"])
            out.append((_mmss(t), by_id[vb["id"]].chapter or by_id[vb["id"]].title))
            for s in segs:
                if s.kind == "replay" and vb.get("replay_after"):
                    out.append((_mmss(s.out0), "Replay of the failover (same take, slowed down)"))
    return out


def youtube(verdict: dict, sb: Storyboard, segs: list[cutplan.Seg], edit: dict) -> str:
    f = verdict["facts"]
    v = {"verdict": verdict}
    is_qnx = f.get("target_kind") == "qnx"
    title = ("AEGIS-QNX: a deterministic safety shield for untrusted robot AI on QNX OS 8.0" if is_qnx else
             "AEGIS-QNX (LINUX MOCK REHEARSAL, not QNX): safety shield for untrusted robot AI")
    ch = "\n".join(f"{t} {name}" for t, name in chapters(verdict, sb, segs))
    lines = [
        f"TITLE: {title}", "",
        "DESCRIPTION:",
        "An untrusted controller drives a simulated robot arm. Every torque it asks for passes through AEGIS, "
        "a deterministic shield (control barrier function, dead-man watchdog, hot-standby shadow controller). "
        "On the left the same controller drives an unprotected twin.", "",
        "What is real and what is simulated:",
        f"- {f.get('target_label')}",
        f"- {f.get('physics_label')}",
        f"- {f.get('policy_label')}",
        "- SYNTHETIC VOICE (offline text-to-speech)",
        "- Recorded live · edited for length (prelude trimmed, one slowed-down replay of the same take, labelled)",
        "", render("Result of this take: {{verdict.summary.text}} ({{verdict.result}}).", v),
        render("Run id: {{verdict.run_id}}", v),
        f"Master take sha256: {edit.get('master_sha256')}",
        f"Final cut sha256: {edit.get('final_sha256')}", "",
        "Chapters:", ch, "",
        f"{f.get('disclaimer')}", "",
        "Code and codelab: <repository URL — the human confirms the public URL before upload (L-34)>",
    ]
    return "\n".join(lines) + "\n"


def devpost(verdict: dict, edit: dict) -> str:
    f = verdict["facts"]
    v = {"verdict": verdict}
    return "\n".join([
        "## AEGIS-QNX — Robotics & Medical",
        "",
        "**What it does.** A small deterministic safety layer sits between an untrusted robot controller (an AI "
        "policy in the full design) and the motors. It filters every torque command with a latency-aware control "
        "barrier function, holds a dead-man watchdog, and keeps a hot-standby shadow controller that takes over "
        "if the primary is killed.",
        "",
        "**What the video shows (one recorded take, edited for length).**",
        f"- Target: {f.get('target_label')} ({f.get('platform')})",
        f"- {f.get('physics_label')}; {f.get('policy_label')}",
        render("- Verdict of the take: {{verdict.summary.text}} → {{verdict.result}}", v),
        render("- Run {{verdict.run_id}}", v),
        "",
        "**How we kept it honest.** Every number in the captions, the voice-over and the receipts card is filled "
        "in from the take's verdict file; nothing is typed by hand (the dashboard itself shows live telemetry). "
        "A take is only used if every exercised gate held and every negative control showed its hazard. "
        "Rejected takes are kept.",
        "",
        f"_{f.get('disclaimer')}_",
    ]) + "\n"
