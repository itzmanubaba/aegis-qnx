"""attach_humans(): add the patient and the nurse to an MjSpec as mocap segment bodies (contract §5.3)."""
from __future__ import annotations

import math

import mujoco
import numpy as np

from .body import MATERIALS, PEOPLE, TEXTURES
from .kin import frame_from_z_x, mat_to_quat
from .skin import SKIN_PARAMS

_GEOM_TYPES = {
    "sphere": mujoco.mjtGeom.mjGEOM_SPHERE,
    "capsule": mujoco.mjtGeom.mjGEOM_CAPSULE,
    "ellipsoid": mujoco.mjtGeom.mjGEOM_ELLIPSOID,
    "box": mujoco.mjtGeom.mjGEOM_BOX,
    "cylinder": mujoco.mjtGeom.mjGEOM_CYLINDER,
}

MAT_PREFIX = "human_mat_"
TEX_PREFIX = "human_tex_"
COLLIDE_GROUP = 0
VISUAL_GROUP = 1

# --------------------------------------------------------------------------------------------
# Scan windows: surface points of the patient's abdomen/pelvis ellipsoids, in segment-local
# coordinates relative to the geom centre (y = patient's left, z = superior). The patient's right
# side (RUQ) faces the robot (world -Y). DESIGN VALUES placed by surface anatomy, not imaging.
_WINDOW_SPEC = {
    # name: (segment, geom, y_rel, z_rel, sweep axis in local frame)
    "RUQ": ("abdomen", "abdomen", -0.075, 0.050, (0.0, 0.0, 1.0)),
    "LUQ": ("abdomen", "abdomen", 0.075, 0.050, (0.0, 0.0, 1.0)),
    "SUBX": ("abdomen", "abdomen", 0.0, 0.088, (0.0, 1.0, 0.0)),
    "SUPRA": ("pelvis", "pelvis", 0.0, 0.040, (0.0, 1.0, 0.0)),
}


def _geom_def(person, seg_name, geom_name):
    for g in person.segments[seg_name].geoms:
        if g.name == geom_name:
            return g
    raise KeyError(geom_name)


def scan_window_local(name: str) -> tuple[str, np.ndarray, np.ndarray, np.ndarray]:
    """(segment, pos_local, normal_local, axis_local) of a scan window on the patient (exact ellipsoid surface)."""
    person = PEOPLE["patient"]
    seg, gname, y, z, axis = _WINDOW_SPEC[name]
    g = _geom_def(person, seg, gname)
    a, b, c = g.size
    r2 = 1.0 - (y / b) ** 2 - (z / c) ** 2
    x = a * math.sqrt(max(r2, 0.0))
    centre = np.asarray(g.pos, dtype=float)
    p = centre + np.array([x, y, z])
    n = np.array([x / a ** 2, y / b ** 2, z / c ** 2])
    n /= np.linalg.norm(n)
    ax = np.asarray(axis, dtype=float)
    ax = ax - n * float(ax @ n)
    ax /= np.linalg.norm(ax)
    return seg, p, n, ax


def _add_assets(spec: mujoco.MjSpec) -> None:
    existing = {m.name for m in spec.materials}
    if f"{MAT_PREFIX}skin_patient" in existing:
        return
    for tname, t in TEXTURES.items():
        tex = spec.add_texture()
        tex.name = TEX_PREFIX + tname
        tex.type = mujoco.mjtTexture.mjTEXTURE_2D
        tex.builtin = mujoco.mjtBuiltin.mjBUILTIN_CHECKER
        tex.rgb1 = list(t["rgb1"])
        tex.rgb2 = list(t["rgb2"])
        tex.width = t["width"]
        tex.height = t["height"]
    for mname, m in MATERIALS.items():
        mat = spec.add_material()
        mat.name = MAT_PREFIX + mname
        mat.rgba = list(m["rgba"])
        mat.specular = m["specular"]
        mat.shininess = m["shininess"]
        mat.reflectance = m["reflectance"]
        if "texture" in m:
            texs = list(mat.textures)
            texs[int(mujoco.mjtTextureRole.mjTEXROLE_RGB)] = TEX_PREFIX + m["texture"]
            mat.textures = texs
            mat.texrepeat = list(TEXTURES[m["texture"]]["repeat"])


def attach_humans(spec: mujoco.MjSpec, cast=("patient", "nurse")) -> None:
    """Add mocap segment bodies for every person in ``cast`` (prefixes ``patient_`` / ``nurse_``).

    Bodies are posed at t = 0 of the default (idle) motion; call ``HumanAnimator.apply`` every
    physics step. Adds sites ``patient_scan_<WINDOW>`` and the camera ``nurse_pov``.
    """
    from .scripts import initial_poses  # local import: avoid a cycle

    cast = tuple(cast)
    for who in cast:
        if who not in PEOPLE:
            raise ValueError(f"unknown cast member {who!r}; expected 'patient' and/or 'nurse'")
    _add_assets(spec)
    poses0 = initial_poses()
    for who in cast:
        person = PEOPLE[who]
        for seg_name, seg in person.segments.items():
            p, R = poses0[who][seg_name]
            body = spec.worldbody.add_body(name=f"{person.prefix}_{seg_name}", mocap=True,
                                           pos=list(p), quat=list(mat_to_quat(R)))
            for g in seg.geoms:
                geom = body.add_geom()
                geom.name = f"{person.prefix}_{g.name}"
                geom.type = _GEOM_TYPES[g.type]
                size = list(g.size) + [0.0] * (3 - len(g.size))
                geom.size = size
                if g.fromto is not None:
                    geom.fromto = list(g.fromto)
                else:
                    geom.pos = list(g.pos)
                    geom.quat = list(g.quat)
                geom.material = MAT_PREFIX + g.material
                if g.collide:
                    geom.group = COLLIDE_GROUP
                    geom.contype = 1
                    geom.conaffinity = 1
                    geom.condim = 3
                    if g.skin is not None:
                        sp = SKIN_PARAMS[g.skin]
                        geom.solref = list(sp["solref"])
                        geom.solimp = list(sp["solimp"])
                        geom.friction = list(sp["friction"])
                        geom.priority = 1
                else:
                    geom.group = VISUAL_GROUP
                    geom.contype = 0
                    geom.conaffinity = 0
                geom.density = 1000.0
            if who == "patient":
                for wname in _WINDOW_SPEC:
                    wseg, wp, wn, wax = scan_window_local(wname)
                    if wseg != seg_name:
                        continue
                    Rs = frame_from_z_x(wn, wax)
                    body.add_site(name=f"patient_scan_{wname}", pos=list(wp), quat=list(mat_to_quat(Rs)),
                                  size=[0.012, 0.012, 0.012], rgba=[0.1, 0.9, 0.4, 0.5], group=4)
            if who == "nurse" and seg_name == "head":
                hc = np.asarray(person.dims["head_centre_local"])
                # MuJoCo cameras look along their local -z with +y up: forward = segment +x.
                Rc = np.column_stack([[0.0, -1.0, 0.0], [0.0, 0.0, 1.0], [-1.0, 0.0, 0.0]])
                body.add_camera(name="nurse_pov", pos=list(hc + np.array([0.085, 0.0, 0.02])),
                                quat=list(mat_to_quat(Rc)), fovy=70.0)
            if who == "nurse" and seg_name == "r_hand":
                body.add_site(name="nurse_r_hand_point", pos=[0.0, 0.0, -0.09], size=[0.01, 0.01, 0.01],
                              rgba=[1, 0.6, 0.1, 0.5], group=4)
