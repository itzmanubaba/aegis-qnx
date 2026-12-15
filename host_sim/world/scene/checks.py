"""Measurements the scene stream runs on itself (used by ``tests/`` and by ``render_check``).

Everything here measures the compiled MuJoCo model; nothing is asserted from constants alone.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import mujoco
import numpy as np

from . import SCENE_SITES, build_scene
from . import layout as L
from .robot_attach import RobotUnavailable, attach_gen3, home_q, ik_site, robot_qpos_adr  # noqa: F401 (re-export)

# Objects the contract (§1.2) requires to sit outside the 1.0 m reach sphere around robot_mount.
FREE_OBJECTS = ("scene_window", "scene_sink", "scene_chair", "scene_curtain_a", "scene_curtain_b",
                "scene_gas_panel", "scene_bin", "scene_sharps")

# eFAST window centres used to drive the robot through realistic scan postures for the robot-vs-SCENE clearance
# check (the patient itself is the human stream's and is not part of this check). Integrator: these are now the human
# stream's world.human.SCAN_WINDOWS positions (pre-merge the scene stream used approximate stand-ins).
def _windows_w() -> dict:
    from world.human import SCAN_WINDOWS
    return {k: tuple(float(x) for x in v["pos_w"]) for k, v in SCAN_WINDOWS.items()}


ASSUMED_WINDOWS_W = _windows_w()


def compose(variant: str = "icu_bay", robot: bool = True):
    spec = mujoco.MjSpec()
    build_scene(spec, variant)
    # composed-model options set before attaching (scene R2): Gen3's own 1 ms implicitfast, no attach conflict
    spec.option.timestep = 0.001
    spec.option.integrator = mujoco.mjtIntegrator.mjINT_IMPLICITFAST
    src = None
    if robot:
        src = attach_gen3(spec)
    m = spec.compile()
    d = mujoco.MjData(m)
    if robot:
        d.qpos[robot_qpos_adr(m)] = home_q(m)
    mujoco.mj_forward(m, d)
    return m, d, src


def body_name(m, b):
    return mujoco.mj_id2name(m, mujoco.mjtObj.mjOBJ_BODY, int(b)) or ""


def geom_label(m, g):
    return mujoco.mj_id2name(m, mujoco.mjtObj.mjOBJ_GEOM, int(g)) or f"<geom {g} of {body_name(m, m.geom_bodyid[g])}>"


def _root_name(m, g):
    """Top-level body under world for a geom (scene bodies have names starting with scene_)."""
    b = int(m.geom_bodyid[g])
    while m.body_parentid[b] != 0:
        b = int(m.body_parentid[b])
    return body_name(m, b)


def scene_physical_geoms(m) -> np.ndarray:
    out = []
    for g in range(m.ngeom):
        nm = mujoco.mj_id2name(m, mujoco.mjtObj.mjOBJ_GEOM, g) or ""
        if nm.startswith("scene_") and (m.geom_contype[g] or m.geom_conaffinity[g]):
            out.append(g)
    return np.array(out, int)


def robot_collision_geoms(m, moving_only: bool = True) -> np.ndarray:
    """Robot collision geoms. ``moving_only`` drops geoms on bodies welded to the world (the base sits ON the cart
    top by design: that interface is a mount, not a clearance)."""
    out = []
    for g in range(m.ngeom):
        b = int(m.geom_bodyid[g])
        if moving_only and m.body_weldid[b] == 0:
            continue
        if body_name(m, b).startswith("r_") and (m.geom_contype[g] or m.geom_conaffinity[g]):
            out.append(g)
    return np.array(out, int)


def site_errors(m, d, variant="icu_bay") -> dict:
    names = L.EMPTY_SITES if variant == "empty" else tuple(SCENE_SITES)
    errs = {}
    for nm in names:
        pos, quat = SCENE_SITES[nm]
        sid = m.site(nm).id
        q = np.zeros(4)
        mujoco.mju_mat2Quat(q, d.site_xmat[sid])
        dq = min(np.linalg.norm(q - np.asarray(quat)), np.linalg.norm(q + np.asarray(quat)))
        errs[nm] = {"pos_err_m": float(np.linalg.norm(d.site_xpos[sid] - np.asarray(pos))), "quat_err": float(dq)}
    return errs


def scene_contacts(m, d) -> list[dict]:
    """Active contacts in ``d`` that involve a robot body and a scene geom."""
    out = []
    for i in range(d.ncon):
        c = d.contact[i]
        n1, n2 = _root_name(m, c.geom1), _root_name(m, c.geom2)
        if ("scene_" in n1[:6] or "scene_" in n2[:6]) and (n1.startswith("r_") or n2.startswith("r_")):
            out.append({"geom1": geom_label(m, c.geom1), "geom2": geom_label(m, c.geom2), "dist": float(c.dist)})
    return out


def min_clearance(m, d, rgeoms, sgeoms, distmax=0.25) -> tuple[float, str, str]:
    best = (distmax, "", "")
    for g1 in rgeoms:
        for g2 in sgeoms:
            dist = mujoco.mj_geomDistance(m, d, int(g1), int(g2), distmax, None)
            if dist < best[0]:
                best = (float(dist), geom_label(m, g1), geom_label(m, g2))
    return best


def _near_scene_geoms(m, d, radius=1.6):
    mount = np.asarray(L.ROBOT_MOUNT_POS)
    sg = scene_physical_geoms(m)
    keep = []
    for g in sg:
        if m.geom_type[g] == mujoco.mjtGeom.mjGEOM_PLANE:
            keep.append(g)
            continue
        if np.linalg.norm(d.geom_xpos[g] - mount) - m.geom_rbound[g] < radius:
            keep.append(g)
    return np.array(keep, int)


@dataclass
class PathResult:
    windows: dict
    samples: int
    contacts: int
    min_clearance_m: float
    closest_pair: tuple
    seconds: float


TOOL_AXES = {"tool-down": (0.0, 0.0, -1.0), "tilted-45-toward-+y": (0.0, 0.70710678, -0.70710678)}


def _ik_best(m, d, sid, target, q_seed, axis, tries: int = 24):
    rng = np.random.default_rng(0)
    best = ik_site(m, d, sid, target, axis, q_seed)
    for _ in range(tries):
        if best[1] < 1e-4:
            break
        q0 = np.asarray(q_seed) + rng.normal(0, 0.8, 7)
        cand = ik_site(m, d, sid, target, axis, q0)
        if cand[1] < best[1]:
            best = cand
    return best


def scan_path_check(m, d, steps_per_leg: int = 40) -> PathResult:
    """Drive the robot test double home -> approach(RUQ) -> contact -> ... -> home in joint space and measure, at every
    sample, robot-vs-scene contacts and the minimum robot-to-scene clearance (mj_geomDistance)."""
    t0 = time.time()
    adr = robot_qpos_adr(m)
    qh = home_q(m)
    rg = robot_collision_geoms(m)
    sg = _near_scene_geoms(m, d)
    sid = "r_pinch_site"
    wins = {}
    waypoints = [qh]
    q_prev = qh
    for name, p in ASSUMED_WINDOWS_W.items():
        above = np.asarray(p) + (0, 0, 0.12)
        for orient, axis in TOOL_AXES.items():
            # pinch_site +Z points out of the tool; tool-down = +Z along world -Z (normal to the skin).
            q_a, e_a = _ik_best(m, d, sid, above, q_prev, axis)
            q_c, e_c = ik_site(m, d, sid, np.asarray(p) + (0, 0, 0.02), axis, q_a)
            if max(e_a, e_c) < 2e-3:
                break
        wins[name] = {"orientation": orient, "ik_err_above_m": e_a, "ik_err_contact_m": e_c, "target_w": list(p)}
        waypoints += [q_a, q_c, q_a]
        q_prev = q_a
    waypoints.append(qh)
    n_contacts = 0
    best = (np.inf, "", "")
    samples = 0
    for a, b in zip(waypoints[:-1], waypoints[1:]):
        for s in np.linspace(0, 1, steps_per_leg, endpoint=False):
            d.qpos[adr] = (1 - s) * a + s * b
            mujoco.mj_forward(m, d)
            samples += 1
            n_contacts += len(scene_contacts(m, d))
            c = min_clearance(m, d, rg, sg)
            if c[0] < best[0]:
                best = c
    d.qpos[adr] = qh
    mujoco.mj_forward(m, d)
    return PathResult(wins, samples, n_contacts, float(best[0]), (best[1], best[2]), time.time() - t0)


def point_geom_distance(m, d, g, p) -> float:
    """Distance from world point ``p`` to geom ``g``: exact for boxes, bounding sphere (conservative) otherwise."""
    p = np.asarray(p, float)
    c = d.geom_xpos[g]
    if m.geom_type[g] == mujoco.mjtGeom.mjGEOM_BOX:
        R = d.geom_xmat[g].reshape(3, 3)
        loc = R.T @ (p - c)
        q = np.abs(loc) - m.geom_size[g]
        return float(np.linalg.norm(np.maximum(q, 0)) + min(q.max(), 0.0))
    return float(np.linalg.norm(p - c) - m.geom_rbound[g])


def reach_sphere_distances(m, d) -> dict:
    """Minimum distance from robot_mount to each listed free object's geoms (exact for boxes, else conservative)."""
    mount = np.asarray(L.ROBOT_MOUNT_POS)
    out = {}
    for name in FREE_OBJECTS:
        bid = m.body(name).id
        dmin = np.inf
        for g in range(m.ngeom):
            b = int(m.geom_bodyid[g])
            while b not in (0, bid):
                b = int(m.body_parentid[b])
            if b != bid:
                continue
            dmin = min(dmin, point_geom_distance(m, d, g, mount))
        out[name] = float(dmin)
    return out


def step_cost(m, d, n=1000, blocks=7) -> float:
    """Best-of-``blocks`` mean wall time of one mj_step (s) with the robot holding its pose (servo ctrl = qpos).
    Best-of because the host is shared with other jobs; the minimum is the least-disturbed estimate."""
    adr = robot_qpos_adr(m) if m.njnt else []
    if m.nu:
        d.ctrl[:] = d.qpos[adr][: m.nu]
    for _ in range(50):
        mujoco.mj_step(m, d)
    best = float("inf")
    for _ in range(blocks):
        t = time.perf_counter()
        for _ in range(n):
            mujoco.mj_step(m, d)
        best = min(best, (time.perf_counter() - t) / n)
    return best
