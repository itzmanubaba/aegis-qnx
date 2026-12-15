"""Proximity spheres covering every collidable human segment (contract §3.4 ``hsphere``, §4.3).

Kinds (wire values, contract §3.4): 1 STAFF, 2 PATIENT_BODY, 3 PATIENT_HEAD, 4 PATIENT_CONTACT_OK.
* nurse: every sphere is STAFF.
* patient head and neck: PATIENT_HEAD (face-strike hazard).
* patient abdomen and the suprapubic front of the pelvis: PATIENT_CONTACT_OK. These spheres are
  *inscribed*: each is tangent to the skin from the inside at a surface sample, so the union follows the
  real skin to within a few mm where the probe works (a circumscribed cover would put the "skin" several
  cm above the real one and block the scan).
* everything else on the patient: PATIENT_BODY (conservative covers).

Sphere counts are kept small on purpose: the plant sends at most 16 spheres per packet.
"""
from __future__ import annotations

import math
from typing import NamedTuple

import numpy as np

from .body import NURSE, PATIENT, PersonModel

KIND_STAFF, KIND_PATIENT_BODY, KIND_PATIENT_HEAD, KIND_PATIENT_CONTACT_OK = 1, 2, 3, 4
KIND_NAMES = {1: "STAFF", 2: "PATIENT_BODY", 3: "PATIENT_HEAD", 4: "PATIENT_CONTACT_OK"}


class Sphere(NamedTuple):
    c_w: np.ndarray  # centre, world frame (m)
    r: float  # radius (m)
    v_w: np.ndarray  # centre velocity, world frame (m/s)
    human_id: int  # 1 patient, 2 nurse
    kind: int  # KIND_*


def _capsule_spheres(a, b, r, pad=0.004):
    a, b = np.asarray(a, float), np.asarray(b, float)
    L = float(np.linalg.norm(b - a))
    n = max(2, int(math.ceil(L / (1.4 * r))) + 1)
    return [(a + (b - a) * i / (n - 1), r + pad) for i in range(n)]


def _ellipsoid_cover(centre, size, R_local=np.eye(3), pad=0.004, max_n=6):
    """Conservative cover: spheres of the smallest semi-axis radius on the mid-plane of the two larger axes."""
    size = np.asarray(size, float)
    order = np.argsort(size)  # smallest first
    m = size[order[0]]
    A, B = size[order[2]], size[order[1]]
    out = []
    # inner ellipse for centres
    ia, ib = max(A - m, 0.0), max(B - m, 0.0)
    na = max(1, int(math.ceil(2 * ia / (1.2 * m))) + 1) if ia > 1e-6 else 1
    nb = max(1, int(math.ceil(2 * ib / (1.2 * m))) + 1) if ib > 1e-6 else 1
    na, nb = min(na, max_n), min(nb, max_n)
    for i in range(na):
        for j in range(nb):
            u = -ia + 2 * ia * i / (na - 1) if na > 1 else 0.0
            w = -ib + 2 * ib * j / (nb - 1) if nb > 1 else 0.0
            if ia > 0 and ib > 0 and (u / ia) ** 2 + (w / ib) ** 2 > 1.0001:
                continue
            p = np.zeros(3)
            p[order[2]] = u
            p[order[1]] = w
            # radius grows a little toward the centre so the thickness there is still covered
            out.append((np.asarray(centre) + R_local @ p, m + pad))
    return out


def _inscribed_patch(centre, size, ys, zs, r):
    """Spheres tangent to the anterior (+x) surface of an ellipsoid at (y, z) samples, from inside."""
    a, b, c = size
    out = []
    for y in ys:
        for z in zs:
            k = 1.0 - (y / b) ** 2 - (z / c) ** 2
            if k <= 0.05:
                continue
            x = a * math.sqrt(k)
            n = np.array([x / a ** 2, y / b ** 2, z / c ** 2])
            n /= np.linalg.norm(n)
            p = np.asarray(centre) + np.array([x, y, z])
            out.append((p - r * n, r))
    return out


