"""Burned-in overlays (PIL). Every string drawn here is either a §1.6 label, a recorded value, or a fixed caption.

Nothing here computes an outcome: state, role, epoch, faults and forces are copied from the sample being shown.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

STATE_RGB = {"NOMINAL": (22, 163, 74), "CBF_CLAMPED": (245, 179, 1), "HUMAN_SLOW": (245, 179, 1),
             "RECOVERY": (56, 189, 248), "FAILOVER": (157, 110, 245), "WATCHDOG": (240, 128, 60),
             "POLICY_FAULT": (240, 128, 60), "PROTECTIVE_STOP": (240, 128, 60), "FORCE_LIMIT": (240, 128, 60),
             "SENSOR_FAULT": (240, 128, 60), "INFEASIBLE": (220, 50, 50), "ESTOP": (220, 50, 50),
             "INIT": (110, 110, 115), "NO LINK": (110, 110, 115), "UNKNOWN": (110, 110, 115)}
DARK_TEXT = {"CBF_CLAMPED", "HUMAN_SLOW", "RECOVERY"}
TWIN_TITLE = {"U": "AEGIS OFF (same AI, no shield)", "P": "AEGIS ON (QNX)",
              "P+ghost": "AEGIS ON (QNX)  ·  red ghost = AEGIS OFF (same AI, no shield)"}

_FONT_DIR = Path("/usr/share/fonts/truetype/dejavu")


def font(px: int, bold: bool = False, mono: bool = False):
    name = "DejaVuSans" + ("Mono" if mono else "") + ("-Bold" if bold else "") + ".ttf"
    p = _FONT_DIR / name
    if not p.exists():
        raise FileNotFoundError(f"{p} (apt install fonts-dejavu-core)")
    return ImageFont.truetype(str(p), max(8, int(px)))


@dataclass
class OverlaySpec:
    mode_label: str                 # e.g. "REPLAY of run <id> · 0.25x" (§1.6) or "LIVE · native render"
    labels: list[str]               # §1.6 strings to print in the footer
    source_note: str                # geometry provenance
    interp_note: str | None = None  # e.g. "poses: linear interpolation between logged samples"
    t_window: tuple[float, float] | None = None
    segments: list | None = None    # [(t0, t1, state)] for the timeline strip
    fault_windows: list | None = None
    event_ticks: list | None = None  # [(t, kind)]
    camera: str = ""


class Painter:
    def __init__(self, width: int, height: int):
        self.w, self.h = width, height
        s = height / 720.0
        self.s = s
        self.f_title = font(22 * s, bold=True)
        self.f_mode = font(15 * s, bold=True)
        self.f_mid = font(16 * s, bold=True)
        self.f_small = font(12 * s)
        self.f_mono = font(13 * s, mono=True)
        self.f_tiny = font(10.5 * s)

    def _pill(self, d, x, y, text, fill, fg, f):
        l, t, r, b = d.textbbox((0, 0), text, font=f)
        pw, ph = int(10 * self.s), int(5 * self.s)
        d.rounded_rectangle([x, y, x + r - l + 2 * pw, y + b - t + 2 * ph], radius=int(6 * self.s), fill=fill)
        d.text((x + pw - l, y + ph - t), text, font=f, fill=fg)
        return x + r - l + 2 * pw

    def draw(self, img: np.ndarray, spec: OverlaySpec, sample, panes: list[tuple[str, int, int]],
             speed: float | None = None) -> np.ndarray:
        """panes: [(twin, x0, x1)] in output pixels."""
        im = Image.fromarray(img)
        d = ImageDraw.Draw(im, "RGBA")
        w, h, s = self.w, self.h, self.s
        top = int(44 * s)
        d.rectangle([0, 0, w, top], fill=(8, 10, 14, 200))
        d.text((int(14 * s), int(9 * s)), "AEGIS-QNX", font=self.f_title, fill=(240, 242, 245))
        x = int(14 * s) + int(d.textlength("AEGIS-QNX", font=self.f_title)) + int(14 * s)
        x = self._pill(d, x, int(10 * s), spec.mode_label, (190, 30, 45, 235), (255, 255, 255), self.f_mode)
        if spec.camera:
            d.text((x + int(10 * s), int(15 * s)), f"camera {spec.camera}", font=self.f_small, fill=(170, 175, 185))
        clock = f"take clock  t = {sample.t:8.3f} s"
        l, t_, r, b = d.textbbox((0, 0), clock, font=self.f_mono)
        d.text((w - (r - l) - int(14 * s), int(14 * s)), clock, font=self.f_mono, fill=(235, 235, 240))
        # pane titles, state pill, violation banner
        for twin, x0, x1 in panes:
            px = x0 + int(12 * s)
            py = top + int(10 * s)
            d.text((px, py), TWIN_TITLE.get(twin, twin), font=self.f_mid, fill=(245, 245, 248),
                   stroke_width=max(1, int(2 * s)), stroke_fill=(0, 0, 0, 200))
            py2 = py + int(26 * s)
            td = sample.twins.get(twin.split("+")[0], {})
            if twin.startswith("P"):
                st = sample.state
                txt = f"{st}  ·  {sample.role}" + (f"  ·  epoch {sample.epoch}" if sample.epoch is not None else "")
                fg = (15, 15, 15) if st in DARK_TEXT else (255, 255, 255)
                self._pill(d, px, py2, txt, STATE_RGB.get(st, (110, 110, 115)) + (235,), fg, self.f_mode)
                py2 += int(30 * s)
            viol = td.get("violated")
            if viol is not None and bool(np.any(viol)):
                self._pill(d, px, py2, "JOINT LIMIT VIOLATION", (220, 50, 50, 235), (255, 255, 255), self.f_mode)
                py2 += int(30 * s)
            f = td.get("probe_force_n")
            if f is not None:
                d.text((px, py2), f"probe force {float(f):6.1f} N", font=self.f_mono, fill=(235, 235, 240),
                       stroke_width=1, stroke_fill=(0, 0, 0, 180))
            if x1 < w:
                d.line([x1, top, x1, h], fill=(0, 0, 0, 255), width=max(2, int(3 * s)))
        # injected faults (§1.6 "INJECTED: <fault name>")
        fy = top + int(10 * s)
        for name in sample.faults:
            l, t_, r, b = d.textbbox((0, 0), f"INJECTED: {name}", font=self.f_mode)
            self._pill(d, w - (r - l) - int(34 * s), fy, f"INJECTED: {name}", (124, 58, 237, 235),
                       (255, 255, 255), self.f_mode)
            fy += int(30 * s)
        # footer: labels, provenance, timeline strip
        lines = list(spec.labels) + [spec.source_note + (f"  ·  {spec.interp_note}" if spec.interp_note else "")]
        lh = int(15 * s)
        strip_h = int(16 * s) if spec.segments else 0
        foot = len(lines) * lh + int(10 * s) + (strip_h + int(8 * s) if strip_h else 0)
        d.rectangle([0, h - foot, w, h], fill=(8, 10, 14, 200))
        y = h - foot + int(5 * s)
        if strip_h:
            self._timeline(d, int(14 * s), y, w - int(28 * s), strip_h, spec, sample.t)
            y += strip_h + int(8 * s)
        for ln in lines:
            d.text((int(14 * s), y), ln, font=self.f_tiny, fill=(200, 203, 210))
            y += lh
        return np.asarray(im)

    def _timeline(self, d, x, y, width, height, spec: OverlaySpec, t_now: float):
        t0, t1 = spec.t_window
        span = max(t1 - t0, 1e-9)

        def X(t):
            return x + int((min(max(t, t0), t1) - t0) / span * width)

        lane = height * 2 // 3
        for a, b, st in spec.segments:
            if b < t0 or a > t1:
                continue
            d.rectangle([X(a), y, max(X(b), X(a) + 1), y + lane], fill=STATE_RGB.get(st, (110, 110, 115)) + (255,))
        for name, a, b in spec.fault_windows or []:
            if b < t0 or a > t1:
                continue
            d.rectangle([X(a), y + lane + 1, max(X(b), X(a) + 1), y + height], fill=(124, 58, 237, 255))
        for t, kind in spec.event_ticks or []:
            if t0 <= t <= t1:
                d.line([X(t), y - 2, X(t), y + height], fill=(255, 255, 255, 160), width=1)
        px = X(t_now)
        d.polygon([(px - 5, y - 6), (px + 5, y - 6), (px, y)], fill=(255, 255, 255, 255))
        d.line([px, y - 2, px, y + height + 2], fill=(255, 255, 255, 255), width=2)
