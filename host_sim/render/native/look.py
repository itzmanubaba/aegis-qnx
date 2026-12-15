"""Quality tiers: offscreen size, MSAA, shadow-map size, reflections, skybox, haze.

All of this is set on the *loaded* model at run time (``m.vis.*``) and on the renderer's ``mjvScene.flags``; we
never edit vendored scene/robot files (3D2-04: stock Menagerie scenes lack offwidth/offheight).
"""
from __future__ import annotations

import mujoco

TIERS = {
    #          MSAA  shadow map  haze
    "high":   (8,    8192,       0.15),
    "medium": (4,    4096,       0.10),
    "low":    (0,    2048,       0.0),
}


def apply(model: mujoco.MjModel, width: int, height: int, tier: str = "high") -> dict:
    if tier not in TIERS:
        raise ValueError(f"quality tier must be one of {sorted(TIERS)}")
    samples, shadow, haze = TIERS[tier]
    g = model.vis.global_
    g.offwidth = max(int(g.offwidth), int(width))
    g.offheight = max(int(g.offheight), int(height))
    model.vis.quality.offsamples = samples
    model.vis.quality.shadowsize = shadow
    model.vis.map.haze = haze
    return {"tier": tier, "msaa_samples": samples, "shadowsize": shadow, "haze": haze,
            "offwidth": int(g.offwidth), "offheight": int(g.offheight)}


def scene_flags(scene: mujoco.MjvScene) -> dict:
    F = mujoco.mjtRndFlag
    want = {"shadow": F.mjRND_SHADOW, "reflection": F.mjRND_REFLECTION, "skybox": F.mjRND_SKYBOX,
            "haze": F.mjRND_HAZE}
    for f in want.values():
        scene.flags[f] = 1
    return {k: bool(scene.flags[f]) for k, f in want.items()}
