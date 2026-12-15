"""``world.scene`` — the simulated ICU bay (contract §1.2, §5.2). SIMULATED ENVIRONMENT.

    from world.scene import build_scene, SCENE_SITES, SCENE_CAMERAS, SCENE_VARIANTS
    spec = mujoco.MjSpec()
    build_scene(spec, "icu_bay")        # or "empty"
    spec.attach(robot_spec, site="robot_mount", prefix="r_")   # done by world.robot.RobotSpec.attach

The builder only adds static bodies (no joints, no mocap), so it never changes nq/nv/nmocap of the composed model.
"""
from __future__ import annotations

import mujoco

from . import layout as _L
from .build import CAMERA_POSES as _CAMERA_POSES
from .build import EMPTY_CAMERAS as _EMPTY_CAMERAS
from .build import build_empty as _build_empty
from .build import build_icu_bay as _build_icu_bay

SCENE_VARIANTS = ("icu_bay", "empty")

#: site name -> (pos[3], quat[4] wxyz) in the world frame, for the ``icu_bay`` variant (``empty`` has robot_mount only)
SCENE_SITES: dict[str, tuple[tuple[float, float, float], tuple[float, float, float, float]]] = {
    k: (tuple(float(x) for x in p), tuple(float(x) for x in q)) for k, (p, q) in _L.SITE_POSES.items()
}
#: camera names of the ``icu_bay`` variant (``empty`` has cam_hero and cam_top only)
SCENE_CAMERAS: tuple[str, ...] = tuple(_CAMERA_POSES)
EMPTY_CAMERAS: tuple[str, ...] = tuple(_EMPTY_CAMERAS)
#: real masses (kg, design values) of the scene bodies
SCENE_MASSES_KG: dict[str, float] = dict(_L.MASSES_KG)


def build_scene(spec: mujoco.MjSpec, variant: str = "icu_bay") -> None:
    """Add the room, furniture, equipment, lights, cameras, sites and visual settings to ``spec`` (in place)."""
    if variant not in SCENE_VARIANTS:
        raise ValueError(f"unknown scene variant {variant!r}; expected one of {SCENE_VARIANTS}")
    if variant == "icu_bay":
        _build_icu_bay(spec)
    else:
        _build_empty(spec)


__all__ = ["build_scene", "SCENE_SITES", "SCENE_CAMERAS", "SCENE_VARIANTS", "EMPTY_CAMERAS", "SCENE_MASSES_KG"]
