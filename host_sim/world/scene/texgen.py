"""Procedural, deterministic texture generator for the AEGIS ICU-bay scene.

Every texture in ``host_sim/world/scene/assets/textures/`` is produced by this file from a fixed seed. Nothing is
downloaded and nothing is copied from a third party: the images are project-authored (see ``NOTICE.md``) and can be
regenerated bit-for-bit with::

    cd host_sim && python -m world.scene.texgen            # (re)write all PNGs
    cd host_sim && python -m world.scene.texgen --check    # exit 1 if a committed PNG differs from a fresh render

The generators use spectral synthesis (filtered white noise via FFT), so every tiling texture is seamless by
construction. Pure numpy + Pillow (PNG writer only).
"""
from __future__ import annotations

import argparse
import hashlib
import io
import math
import sys
from pathlib import Path

import numpy as np

TEX_DIR = Path(__file__).resolve().parent / "assets" / "textures"
SEED = 31_12  # 03:12, the scenario clock


# --------------------------------------------------------------------------------------------------- noise helpers
def _rng(name: str) -> np.random.Generator:
    h = int.from_bytes(hashlib.sha256(f"{SEED}:{name}".encode()).digest()[:8], "little")
    return np.random.default_rng(h)


def spectral_noise(rng: np.random.Generator, h: int, w: int, beta: float = 2.0,
                   aniso: tuple[float, float] = (1.0, 1.0), lowcut: float = 1.0) -> np.ndarray:
    """Seamless 1/f^beta noise in [0,1]. ``aniso`` stretches frequencies (y, x) for brushed/grain looks."""
    white = rng.standard_normal((h, w))
    fy = np.fft.fftfreq(h)[:, None] * h * aniso[0]
    fx = np.fft.fftfreq(w)[None, :] * w * aniso[1]
    f = np.sqrt(fx * fx + fy * fy)
    f[0, 0] = 1.0
    amp = 1.0 / np.maximum(f, lowcut) ** (beta / 2.0)
    amp[0, 0] = 0.0
    n = np.real(np.fft.ifft2(np.fft.fft2(white) * amp))
    n -= n.min()
    n /= max(n.max(), 1e-12)
    return n


def _mix(c0, c1, t):
    c0 = np.asarray(c0, float)
    c1 = np.asarray(c1, float)
    return c0 + (c1 - c0) * t[..., None]


