"""Edit decision list: which parts of the raw take (and which replay) make the final cut.

The plan is derived from the verdict only: the prelude before the first beat is trimmed via
``video_offset_s`` (DEMO3-07), and a native replay is inserted after the beat flagged
``replay_after`` if a replay clip exists. Everything else is the raw take, in order.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Seg:
    kind: str           # "take" | "replay"
    t0: float           # take: raw-take clock (s, after the offset); replay: 0
    t1: float           # take: end; replay: clip duration
    out0: float = 0.0   # position in the final cut
    label: str = ""

    @property
    def dur(self) -> float:
        return self.t1 - self.t0


def plan(verdict: dict, replay_dur: float | None) -> list[Seg]:
    beats = [b for b in verdict["beats"] if b["status"] == "played"]
    end = verdict["take_end_s"]
    split = None
    if replay_dur:
        for b in beats:
            if b.get("replay_after"):
                split = b["t_end"]
    segs = []
    if split is None:
        segs.append(Seg("take", 0.0, end))
    else:
        segs += [Seg("take", 0.0, split), Seg("replay", 0.0, replay_dur, label="replay"), Seg("take", split, end)]
    pos = 0.0
    for s in segs:
        s.out0 = pos
        pos += s.dur
    return segs


def out_time(segs: list[Seg], t: float) -> float:
    """Map a raw-take time to the final cut (times inside the replay never come from the take)."""
    for s in segs:
        if s.kind == "take" and s.t0 <= t <= s.t1 + 1e-6:
            return s.out0 + (t - s.t0)
    last = [s for s in segs if s.kind == "take"][-1]
    return last.out0 + (min(t, last.t1) - last.t0)


def total(segs: list[Seg]) -> float:
    return sum(s.dur for s in segs)
