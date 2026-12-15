"""Captions (WebVTT + SRT) generated from the verdict's beat times and measured values.

Cue times come from the take (each beat's observed start/end on the take clock, mapped through the
cut plan). Cue text comes from each beat's ``subtitle`` template rendered against the verdict. A beat
whose template cannot be rendered (the value was not measured) gets no numeric cue — never a guess.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import cutplan
from .storyboard import Storyboard
from .templating import TemplateError, render


@dataclass
class Cue:
    start: float
    end: float
    text: str


def _ts(t: float, sep: str) -> str:
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h):02d}:{int(m):02d}:{s:06.3f}".replace(".", sep)


def cues(verdict: dict, sb: Storyboard, segs: list[cutplan.Seg]) -> tuple[list[Cue], list[dict]]:
    by_id = {b.id: b for b in sb.beats}
    out, skipped = [], []
    for vb in verdict["beats"]:
        if vb["status"] != "played":
            continue
        b = by_id[vb["id"]]
        try:
            text = render(b.subtitle, {"verdict": verdict})
        except TemplateError as exc:
            skipped.append({"beat": b.id, "missing": str(exc)})
            continue
        # numeric cue appears once the beat's measurement exists: second half of the beat
        s, e = cutplan.out_time(segs, vb["t_start"]), cutplan.out_time(segs, vb["t_end"])
        out.append(Cue(s + 0.5 * (e - s) if e - s > 6 else s, e, text))
    for sg in segs:
        if sg.kind == "replay":
            out.append(Cue(sg.out0, sg.out0 + sg.dur, sg.label))
    out.sort(key=lambda c: c.start)
    return out, skipped


def vtt(cs: list[Cue]) -> str:
    lines = ["WEBVTT", ""]
    for c in cs:
        lines += [f"{_ts(c.start, '.')} --> {_ts(c.end, '.')}", c.text, ""]
    return "\n".join(lines)


def srt(cs: list[Cue]) -> str:
    lines = []
    for i, c in enumerate(cs, 1):
        lines += [str(i), f"{_ts(c.start, ',')} --> {_ts(c.end, ',')}", c.text, ""]
    return "\n".join(lines)
