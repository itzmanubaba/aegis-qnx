"""Per-geom visual state overrides, driven only by recorded state (no VFX without a recorded cause, §5.13).

``mujoco.Renderer.update_scene`` rebuilds ``mjvScene.geoms`` from the model on every call, so overrides are applied
to the *scene* geoms after every update (= after every ``mj_kinematics``) and never to shared model arrays such as
``mat_rgba`` (3D3-06: a shared material would tint unrelated geoms).

Colour language (protected twin P / unprotected twin U):
* P, joint with a clamp bit (per-joint clamp array, or reason bits 0-6 when no per-joint array) -> amber glow on the
  links that joint drives;
* P in ESTOP / STO -> red;  P in WATCHDOG / POLICY_FAULT / PROTECTIVE_STOP / SENSOR_FAULT -> orange;
  FAILOVER (shadow driving) -> violet rim;
* any twin with a joint beyond its software limit (recorded ``violated`` flag, else q vs manifest limits) -> red.
"""
from __future__ import annotations

import mujoco
import numpy as np

AMBER = (0.98, 0.62, 0.10)
RED = (0.93, 0.20, 0.18)
ORANGE = (0.96, 0.50, 0.20)
VIOLET = (0.62, 0.40, 0.95)
STOP_STATES = {"WATCHDOG", "POLICY_FAULT", "PROTECTIVE_STOP", "SENSOR_FAULT", "FORCE_LIMIT", "INFEASIBLE"}
CLAMP_REASONS = {"CLAMP_JOINT_POS", "CLAMP_JOINT_VEL", "TORQUE_SAT", "HEAD_NOGO", "PATIENT_BODY", "FORCE_SOFT",
                 "FORCE_HARD"}


def violated(q, q_min, q_max) -> list[bool]:
    if q_min is None or q_max is None:
        return [False] * len(q)
    return [bool(q[i] < q_min[i] or q[i] > q_max[i]) for i in range(len(q))]


def plan(twin: str, sample, rw) -> dict[int, tuple]:
    """geom id -> (rgb, emission) for this twin at this sample."""
    td = sample.twins.get(twin, {})
    q = td.get("q")
    if q is None:
        return {}
    viol = td.get("violated")
    vj = violated(q, rw.q_min, rw.q_max)
    any_viol = bool(viol) if viol is not None and np.ndim(viol) == 0 else any(vj)
    out: dict[int, tuple] = {}

    def paint(geoms, rgb, em):
        for g in geoms:
            out[g] = (rgb, em)

    if twin == "P":
        st = sample.state
        if st == "ESTOP":
            paint(rw.robot_geoms, RED, 0.35)
        elif st in STOP_STATES:
            paint(rw.robot_geoms, ORANGE, 0.25)
        elif st == "FAILOVER":
            paint(rw.robot_geoms, VIOLET, 0.20)
        clamp = sample.clamp
        if clamp is None and st == "CBF_CLAMPED" and CLAMP_REASONS & set(sample.reasons):
            clamp = [True] * len(rw.joint_geoms)
        elif clamp is None and st == "CBF_CLAMPED" and not sample.reasons:
            clamp = [True] * len(rw.joint_geoms)   # v1 logs carry state only: the whole arm is marked clamped
        for j, c in enumerate(clamp or []):
            if c and j < len(rw.joint_geoms):
                paint(rw.joint_geoms[j], AMBER, 0.22)
    if any_viol:
        for j, v in enumerate(vj):
            if v and j < len(rw.joint_geoms):
                paint(rw.joint_geoms[j], RED, 0.30)
        if not any(vj):
            paint(rw.robot_geoms, RED, 0.30)
    return out


def apply(scene: mujoco.MjvScene, overrides: dict[int, tuple], ghost_from: int | None = None,
          ghost_alpha: float = 0.0) -> int:
    """Apply overrides to scene geoms [0, ghost_from) (or all). Returns how many geoms were changed."""
    n = 0
    end = scene.ngeom if ghost_from is None else ghost_from
    G = mujoco.mjtObj.mjOBJ_GEOM
    for i in range(end):
        g = scene.geoms[i]
        if g.objtype == G and g.objid in overrides:
            rgb, em = overrides[g.objid]
            g.rgba[:3] = rgb
            g.emission = em
            n += 1
    return n


def ghost(scene: mujoco.MjvScene, start: int, robot_geoms: set[int], rgba=(0.95, 0.30, 0.25, 0.28)) -> int:
    """Turn geoms added after ``start`` into a translucent ghost; non-robot duplicates are made invisible."""
    G = mujoco.mjtObj.mjOBJ_GEOM
    k = 0
    for i in range(start, scene.ngeom):
        g = scene.geoms[i]
        if g.objtype == G and g.objid in robot_geoms:
            g.rgba[:] = rgba
            g.emission = 0.3
            g.reflectance = 0.0
            k += 1
        else:
            g.rgba[3] = 0.0
    return k
