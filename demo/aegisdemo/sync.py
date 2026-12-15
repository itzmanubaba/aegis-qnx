"""Measure where the take clock sits in the raw video (DEMO3-07).

Playwright starts the video when the page is created and stops it when the context closes, so
neither "page open" nor "video end" gives the offset exactly (measured on take
20261215T125424Z_9a4dda6-dirty_7309: the two estimates were 0.69 s and 1.54 s apart). The director's
segment label (top-left, "n / N · title") changes only when a beat starts. So for each played beat
this finds the first video frame after take_t where that region changes, and uses the median
(video_t - take_t) as the offset. Each measurement is stored with the verdict.
"""
from __future__ import annotations

import statistics
import subprocess
from pathlib import Path

import numpy as np

CROP = (520, 58, 0, 0)        # w, h, x, y of the segment label in director.html at 1920x1080
FPS = 50
THRESH = 3.0                  # mean abs grey-level difference that counts as a change (VP8 noise is < 1)


def _frames(video: Path, t0: float, dur: float) -> np.ndarray:
    w, h, x, y = CROP
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-ss", f"{t0:.3f}", "-t", f"{dur:.3f}",
                          "-vf", f"crop={w}:{h}:{x}:{y}", "-r", str(FPS), "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                         capture_output=True, check=True).stdout
    n = len(raw) // (w * h)
    return np.frombuffer(raw, np.uint8)[: n * w * h].reshape(n, h, w).astype(np.int16)


def first_change(video: Path, t0: float, dur: float) -> float | None:
    a = _frames(video, t0, dur)
    for i in range(1, len(a)):
        if float(np.abs(a[i] - a[i - 1]).mean()) > THRESH:
            return t0 + i / FPS
    return None


def measure(video: Path, beat_starts: list[tuple[str, float]], max_offset: float = 4.0) -> dict:
    marks = []
    for bid, t in beat_starts:
        v = first_change(video, t, max_offset)
        marks.append({"beat": bid, "take_t": round(t, 3), "video_t": None if v is None else round(v, 3),
                      "offset_s": None if v is None else round(v - t, 3)})
    offs = [m["offset_s"] for m in marks if m["offset_s"] is not None]
    return {"method": "segment-label change per beat start (median)", "marks": marks,
            "offset_s": round(statistics.median(offs), 3) if offs else None,
            "spread_s": round(max(offs) - min(offs), 3) if len(offs) > 1 else None}
