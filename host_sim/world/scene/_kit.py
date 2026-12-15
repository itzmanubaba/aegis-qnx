"""Small MjSpec construction kit used by the scene builder (private module)."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import mujoco
import numpy as np

from . import texgen

G = mujoco.mjtGeom
# Geom groups used by the scene (documented in NOTICE.md / README of this package):
GROUP_PHYSICAL = 0      # visible and collidable (furniture bodies, walls, floor)
GROUP_DECOR = 1         # visible, contype = conaffinity = 0 (screens, cables, labels, small hardware)


def look_at_quat(pos, target, up=(0.0, 0.0, 1.0)) -> list[float]:
    """Quaternion [w,x,y,z] for a MuJoCo camera at ``pos`` looking at ``target`` (camera looks along its -Z)."""
    p = np.asarray(pos, float)
    f = np.asarray(target, float) - p
    f /= np.linalg.norm(f)
    u = np.asarray(up, float)
    r = np.cross(f, u)
    if np.linalg.norm(r) < 1e-9:
        r = np.cross(f, (0.0, 1.0, 0.0))
    r /= np.linalg.norm(r)
    y = np.cross(r, f)
    mat = np.column_stack([r, y, -f]).reshape(-1)
    q = np.zeros(4)
    mujoco.mju_mat2Quat(q, mat)
    return [float(v) for v in q]


def yaw_quat(deg: float) -> list[float]:
    a = math.radians(deg) / 2
    return [math.cos(a), 0.0, 0.0, math.sin(a)]


def axis_quat(axis, deg: float) -> list[float]:
    ax = np.asarray(axis, float)
    ax /= np.linalg.norm(ax)
    a = math.radians(deg) / 2
    return [math.cos(a), *(math.sin(a) * ax)]


def qmul(a, b) -> list[float]:
    out = np.zeros(4)
    mujoco.mju_mulQuat(out, np.asarray(a, float), np.asarray(b, float))
    return [float(v) for v in out]


def box_inertia(mass: float, size_full) -> list[float]:
    x, y, z = size_full
    return [mass / 12 * (y * y + z * z), mass / 12 * (x * x + z * z), mass / 12 * (x * x + y * y)]


@dataclass
class Kit:
    spec: mujoco.MjSpec
    n_geoms: int = 0
    bodies: dict = field(default_factory=dict)
    _meshes: set = field(default_factory=set)
    _mats: set = field(default_factory=set)
    _texs: set = field(default_factory=set)

    # ------------------------------------------------------------------ assets
    def texture(self, name: str, png: str | None = None, **kw):
        full = f"scene_tex_{name}"
        if full in self._texs:
            return full
        t = self.spec.add_texture(name=full, type=kw.pop("type", mujoco.mjtTexture.mjTEXTURE_2D))
        if png is not None:
            t.file = str(texgen.tex_path(png))
        for k, v in kw.items():
            setattr(t, k, v)
        self._texs.add(full)
        return full

    def material(self, name: str, *, rgba=(1, 1, 1, 1), tex: str | None = None, texrepeat=(1, 1),
                 texuniform=False, specular=0.2, shininess=0.3, reflectance=0.0, emission=0.0,
                 metallic=0.0, roughness=0.6, exact_name: bool = False) -> str:
        full = name if exact_name else f"scene_mat_{name}"
        if full in self._mats:
            return full
        m = self.spec.add_material(name=full)
        m.rgba = list(rgba)
        if tex:
            m.textures[mujoco.mjtTextureRole.mjTEXROLE_RGB] = self.texture(tex, tex)
            m.texrepeat = list(texrepeat)
            m.texuniform = texuniform
        m.specular = specular
        m.shininess = shininess
        m.reflectance = reflectance
        m.emission = emission
        m.metallic = metallic
        m.roughness = roughness
        self._mats.add(full)
        return full

    def quad_mesh(self, name: str, w: float, h: float, u=(0.0, 1.0), v=(0.0, 1.0)) -> str:
        """Flat textured rectangle in its local XY plane, normal +Z, UVs spanning the full texture."""
        full = f"scene_mesh_{name}"
        if full in self._meshes:
            return full
        me = self.spec.add_mesh(name=full)
        hw, hh = w / 2, h / 2
        me.uservert = [-hw, -hh, 0, hw, -hh, 0, hw, hh, 0, -hw, hh, 0]
        me.userface = [0, 1, 2, 0, 2, 3]
        me.usertexcoord = [u[0], v[1], u[1], v[1], u[1], v[0], u[0], v[0]]
        me.userfacetexcoord = [0, 1, 2, 0, 2, 3]
        me.inertia = mujoco.mjtMeshInertia.mjMESH_INERTIA_SHELL
        self._meshes.add(full)
        return full

    # ------------------------------------------------------------------ bodies / geoms
    def body(self, name: str, pos=(0, 0, 0), quat=(1, 0, 0, 0), mass: float | None = None,
             size_full=(0.2, 0.2, 0.2), parent=None, com=None):
        """Static body with an explicit design-value mass. ``com`` = centre of mass in the body frame (default: the
        body origin)."""
        parent = parent if parent is not None else self.spec.worldbody
        b = parent.add_body(name=name, pos=list(pos), quat=list(quat))
        if mass is not None:
            b.mass = mass
            b.inertia = box_inertia(mass, size_full)
            if com is not None:
                b.ipos = list(com)
            b.explicitinertial = True
        self.bodies[name] = b
        return b

    def _geom(self, body, name, gtype, size, pos, quat, material, rgba, decor, group, **kw):
        g = body.add_geom(name=name, type=gtype, size=list(size) + [0.0] * (3 - len(size)),
                          pos=list(pos), quat=list(quat))
        if material:
            g.material = material
        if rgba is not None:
            g.rgba = list(rgba)
        if decor:
            g.contype = 0
            g.conaffinity = 0
            g.group = GROUP_DECOR if group is None else group
        else:
            g.group = GROUP_PHYSICAL if group is None else group
        for k, v in kw.items():
            setattr(g, k, v)
        self.n_geoms += 1
        return g

    def box(self, body, name, half, pos=(0, 0, 0), quat=(1, 0, 0, 0), mat=None, rgba=None, decor=False,
            group=None, **kw):
        return self._geom(body, name, G.mjGEOM_BOX, half, pos, quat, mat, rgba, decor, group, **kw)

    def cyl(self, body, name, r, half_h, pos=(0, 0, 0), quat=(1, 0, 0, 0), mat=None, rgba=None, decor=False,
            group=None, **kw):
        return self._geom(body, name, G.mjGEOM_CYLINDER, (r, half_h), pos, quat, mat, rgba, decor, group, **kw)

    def sphere(self, body, name, r, pos=(0, 0, 0), mat=None, rgba=None, decor=False, group=None, **kw):
        return self._geom(body, name, G.mjGEOM_SPHERE, (r,), pos, (1, 0, 0, 0), mat, rgba, decor, group, **kw)

    def ellipsoid(self, body, name, radii, pos=(0, 0, 0), quat=(1, 0, 0, 0), mat=None, rgba=None, decor=False,
                  group=None, **kw):
        return self._geom(body, name, G.mjGEOM_ELLIPSOID, radii, pos, quat, mat, rgba, decor, group, **kw)

    def capsule_ft(self, body, name, a, b, r, mat=None, rgba=None, decor=False, group=None, **kw):
        g = body.add_geom(name=name, type=G.mjGEOM_CAPSULE)
        g.fromto = list(a) + list(b)
        g.size = [r, 0, 0]
        if mat:
            g.material = mat
        if rgba is not None:
            g.rgba = list(rgba)
        if decor:
            g.contype = 0
            g.conaffinity = 0
            g.group = GROUP_DECOR if group is None else group
        else:
            g.group = GROUP_PHYSICAL if group is None else group
        for k, v in kw.items():
            setattr(g, k, v)
        self.n_geoms += 1
        return g

    def cyl_ft(self, body, name, a, b, r, mat=None, rgba=None, decor=False, group=None):
        g = self.capsule_ft(body, name, a, b, r, mat, rgba, decor, group)
        g.type = G.mjGEOM_CYLINDER
        return g

    def quad(self, body, name, mesh, pos, quat, mat, decor=True):
        g = body.add_geom(name=name, type=G.mjGEOM_MESH, meshname=mesh, pos=list(pos), quat=list(quat))
        g.material = mat
        if decor:
            g.contype = 0
            g.conaffinity = 0
            g.group = GROUP_DECOR
        self.n_geoms += 1
        return g

    def polyline(self, body, name, pts, r, mat=None, rgba=None, decor=True):
        """Chain of capsules through ``pts`` (cables, hoses, tubing)."""
        for i in range(len(pts) - 1):
            self.capsule_ft(body, f"{name}_{i}", pts[i], pts[i + 1], r, mat=mat, rgba=rgba, decor=decor)


def bezier(p0, p1, p2, p3, n=10) -> list[list[float]]:
    p0, p1, p2, p3 = (np.asarray(p, float) for p in (p0, p1, p2, p3))
    out = []
    for i in range(n + 1):
        t = i / n
        q = (1 - t) ** 3 * p0 + 3 * (1 - t) ** 2 * t * p1 + 3 * (1 - t) * t * t * p2 + t ** 3 * p3
        out.append([float(v) for v in q])
    return out
