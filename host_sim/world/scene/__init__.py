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


def enable_free_gel_bottle(spec: mujoco.MjSpec) -> None:
    """Opt-in (Tier B hand-over prop): give ``scene_gel_bottle`` a free joint so it can be picked up and placed.

    Not done by ``build_scene`` because a free joint adds 7 qpos / 6 dof *before* anything attached later in the
    world body (e.g. the robot), which would shift qpos indices other streams may rely on. Call it after
    ``build_scene(spec, "icu_bay")`` only when the composed model is built with that in mind; the joint is named
    ``scene_gel_bottle_free``.
    """
    body = spec.body("scene_gel_bottle")
    if body is None or body.name != "scene_gel_bottle":
        raise ValueError("scene_gel_bottle not in spec (build the icu_bay variant first)")
    if any(j.name == "scene_gel_bottle_free" for j in body.joints):
        return
    body.add_freejoint(name="scene_gel_bottle_free")


__all__ = ["build_scene", "enable_free_gel_bottle", "SCENE_SITES", "SCENE_CAMERAS", "SCENE_VARIANTS", "EMPTY_CAMERAS", "SCENE_MASSES_KG"]