def _to_u8(img: np.ndarray) -> np.ndarray:
    return (np.clip(img, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)


# --------------------------------------------------------------------------------------------------- textures
def linoleum(n: int = 1024) -> np.ndarray:
    """Hospital sheet vinyl: warm grey-beige, soft mottling, multi-colour chips, a heat-welded seam at the edge.
    One tile = 2.0 m of floor (seams every 2 m, as with 2 m roll goods)."""
    r = _rng("linoleum")
    mott = spectral_noise(r, n, n, beta=2.6)
    fine = spectral_noise(r, n, n, beta=0.6)
    img = _mix((0.57, 0.555, 0.52), (0.68, 0.665, 0.625), mott)
    img *= (0.94 + 0.08 * fine)[..., None]
    # chips: small irregular flecks in three colours
    for col, count, rad in (((0.36, 0.35, 0.33), 5200, 1.6), ((0.82, 0.80, 0.75), 4200, 1.4),
                            ((0.47, 0.52, 0.55), 1800, 1.2)):
        ys = r.integers(0, n, count)
        xs = r.integers(0, n, count)
        rr = r.uniform(0.6, rad, count)
        for y, x, rad_i in zip(ys, xs, rr):
            k = int(math.ceil(rad_i))
            yy, xx = np.mgrid[-k:k + 1, -k:k + 1]
            m = (yy * yy + xx * xx) <= rad_i * rad_i
            img[(y + yy[m]) % n, (x + xx[m]) % n] = img[(y + yy[m]) % n, (x + xx[m]) % n] * 0.4 + np.array(col) * 0.6
    # weld seam along one edge (2 px, slightly darker with a colour-matched rod)
    img[:, :2] *= 0.80
    img[:2, :] *= 0.86
    return img


def wall_paint(n: int = 512) -> np.ndarray:
    """Eggshell latex, pale sage, with an orange-peel roller texture (very low amplitude)."""
    r = _rng("wall")
    peel = spectral_noise(r, n, n, beta=1.2)
    broad = spectral_noise(r, n, n, beta=3.0)
    img = _mix((0.770, 0.800, 0.760), (0.815, 0.840, 0.800), broad)
    img *= (0.975 + 0.05 * peel)[..., None]
    return img


def ceiling_tile(n: int = 1024) -> np.ndarray:
    """2 x 2 lay-in acoustic tiles (0.6 m) with fissures and a white T-bar grid. One texture tile = 1.2 m."""
    r = _rng("ceiling")
    base = spectral_noise(r, n, n, beta=1.0)
    img = _mix((0.86, 0.86, 0.84), (0.93, 0.93, 0.91), base)
    # fissures: short random worm strokes
    for _ in range(9000):
        y, x = r.integers(0, n, 2)
        ang = r.uniform(0, math.pi)
        ln = r.integers(2, 9)
        dark = r.uniform(0.55, 0.8)
        for s in range(ln):
            yy = int(y + s * math.sin(ang)) % n
            xx = int(x + s * math.cos(ang)) % n
            img[yy, xx] *= dark
            ang += r.normal(0, 0.35)
    # T-bar grid: tiles are n/2 px; grid line 10 px wide, slightly bright, with shadow on one side
    half = n // 2
    for p in (0, half):
        for k in range(-5, 6):
            img[(p + k) % n, :] = (0.965, 0.965, 0.955)
            img[:, (p + k) % n] = (0.965, 0.965, 0.955)
        img[(p + 6) % n, :] *= 0.80
        img[:, (p + 6) % n] *= 0.80
    return img


def wood(n: int = 512) -> np.ndarray:
    """Light maple laminate (headwall panel, cabinet fronts, footboard)."""
    r = _rng("wood")
    warp = spectral_noise(r, n, n, beta=3.2, aniso=(1.0, 0.35)) * 0.9
    fine = spectral_noise(r, n, n, beta=1.0, aniso=(0.12, 4.0))
    y = np.linspace(0, 1, n, endpoint=False)[:, None]
    rings = 0.5 + 0.5 * np.sin(2 * math.pi * (9 * y + warp))
    t = 0.45 * rings ** 3 + 0.55 * fine
    return _mix((0.62, 0.47, 0.32), (0.80, 0.66, 0.48), t)


def curtain(n: int = 512) -> np.ndarray:
    """Cubicle-curtain fabric: pale teal with a soft diamond print and a visible weave."""
    r = _rng("curtain")
    yy, xx = np.mgrid[0:n, 0:n] / n
    k = 8
    diamond = np.abs(((xx * k) % 1) - 0.5) + np.abs(((yy * k) % 1) - 0.5)
    print_ = np.clip((0.5 - diamond) * 6, 0, 1)
    weave = 0.5 + 0.25 * np.sin(2 * math.pi * xx * n / 3) + 0.25 * np.sin(2 * math.pi * yy * n / 3)
    noise = spectral_noise(r, n, n, beta=1.5)
    img = _mix((0.56, 0.74, 0.74), (0.43, 0.62, 0.66), print_)
    img *= (0.92 + 0.06 * weave + 0.04 * noise)[..., None]
    return img


def blanket(n: int = 512) -> np.ndarray:
    """Cotton thermal (waffle) blanket, off-white with a faint blue stripe pair."""
    r = _rng("blanket")
    yy, xx = np.mgrid[0:n, 0:n]
    cell = 16
    wx = np.abs(((xx % cell) / cell) - 0.5)
    wy = np.abs(((yy % cell) / cell) - 0.5)
    waffle = np.clip(1.0 - 3.0 * np.minimum(wx, wy), 0, 1)
    noise = spectral_noise(r, n, n, beta=1.2)
    img = _mix((0.90, 0.91, 0.90), (0.78, 0.80, 0.80), waffle * 0.7 + 0.3 * noise)
    stripe = ((yy > n * 0.18) & (yy < n * 0.21)) | ((yy > n * 0.24) & (yy < n * 0.26))
    img[stripe] = img[stripe] * 0.55 + np.array((0.45, 0.58, 0.78)) * 0.45
    return img


def vinyl(n: int = 256) -> np.ndarray:
    """Mattress cover: navy wipe-clean vinyl with a slight pebble grain."""
    r = _rng("vinyl")
    g = spectral_noise(r, n, n, beta=0.8)
    return _mix((0.11, 0.20, 0.35), (0.15, 0.26, 0.43), g)


def steel(n: int = 512) -> np.ndarray:
    """Brushed stainless: anisotropic streaks."""
    r = _rng("steel")
    s = spectral_noise(r, n, n, beta=1.6, aniso=(6.0, 0.08))
    return _mix((0.62, 0.64, 0.66), (0.80, 0.81, 0.83), s)


def night_city(w: int = 1024, h: int = 512) -> np.ndarray:
    """View through the window at 03:12: deep blue sky, distant hospital wings and city blocks with lit windows.
    Purely illustrative backdrop (emissive), project-authored."""
    r = _rng("city")
    y = np.linspace(0, 1, h)[:, None]
    sky = _mix((0.10, 0.13, 0.24), (0.015, 0.02, 0.05), np.broadcast_to(1 - y, (h, w)).copy())
    # light-pollution glow near horizon
    glow = np.exp(-((y - 0.72) ** 2) / 0.01)
    sky += (glow * 0.12)[..., None] * np.array((1.0, 0.6, 0.35))
    img = sky.copy()
    x = 0
    while x < w:
        bw = int(r.integers(30, 120))
        top = int(h * r.uniform(0.38, 0.72))
        shade = r.uniform(0.02, 0.06)
        img[top:, x:x + bw] = (shade, shade * 1.05, shade * 1.25)
        # windows
        for wy in range(top + 6, h - 4, 10):
            for wx in range(x + 4, min(x + bw - 4, w - 3), 8):
                if r.random() < 0.18:
                    warm = r.random() < 0.7
                    col = (1.0, 0.82, 0.52) if warm else (0.70, 0.85, 1.0)
                    img[wy:wy + 4, wx:wx + 3] = np.array(col) * r.uniform(0.45, 0.95)
        x += bw + int(r.integers(0, 12))
    # stars
    for _ in range(140):
        sy, sx = int(r.integers(0, int(h * 0.35))), int(r.integers(0, w))
        img[sy, sx] = r.uniform(0.4, 0.9)
    return img


def monitor_screen(w: int = 512, h: int = 320) -> np.ndarray:
    """Patient-monitor glass when no renderer overlay is drawn: near-black with a faint grid and a dim bezel glow.
    It carries NO waveform and NO numbers on purpose (vitals are drawn by renderers only, contract §1.2)."""
    img = np.full((h, w, 3), (0.010, 0.018, 0.026))
    img[::32, :] += 0.035
    img[:, ::32] += 0.035
    img[:6, :] += 0.05
    img[-6:, :] += 0.05
    return img


def us_screen(w: int = 512, h: int = 384) -> np.ndarray:
    """DECORATIVE ultrasound-console screen: a speckle sector shape only. Not an image of anatomy, not data."""
    r = _rng("us")
    img = np.full((h, w, 3), 0.02)
    yy, xx = np.mgrid[0:h, 0:w].astype(float)
    cx, cy = w / 2, 22.0
    rad = np.hypot(xx - cx, yy - cy)
    ang = np.arctan2(xx - cx, yy - cy)
    sector = (rad > 30) & (rad < h * 0.9) & (np.abs(ang) < 0.62)
    speck = spectral_noise(r, h, w, beta=0.3) ** 2.2
    band = 0.35 + 0.65 * spectral_noise(r, h, w, beta=3.0)
    val = speck * band * np.clip(1.1 - rad / (h * 0.9), 0.15, 1)
    img[sector] = (val[sector] * 0.95)[:, None] * np.array((1.0, 1.0, 1.0))
    img[:, :, 2] += 0.01
    return img


def clock_face(n: int = 512) -> np.ndarray:
    """Analogue wall clock at 03:12 (the scenario time)."""
    img = np.ones((n, n, 3)) * 0.12
    yy, xx = np.mgrid[0:n, 0:n].astype(float)
    c = (n - 1) / 2
    rr = np.hypot(xx - c, yy - c)
    face = rr < n * 0.46
    img[face] = (0.96, 0.96, 0.94)
    rim = (rr >= n * 0.46) & (rr < n * 0.5)
    img[rim] = (0.18, 0.19, 0.21)

    def stroke(angle, r0, r1, half_w, col):
        d_along = (xx - c) * math.sin(angle) - (yy - c) * math.cos(angle)
        d_perp = (xx - c) * math.cos(angle) + (yy - c) * math.sin(angle)
        m = (d_along > r0) & (d_along < r1) & (np.abs(d_perp) < half_w)
        img[m] = col

    for i in range(60):
        a = 2 * math.pi * i / 60
        if i % 5 == 0:
            stroke(a, n * 0.36, n * 0.44, n * 0.012, (0.08, 0.08, 0.09))
        else:
            stroke(a, n * 0.41, n * 0.44, n * 0.004, (0.25, 0.25, 0.27))
    hh, mm = 3, 12
    stroke(2 * math.pi * ((hh % 12) + mm / 60) / 12, -n * 0.04, n * 0.25, n * 0.016, (0.08, 0.08, 0.09))
    stroke(2 * math.pi * mm / 60, -n * 0.05, n * 0.38, n * 0.011, (0.08, 0.08, 0.09))
    stroke(2 * math.pi * 31 / 60, -n * 0.07, n * 0.40, n * 0.004, (0.80, 0.12, 0.10))
    img[rr < n * 0.02] = (0.08, 0.08, 0.09)
    return img


def wall_guard(n: int = 256) -> np.ndarray:
    """Vinyl bumper/crash rail: medium grey-taupe with a fine linen emboss."""
    r = _rng("guard")
    e = spectral_noise(r, n, n, beta=0.9, aniso=(0.3, 3.0))
    return _mix((0.44, 0.43, 0.41), (0.52, 0.51, 0.49), e)


def rubber(n: int = 256) -> np.ndarray:
    """Black rubber/ABS with a fine texture (casters, bumpers, keyboard)."""
    r = _rng("rubber")
    e = spectral_noise(r, n, n, beta=0.7)
    return _mix((0.05, 0.05, 0.055), (0.11, 0.11, 0.12), e)


def plastic(n: int = 256) -> np.ndarray:
    """Medical-equipment housing: warm white ABS with a subtle molded matte grain."""
    r = _rng("plastic")
    e = spectral_noise(r, n, n, beta=0.9)
    return _mix((0.84, 0.85, 0.84), (0.90, 0.91, 0.90), e)


TEXTURES = {
    "linoleum": linoleum,
    "wall_paint": wall_paint,
    "ceiling_tile": ceiling_tile,
    "wood": wood,
    "curtain": curtain,
    "blanket": blanket,
    "vinyl": vinyl,
    "steel": steel,
    "night_city": night_city,
    "monitor_screen": monitor_screen,
    "us_screen": us_screen,
    "clock_face": clock_face,
    "wall_guard": wall_guard,
    "rubber": rubber,
    "plastic": plastic,
}


def _png_bytes(img: np.ndarray) -> bytes:
    from PIL import Image  # Pillow, HPND licence, already in the venv

    buf = io.BytesIO()
    Image.fromarray(_to_u8(img), "RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def tex_path(name: str) -> Path:
    return TEX_DIR / f"{name}.png"


def generate(names=None) -> dict[str, bytes]:
    return {k: _png_bytes(TEXTURES[k]()) for k in (names or TEXTURES)}


def check() -> list[str]:
    """Names of committed textures that differ from a fresh deterministic regeneration (empty list = all match)."""
    return [n for n, data in generate().items()
            if not tex_path(n).exists() or tex_path(n).read_bytes() != data]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true", help="compare against committed PNGs, write nothing")
    args = ap.parse_args(argv)
    TEX_DIR.mkdir(parents=True, exist_ok=True)
    bad = 0
    for name, data in generate().items():
        p = tex_path(name)
        if args.check:
            ok = p.exists() and hashlib.sha256(p.read_bytes()).digest() == hashlib.sha256(data).digest()
            print(f"{'ok  ' if ok else 'DIFF'} {p.name}")
            bad += not ok
        else:
            p.write_bytes(data)
            print(f"wrote {p.name} {len(data)} B sha256:{hashlib.sha256(data).hexdigest()[:12]}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