def _person_spheres(person: PersonModel, patient: bool) -> dict:
    """segment -> list[(local_centre[3], r, kind)]"""
    out: dict[str, list] = {}
    for name, seg in person.segments.items():
        lst = []
        if patient:
            kind = KIND_PATIENT_HEAD if name == "head" else KIND_PATIENT_BODY
        else:
            kind = KIND_STAFF
        for g in seg.geoms:
            if not g.collide:
                continue
            if g.type == "capsule":
                f = g.fromto
                for c, r in _capsule_spheres(f[:3], f[3:], g.size[0]):
                    lst.append((c, r, kind))
            elif g.type == "ellipsoid":
                if patient and name == "abdomen":
                    # CONTACT_OK: inscribed patch over the scanned front + a conservative core for the rest
                    a, b, c = g.size
                    for cc, r in _inscribed_patch(g.pos, g.size, ys=(-0.095, 0.0, 0.095), zs=(-0.02, 0.065), r=0.085):
                        lst.append((cc, r, KIND_PATIENT_CONTACT_OK))
                    continue
                if patient and name == "pelvis":
                    for cc, r in _inscribed_patch(g.pos, g.size, ys=(0.0,), zs=(0.040,), r=0.085):
                        lst.append((cc, r, KIND_PATIENT_CONTACT_OK))
                    for cc, r in _ellipsoid_cover(g.pos, np.asarray(g.size) * np.array([0.82, 1.0, 1.0]), max_n=3):
                        lst.append((cc - np.array([0.02, 0, 0]), r, kind))
                    continue
                if name == "head":
                    # one sphere around the skull (face, nose and ears inside it)
                    lst.append((np.asarray(g.pos), float(max(g.size)) + 0.006, kind))
                    continue
                for cc, r in _ellipsoid_cover(g.pos, g.size, max_n=3):
                    lst.append((cc, r, kind))
            elif g.type == "box":
                hx, hy, hz = g.size
                L = max(hx, hy, hz)
                r = math.sqrt(hx * hx + hy * hy + hz * hz - L * L) + 0.004
                ax = int(np.argmax([hx, hy, hz]))
                n = max(2, int(math.ceil(2 * L / (1.5 * r))) + 1)
                for i in range(n):
                    c = np.asarray(g.pos, float).copy()
                    c[ax] += -L + 2 * L * i / (n - 1) if n > 1 else 0.0
                    lst.append((c, r, kind))
            elif g.type == "sphere":
                lst.append((np.asarray(g.pos), g.size[0] + 0.004, kind))
        if lst:
            out[name] = [(np.asarray(c, float), float(r), int(k)) for c, r, k in lst]
    return out


SEGMENT_SPHERES = {
    "patient": _person_spheres(PATIENT, patient=True),
    "nurse": _person_spheres(NURSE, patient=False),
}


def sphere_table(who: str) -> list[tuple[str, np.ndarray, float, int]]:
    """Flat list (segment, local_centre, r, kind) in a fixed order."""
    return [(seg, c, r, k) for seg, lst in SEGMENT_SPHERES[who].items() for (c, r, k) in lst]


def sample_geom_surface(g, n: int = 40) -> np.ndarray:
    """Points on the surface of a collidable GeomDef in its segment-local frame (for coverage tests)."""
    rng = np.random.default_rng(1234)
    pts = []
    if g.type == "capsule":
        a, b = np.asarray(g.fromto[:3]), np.asarray(g.fromto[3:])
        r = g.size[0]
        ax = b - a
        L = np.linalg.norm(ax)
        ax /= L
        tmp = np.array([1.0, 0, 0]) if abs(ax[0]) < 0.9 else np.array([0, 1.0, 0])
        e1 = np.cross(ax, tmp)
        e1 /= np.linalg.norm(e1)
        e2 = np.cross(ax, e1)
        for _ in range(n):
            t = rng.uniform(0, 1)
            th = rng.uniform(0, 2 * math.pi)
            pts.append(a + ax * L * t + r * (math.cos(th) * e1 + math.sin(th) * e2))
    elif g.type == "ellipsoid":
        for _ in range(n):
            v = rng.normal(size=3)
            v /= np.linalg.norm(v)
            pts.append(np.asarray(g.pos) + v * np.asarray(g.size))
    elif g.type == "box":
        for _ in range(n):
            v = rng.uniform(-1, 1, size=3)
            k = rng.integers(0, 3)
            v[k] = np.sign(v[k]) or 1.0
            pts.append(np.asarray(g.pos) + v * np.asarray(g.size))
    elif g.type == "sphere":
        for _ in range(n):
            v = rng.normal(size=3)
            v /= np.linalg.norm(v)
            pts.append(np.asarray(g.pos) + v * g.size[0])
    return np.asarray(pts)
