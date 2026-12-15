"""Voice-over: per-beat lines rendered from the verdict, spoken by an offline synthetic voice.

TTS engine: CMU Flite (``flite``, voice ``slt``; BSD-style licence), installed with apt. The audio is
labelled SYNTHETIC VOICE on screen by the edit. If flite is missing the edit fails loudly (no silent
fallback). Each line must fit its beat in the final cut; if it does not, it is sped up at most
``MAX_TEMPO`` and the stretch is recorded; beyond that the line is reported as too long and dropped
(never cut mid-word).
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from . import cutplan
from .storyboard import Storyboard
from .templating import TemplateError, render

VOICE = "slt"
MAX_TEMPO = 1.25
LEAD_S = 0.4


def lines(verdict: dict, sb: Storyboard) -> list[dict]:
    by_id = {b.id: b for b in sb.beats}
    out = []
    for vb in verdict["beats"]:
        if vb["status"] != "played":
            continue
        try:
            text = render(by_id[vb["id"]].narration, {"verdict": verdict})
        except TemplateError as exc:
            out.append({"beat": vb["id"], "text": None, "missing": str(exc)})
            continue
        out.append({"beat": vb["id"], "text": text})
    return out


def probe_duration(path: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                       capture_output=True, text=True, check=True)
    return float(json.loads(r.stdout)["format"]["duration"])


def synthesize(verdict: dict, sb: Storyboard, segs: list[cutplan.Seg], work: Path) -> list[dict]:
    if not shutil.which("flite"):
        raise RuntimeError("flite not installed (sudo apt-get install flite): no voice-over without it")
    work.mkdir(parents=True, exist_ok=True)
    vbeats = {b["id"]: b for b in verdict["beats"]}
    plan = []
    for ln in lines(verdict, sb):
        if not ln["text"]:
            plan.append({**ln, "status": "skipped"})
            continue
        vb = vbeats[ln["beat"]]
        start = cutplan.out_time(segs, vb["t_start"]) + LEAD_S
        room = cutplan.out_time(segs, vb["t_end"]) - start - 0.3
        txt, wav = work / f"vo_{ln['beat']}.txt", work / f"vo_{ln['beat']}.wav"
        txt.write_text(ln["text"] + "\n")
        subprocess.run(["flite", "-voice", VOICE, "-f", str(txt), "-o", str(wav)], check=True)
        dur = probe_duration(wav)
        tempo = 1.0
        if dur > room:
            tempo = dur / room
            if tempo > MAX_TEMPO:
                plan.append({**ln, "status": "too_long", "dur_s": round(dur, 2), "room_s": round(room, 2)})
                continue
        plan.append({**ln, "status": "ok", "wav": str(wav), "start_s": round(start, 3), "dur_s": round(dur, 3),
                     "tempo": round(tempo, 3), "room_s": round(room, 2)})
    return plan


def mix(plan: list[dict], total_s: float, out_wav: Path) -> Path | None:
    ok = [p for p in plan if p.get("status") == "ok"]
    if not ok:
        return None
    cmd = ["ffmpeg", "-y", "-v", "error"]
    for p in ok:
        cmd += ["-i", p["wav"]]
    parts = []
    for i, p in enumerate(ok):
        ms = int(p["start_s"] * 1000)
        tempo = f",atempo={p['tempo']:.4f}" if p["tempo"] != 1.0 else ""
        parts.append(f"[{i}:a]aresample=48000,aformat=channel_layouts=mono{tempo},adelay={ms}|{ms}[a{i}]")
    mixin = "".join(f"[a{i}]" for i in range(len(ok)))
    fc = ";".join(parts) + f";{mixin}amix=inputs={len(ok)}:normalize=0,apad,atrim=0:{total_s:.3f}[out]"
    cmd += ["-filter_complex", fc, "-map", "[out]", "-ac", "2", "-ar", "48000", str(out_wav)]
    subprocess.run(cmd, check=True)
    return out_wav
