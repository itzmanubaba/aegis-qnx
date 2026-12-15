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


def _fib_dirs(n: int = 600) -> np.ndarray:
    k = np.arange(n) + 0.5
    phi = np.arccos(1 - 2 * k / n)
    th = math.pi * (1 + 5 ** 0.5) * k
    return np.column_stack([np.cos(th) * np.sin(phi), np.sin(th) * np.sin(phi), np.cos(phi)])


_FIB = _fib_dirs()


def _ellipsoid_cover(centre, size, R_local=np.eye(3), pad=0.006, max_n=3, keep=None, shift=(0.0, 0.0, 0.0)):
    """Cover an ellipsoid surface with spheres: centres on the inner ellipse spanned by the two larger
    semi-axes, each radius = farthest surface sample assigned to it (nearest-centre assignment) + pad.
    ``keep(points) -> bool mask`` restricts which surface samples must be covered."""
    size = np.asarray(size, float)
    order = np.argsort(size)
    m = size[order[0]]
    A, B = size[order[2]], size[order[1]]
    ia, ib = max(A - m, 0.0), max(B - m, 0.0)
    na = min(max_n, max(1, int(math.ceil(2 * ia / (1.3 * m))) + 1)) if ia > 1e-6 else 1
    nb = min(max_n, max(1, int(math.ceil(2 * ib / (1.3 * m))) + 1)) if ib > 1e-6 else 1
    cs = []
    for i in range(na):
        for j in range(nb):
            u = -ia + 2 * ia * i / (na - 1) if na > 1 else 0.0
            w = -ib + 2 * ib * j / (nb - 1) if nb > 1 else 0.0
            if ia > 0 and ib > 0 and (u / ia) ** 2 + (w / ib) ** 2 > 1.0001:
                # pull corner centres onto the inner ellipse
                k = 1.0 / math.sqrt((u / ia) ** 2 + (w / ib) ** 2)
                u, w = u * k, w * k
            p = np.zeros(3)
            p[order[2]] = u
            p[order[1]] = w
            cs.append(p)
    cs = np.unique(np.round(np.array(cs), 9), axis=0) + np.asarray(shift, float)
    pts = _FIB * size
    if keep is not None:
        pts = pts[keep(pts)]
    if len(pts) == 0:
        return []
    dist = np.linalg.norm(pts[:, None, :] - cs[None], axis=2)
    who = np.argmin(dist, axis=1)
    out = []
    for c in range(len(cs)):
        sel = who == c
        if not np.any(sel):
            continue
        out.append((np.asarray(centre) + R_local @ cs[c], float(dist[sel, c].max()) + pad))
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
                if patient and name in ("abdomen", "pelvis"):
                    # CONTACT_OK: spheres inscribed under the scanned front; PATIENT_BODY covers the rest
                    # (flanks/back against the mattress) from posteriorly shifted centres, so no BODY
                    # sphere reaches over the scan windows.
                    if name == "abdomen":
                        patch = _inscribed_patch(g.pos, g.size, ys=(-0.12, -0.06, 0.0, 0.06, 0.12),
                                                 zs=(-0.11, -0.04, 0.03, 0.10), r=0.085)
                    else:
                        patch = _inscribed_patch(g.pos, g.size, ys=(-0.12, -0.06, 0.0, 0.06, 0.12),
                                                 zs=(-0.03, 0.04), r=0.085)
                    for cc, r in patch:
                        lst.append((cc, r, KIND_PATIENT_CONTACT_OK))
                    pc = np.array([c for c, _ in patch]) - np.asarray(g.pos)
                    pr = np.array([r for _, r in patch])

                    def _outside_patch(pts, pc=pc, pr=pr):
                        d = np.linalg.norm(pts[:, None, :] - pc[None], axis=2) - pr[None]
                        return (d.min(axis=1) > 0.003) & (pts[:, 0] < 0.25 * g.size[0])

                    sz = np.asarray(g.size)
                    for cc, r in _ellipsoid_cover(np.asarray(g.pos), sz, max_n=3, keep=_outside_patch,
                                                  shift=(-0.6 * sz[0], 0.0, 0.0)):
                        lst.append((cc, r, kind))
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
