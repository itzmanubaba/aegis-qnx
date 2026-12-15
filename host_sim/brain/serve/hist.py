"""Latency telemetry: a fixed log-spaced histogram plus an exact rolling window for percentiles.

Percentiles (p50/p99) come from the exact rolling window of the last `window` samples (nearest-rank method on the
sorted samples), never from bin interpolation; `max_us` is the true maximum since the last reset.  The histogram
(edges in microseconds) is cumulative since reset and is what dashboards draw.
"""
from __future__ import annotations

import bisect
import math
from collections import deque

# 10 us .. 1 s, 8 bins per decade (41 edges -> 40 bins) plus an overflow bin.
EDGES_US = [round(10 * 10 ** (i / 8), 3) for i in range(41)]


def percentile(sorted_vals, p: float):
    """Nearest-rank percentile of an already-sorted sequence (p in 0..100).  None if empty."""
    if not sorted_vals:
        return None
    k = max(0, min(len(sorted_vals) - 1, math.ceil(p / 100.0 * len(sorted_vals)) - 1))
    return sorted_vals[k]


class LatencyHist:
    def __init__(self, window: int = 20000):
        self.window = window
        self.reset()

    def reset(self) -> None:
        self.counts = [0] * (len(EDGES_US) + 1)   # last bin = >= EDGES_US[-1]; first = < EDGES_US[0]
        self.recent: deque = deque(maxlen=self.window)
        self.n = 0
        self.max_us = None
        self.sum_us = 0.0
        self.over_25ms = 0
        self.over_2ms = 0

    def add(self, us: float) -> None:
        us = float(us)
        self.counts[bisect.bisect_right(EDGES_US, us)] += 1
        self.recent.append(us)
        self.n += 1
        self.sum_us += us
        if self.max_us is None or us > self.max_us:
            self.max_us = us
        if us > 25000:
            self.over_25ms += 1
        if us > 2000:
            self.over_2ms += 1

    def extend(self, vals) -> None:
        for v in vals:
            self.add(v)

    def summary(self) -> dict:
        s = sorted(self.recent)
        return {
            "n": self.n,
            "p50_us": percentile(s, 50),
            "p99_us": percentile(s, 99),
            "max_us": self.max_us,
            "mean_us": (self.sum_us / self.n) if self.n else None,
            "over_2ms": self.over_2ms,
            "over_25ms": self.over_25ms,
            "window": len(s),
            "hist": {"edges_us": list(EDGES_US), "counts": list(self.counts),
                     "note": "counts[0] < edges_us[0]; counts[i] in [edges_us[i-1], edges_us[i]); last >= edges_us[-1]"},
        }
