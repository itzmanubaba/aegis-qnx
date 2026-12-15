"""Segmented human body models (patient and nurse) built from published anthropometric ratios.

Segment lengths follow the height-proportional segment table of D. A. Winter, *Biomechanics and Motor
Control of Human Movement* (4th ed., Wiley 2009), Fig. 4.1 (hip 0.530 H, knee 0.285 H, ankle 0.039 H,
shoulder 0.818 H, upper arm 0.186 H, forearm 0.146 H, hand 0.108 H, biacromial 0.259 H). Radii are
DESIGN VALUES chosen to look right; they are not measured from a person.

Every segment is one MuJoCo mocap body (kinematic, posed every physics step). The local frame of every
segment is x = anterior, y = left, z = superior in the neutral standing pose; limb segments extend along
local -z from their proximal joint, trunk/head segments along +z.

Geoms come in two roles:
  * ``collide``: group 0, real contacts with the robot (contype = conaffinity = 1).
  * ``visual``: group 1, contype = conaffinity = 0 (faces, fingers, hair, clothes overlays ...).
Patient skin geoms get soft solref/solimp (see ``skin.py``) and priority 1 so the skin decides the
contact parameters when the probe touches it.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .kin import mat_to_quat, rx, ry, rz

# geom type names (mapped to mjtGeom in build.py)
SPHERE, CAPSULE, ELLIPSOID, BOX, CYLINDER = "sphere", "capsule", "ellipsoid", "box", "cylinder"


@dataclass
class GeomDef:
    name: str
    type: str
    size: tuple
    pos: tuple = (0.0, 0.0, 0.0)
    quat: tuple = (1.0, 0.0, 0.0, 0.0)
    fromto: tuple | None = None
    material: str = "skin"
    collide: bool = False
    skin: str | None = None  # None | "abdomen" | "soft" | "firm" (see skin.SKIN_PARAMS)


@dataclass
class Segment:
    name: str
    parent: str | None
    offset: tuple  # proximal-joint position in the parent's local frame
    length: float = 0.0  # bone length along local -z (limbs) or +z (trunk); informational
    geoms: list = field(default_factory=list)
    sphere_kind: str = "BODY"  # BODY | HEAD | CONTACT_OK | STAFF (patient kinds resolved in spheres.py)

    @property
    def offset_np(self) -> np.ndarray:
        o = self.__dict__.get("_off")
        if o is None:
            o = self.__dict__["_off"] = np.asarray(self.offset, dtype=float)
        return o


@dataclass
class PersonModel:
    prefix: str
    height: float
    segments: dict  # name -> Segment, insertion order == FK order
    dims: dict


def _q(R) -> tuple:
    return tuple(float(c) for c in mat_to_quat(R))


def _limb(name, parent, offset, length, r_prox, r_dist, material, collide=True, skin=None):
    """Tapered limb: one capsule (collision) whose radius is the mean, plus a visual proximal bulge."""
    r = 0.5 * (r_prox + r_dist)
    geoms = [GeomDef(f"{name}", CAPSULE, (r,), fromto=(0, 0, -0.5 * r, 0, 0, -length + 0.5 * r),
                     material=material, collide=collide, skin=skin)]
    geoms.append(GeomDef(f"{name}_bulk", ELLIPSOID, (r_prox, r_prox * 0.95, length * 0.33),
                         pos=(0.0, 0.0, -length * 0.36), material=material))
    return Segment(name, parent, offset, length, geoms)


def _hand(side, parent, offset, H, glove: bool, mat_skin: str):
    """Palm + four fingers + thumb. Only the palm collides; fingers are visual."""
    s = 1.0 if side == "l" else -1.0
    hl = 0.108 * H
    mat = "gloves" if glove else mat_skin
    palm_h = hl * 0.48
    g = [GeomDef(f"{side}_hand", ELLIPSOID, (0.016, 0.042, palm_h * 0.55), pos=(0.0, 0.0, -palm_h * 0.55),
                 material=mat, collide=True)]
    finger_l = hl * 0.45
    for i, (dy, lf) in enumerate([(-0.027, 0.85), (-0.009, 1.0), (0.009, 0.95), (0.026, 0.78)]):
        y0 = s * dy
        z0 = -palm_h * 1.02
        z1 = z0 - finger_l * lf
        g.append(GeomDef(f"{side}_finger{i}", CAPSULE, (0.0085,), fromto=(0.004, y0, z0, 0.012, y0, z1), material=mat))
    # thumb points medially-anteriorly
    g.append(GeomDef(f"{side}_thumb", CAPSULE, (0.010,),
                     fromto=(0.012, s * 0.035, -palm_h * 0.25, 0.04, s * 0.03, -palm_h * 0.95), material=mat))
    return Segment(f"{side}_hand", parent, offset, hl, g)


def _foot(side, parent, offset, H, material):
    fl = 0.152 * H
    g = [GeomDef(f"{side}_foot", BOX, (fl * 0.5, 0.045, 0.028), pos=(fl * 0.30, 0.0, -0.035), material=material,
                 collide=True),
         GeomDef(f"{side}_heel", ELLIPSOID, (0.045, 0.042, 0.035), pos=(-0.02, 0.0, -0.035), material=material),
         GeomDef(f"{side}_toe", ELLIPSOID, (0.05, 0.047, 0.026), pos=(fl * 0.68, 0.0, -0.040), material=material)]
    return Segment(f"{side}_foot", parent, offset, fl, g)


def _head(parent, offset, H, nurse: bool, skin_mat: str, hair_mat: str):
    """Neck + skull + face details. Head local z is up, x forward (face)."""
    neck_len = 0.040 * H
    hc = np.array([0.012, 0.0, neck_len + 0.055 * H])  # head centre in the head-segment frame
    a, b, c = 0.098, 0.078, 0.113  # half depths (x), widths (y), heights (z) of the skull (DESIGN VALUE)
    g = [
        GeomDef("neck", CAPSULE, (0.052,), fromto=(0, 0, 0.0, 0.005, 0, neck_len + 0.02), material=skin_mat,
                collide=True),
        GeomDef("skull", ELLIPSOID, (a, b, c), pos=tuple(hc), material=skin_mat, collide=True),
        GeomDef("jaw", ELLIPSOID, (0.070, 0.062, 0.050), pos=tuple(hc + [0.032, 0.0, -0.060]), material=skin_mat),
        GeomDef("nose", ELLIPSOID, (0.020, 0.013, 0.026), pos=tuple(hc + [a * 0.97, 0.0, -0.012]),
                material=skin_mat),
        GeomDef("ear_l", ELLIPSOID, (0.012, 0.008, 0.028), pos=tuple(hc + [0.0, b * 0.98, -0.005]), material=skin_mat),
        GeomDef("ear_r", ELLIPSOID, (0.012, 0.008, 0.028), pos=tuple(hc + [0.0, -b * 0.98, -0.005]),
                material=skin_mat),
        GeomDef("eye_l", SPHERE, (0.0115,), pos=tuple(hc + [a * 0.86, 0.032, 0.018]), material="eye"),
        GeomDef("eye_r", SPHERE, (0.0115,), pos=tuple(hc + [a * 0.86, -0.032, 0.018]), material="eye"),
        GeomDef("brow_l", CAPSULE, (0.0045,), fromto=tuple(np.r_[hc + [a * 0.93, 0.015, 0.043], hc + [a * 0.86, 0.050, 0.040]]),
                material=hair_mat),
        GeomDef("brow_r", CAPSULE, (0.0045,), fromto=tuple(np.r_[hc + [a * 0.93, -0.015, 0.043], hc + [a * 0.86, -0.050, 0.040]]),
                material=hair_mat),
        GeomDef("lips", ELLIPSOID, (0.010, 0.024, 0.007), pos=tuple(hc + [0.093, 0.0, -0.058]), material="lips"),
    ]
    if nurse:
        # scrub cap and surgical mask (ICU nurse); the mask hides the lips
        g.append(GeomDef("cap", ELLIPSOID, (a * 1.05, b * 1.07, c * 0.72), pos=tuple(hc + [-0.008, 0.0, 0.040]),
                         material="scrub_cap"))
        g.append(GeomDef("mask", ELLIPSOID, (0.030, 0.071, 0.050), pos=tuple(hc + [0.083, 0.0, -0.047]),
                         material="mask"))
        g.append(GeomDef("mask_strap_l", CAPSULE, (0.003,), fromto=tuple(np.r_[hc + [0.07, 0.07, -0.02], hc + [-0.02, b * 1.0, 0.0]]),
                         material="mask"))
        g.append(GeomDef("mask_strap_r", CAPSULE, (0.003,), fromto=tuple(np.r_[hc + [0.07, -0.07, -0.02], hc + [-0.02, -b * 1.0, 0.0]]),
                         material="mask"))
    else:
        g.append(GeomDef("hair", ELLIPSOID, (a * 1.03, b * 1.05, c * 0.80), pos=tuple(hc + [-0.018, 0.0, 0.030]),
                         material=hair_mat))
        # nasal oxygen cannula (ICU patient detail)
        g.append(GeomDef("cannula_l", CAPSULE, (0.0028,), fromto=tuple(np.r_[hc + [a * 1.02, 0.008, -0.03], hc + [0.02, b * 1.02, -0.035]]),
                         material="tubing"))
        g.append(GeomDef("cannula_r", CAPSULE, (0.0028,), fromto=tuple(np.r_[hc + [a * 1.02, -0.008, -0.03], hc + [0.02, -b * 1.02, -0.035]]),
                         material="tubing"))
    seg = Segment("head", parent, offset, neck_len, g, sphere_kind="HEAD")
    return seg, hc


def make_person(kind: str) -> PersonModel:
    """Build the segment table for ``kind`` in {"patient", "nurse"}."""
    if kind == "patient":
        H, prefix, build = 1.85, "patient", 1.06
        skin, top, legs, shoes = "skin_patient", "gown", "blanket", "skin_patient"
        hair = "hair_patient"
    elif kind == "nurse":
        H, prefix, build = 1.68, "nurse", 0.95
        skin, top, legs, shoes = "skin_nurse", "scrubs", "scrubs", "shoes"
        hair = "hair_nurse"
    else:
        raise ValueError(f"unknown human kind {kind!r}")

    seg: dict[str, Segment] = {}
    d = {
        "H": H,
        "hip_h": 0.530 * H,
        "hip_half_w": 0.052 * H,
        "lumbar_up": 0.062 * H,
        "abd_len": 0.100 * H,
        "chest_len": 0.128 * H,
        "shoulder_half_w": 0.1295 * H * 0.86,  # joint centres sit ~14 % inside the acromia
        "thigh": 0.245 * H,
        "shank": 0.246 * H,
        "upper_arm": 0.186 * H,
        "forearm": 0.146 * H,
        "hand": 0.108 * H,
        "ankle_h": 0.039 * H,
    }
    f = build
    # trunk -------------------------------------------------------------------------------
    pel_g = [GeomDef("pelvis", ELLIPSOID, (0.105 * f, 0.170 * f, 0.105 * f), pos=(0.0, 0.0, 0.045), material=legs,
                     collide=True, skin="soft"),
             GeomDef("buttocks", ELLIPSOID, (0.08 * f, 0.150 * f, 0.09), pos=(-0.045, 0.0, 0.0), material=legs)]
    seg["pelvis"] = Segment("pelvis", None, (0.0, 0.0, 0.0), 0.0, pel_g)
    abd_g = [GeomDef("abdomen", ELLIPSOID, (0.105 * f, 0.150 * f, 0.160), pos=(0.0, 0.0, 0.080), material=skin
                     if kind == "patient" else top, collide=True, skin="abdomen" if kind == "patient" else None)]
    seg["abdomen"] = Segment("abdomen", "pelvis", (0.0, 0.0, d["lumbar_up"]), d["abd_len"], abd_g)
    chest_g = [GeomDef("chest", ELLIPSOID, (0.112 * f, 0.165 * f, 0.170), pos=(-0.005, 0.0, 0.125), material=top,
                       collide=True, skin="soft"),
               GeomDef("shoulder_yoke", CAPSULE, (0.055 * f,),
                       fromto=(-0.01, -d["shoulder_half_w"] * 0.95, 0.205, -0.01, d["shoulder_half_w"] * 0.95, 0.205),
                       material=top)]
    if kind == "patient":
        # Gown covers the chest; abdomen is exposed for the scan. Three ECG electrodes (ICU monitoring).
        for i, (yy, zz) in enumerate([(-0.085, 0.215), (0.085, 0.215), (0.090, 0.03)]):
            chest_g.append(GeomDef(f"ecg{i}", CYLINDER, (0.012, 0.002), pos=(0.112 * f * 0.93, yy, zz),
                                   quat=_q(ry(math.pi / 2)), material="electrode"))
        chest_g.append(GeomDef("gown_hem", CAPSULE, (0.010,), fromto=(0.095 * f, -0.14 * f, 0.005, 0.095 * f, 0.14 * f, 0.005),
                               material=top))
    else:
        chest_g.append(GeomDef("v_neck", ELLIPSOID, (0.02, 0.05, 0.045), pos=(0.106 * f, 0.0, 0.215), material=skin))
        chest_g.append(GeomDef("badge", BOX, (0.003, 0.022, 0.032), pos=(0.112 * f * 0.98, 0.075, 0.16), material="badge"))
        chest_g.append(GeomDef("pocket_pen", CAPSULE, (0.004,), fromto=(0.106, 0.085, 0.10, 0.106, 0.085, 0.15),
                               material="pen"))
    seg["chest"] = Segment("chest", "abdomen", (0.0, 0.0, d["abd_len"]), d["chest_len"], chest_g)
    head, hc = _head("chest", (-0.01, 0.0, d["chest_len"] + 0.020 * H), H, kind == "nurse", skin, hair)
    seg["head"] = head
    d["head_centre_local"] = tuple(float(c) for c in hc)

    # arms --------------------------------------------------------------------------------
    sh_z = d["chest_len"] + 0.045 * H * 0.5
    for side, s in (("r", -1.0), ("l", 1.0)):
        sleeve = top if kind == "nurse" else skin
        ua = _limb(f"{side}_upper_arm", "chest", (0.0, s * d["shoulder_half_w"], sh_z * 0.86), d["upper_arm"],
                   0.050 * f, 0.040 * f, skin, skin="firm" if kind == "patient" else None)
        # short scrub sleeve over the upper half of the arm
        ua.geoms.append(GeomDef(f"{side}_sleeve", CAPSULE, (0.050 * f,), fromto=(0, 0, -0.01, 0, 0, -d["upper_arm"] * 0.45),
                                material=sleeve if kind == "nurse" else top))
        seg[ua.name] = ua
        fa = _limb(f"{side}_forearm", ua.name, (0.0, 0.0, -d["upper_arm"]), d["forearm"], 0.040 * f, 0.029 * f, skin,
                   skin="firm" if kind == "patient" else None)
        if kind == "patient" and side == "l":
            fa.geoms.append(GeomDef("id_band", CYLINDER, (0.033, 0.009), pos=(0, 0, -d["forearm"] * 0.93), material="id_band"))
        if kind == "patient" and side == "r":
            fa.geoms.append(GeomDef("iv_dressing", BOX, (0.006, 0.018, 0.024), pos=(0.030, 0.0, -d["forearm"] * 0.75),
                                    material="dressing"))
        if kind == "nurse" and side == "l":
            fa.geoms.append(GeomDef("watch", CYLINDER, (0.033, 0.010), pos=(0, 0, -d["forearm"] * 0.90), material="watch"))
        seg[fa.name] = fa
        seg[f"{side}_hand"] = _hand(side, fa.name, (0.0, 0.0, -d["forearm"]), H, glove=(kind == "nurse"), mat_skin=skin)

    # legs --------------------------------------------------------------------------------
    for side, s in (("r", -1.0), ("l", 1.0)):
        th = _limb(f"{side}_thigh", "pelvis", (0.0, s * d["hip_half_w"], 0.0), d["thigh"], 0.080 * f, 0.055 * f, legs,
                   skin="firm" if kind == "patient" else None)
        seg[th.name] = th
        sh = _limb(f"{side}_shin", th.name, (0.0, 0.0, -d["thigh"]), d["shank"], 0.055 * f, 0.040 * f, legs,
                   skin="firm" if kind == "patient" else None)
        sh.geoms.append(GeomDef(f"{side}_calf", ELLIPSOID, (0.050 * f, 0.047 * f, d["shank"] * 0.25),
                                pos=(-0.012, 0.0, -d["shank"] * 0.33), material=legs))
        seg[sh.name] = sh
        seg[f"{side}_foot"] = _foot(side, sh.name, (0.0, 0.0, -d["shank"]), H, shoes)

    if kind == "patient":
        # blanket draped over the legs and pelvis (visual only; the legs themselves collide)
        seg["pelvis"].geoms.append(GeomDef("blanket_hip", ELLIPSOID, (0.125 * f, 0.215 * f, 0.13), pos=(0.0, 0.0, -0.02),
                                           material="blanket"))
        for side, s in (("r", -1.0), ("l", 1.0)):
            seg[f"{side}_thigh"].geoms.append(GeomDef(f"{side}_blanket_thigh", ELLIPSOID, (0.10, 0.12, d["thigh"] * 0.55),
                                                      pos=(0.01, -s * 0.03, -d["thigh"] * 0.5), material="blanket"))
            seg[f"{side}_shin"].geoms.append(GeomDef(f"{side}_blanket_shin", ELLIPSOID, (0.075, 0.105, d["shank"] * 0.56),
                                                     pos=(0.015, -s * 0.025, -d["shank"] * 0.5), material="blanket"))
            seg[f"{side}_foot"].geoms.append(GeomDef(f"{side}_blanket_foot", ELLIPSOID, (0.13, 0.08, 0.075),
                                                     pos=(0.09, -s * 0.01, -0.01), material="blanket"))
    if kind == "nurse":
        # stethoscope around the neck
        seg["chest"].geoms.append(GeomDef("stetho_l", CAPSULE, (0.005,), fromto=(0.06, 0.07, 0.24, 0.105, 0.05, 0.08),
                                          material="tubing_dark"))
        seg["chest"].geoms.append(GeomDef("stetho_r", CAPSULE, (0.005,), fromto=(0.06, -0.07, 0.24, 0.105, -0.05, 0.10),
                                          material="tubing_dark"))
        seg["chest"].geoms.append(GeomDef("stetho_bell", CYLINDER, (0.018, 0.006), pos=(0.11, -0.05, 0.085),
                                          quat=_q(ry(math.pi / 2)), material="watch"))
        # trousers: a little flare at the ankle
        for side in ("r", "l"):
            seg[f"{side}_shin"].geoms.append(GeomDef(f"{side}_cuff", CYLINDER, (0.058, 0.03), pos=(0, 0, -d["shank"] + 0.05),
                                                     material="scrubs"))
    return PersonModel(prefix=prefix, height=H, segments=seg, dims=d)


# ---------------------------------------------------------------------------------------------------
# Materials (names are prefixed with ``human_mat_`` in the model). DESIGN VALUES for appearance only.
MATERIALS = {
    "skin_patient": dict(rgba=(0.80, 0.62, 0.52, 1.0), specular=0.25, shininess=0.35, reflectance=0.0),
    "skin_nurse": dict(rgba=(0.55, 0.38, 0.28, 1.0), specular=0.25, shininess=0.35, reflectance=0.0),
    "gown": dict(rgba=(0.78, 0.86, 0.93, 1.0), specular=0.1, shininess=0.1, reflectance=0.0, texture="gown"),
    "blanket": dict(rgba=(0.93, 0.92, 0.88, 1.0), specular=0.05, shininess=0.05, reflectance=0.0, texture="blanket"),
    "scrubs": dict(rgba=(0.10, 0.42, 0.48, 1.0), specular=0.15, shininess=0.15, reflectance=0.0),
    "scrub_cap": dict(rgba=(0.12, 0.30, 0.55, 1.0), specular=0.1, shininess=0.1, reflectance=0.0, texture="cap"),
    "mask": dict(rgba=(0.62, 0.80, 0.92, 1.0), specular=0.05, shininess=0.05, reflectance=0.0),
    "gloves": dict(rgba=(0.35, 0.45, 0.90, 1.0), specular=0.6, shininess=0.7, reflectance=0.02),
    "shoes": dict(rgba=(0.92, 0.93, 0.95, 1.0), specular=0.4, shininess=0.5, reflectance=0.02),
    "hair_patient": dict(rgba=(0.30, 0.22, 0.15, 1.0), specular=0.3, shininess=0.4, reflectance=0.0),
    "hair_nurse": dict(rgba=(0.08, 0.06, 0.05, 1.0), specular=0.3, shininess=0.4, reflectance=0.0),
    "eye": dict(rgba=(0.12, 0.10, 0.09, 1.0), specular=0.9, shininess=0.9, reflectance=0.05),
    "lips": dict(rgba=(0.66, 0.40, 0.38, 1.0), specular=0.3, shininess=0.4, reflectance=0.0),
    "electrode": dict(rgba=(0.95, 0.95, 0.95, 1.0), specular=0.2, shininess=0.2, reflectance=0.0),
    "tubing": dict(rgba=(0.75, 0.88, 0.85, 0.85), specular=0.8, shininess=0.8, reflectance=0.05),
    "tubing_dark": dict(rgba=(0.12, 0.12, 0.14, 1.0), specular=0.5, shininess=0.6, reflectance=0.02),
    "badge": dict(rgba=(0.95, 0.95, 0.97, 1.0), specular=0.6, shininess=0.7, reflectance=0.05),
    "pen": dict(rgba=(0.10, 0.10, 0.60, 1.0), specular=0.6, shininess=0.6, reflectance=0.02),
    "watch": dict(rgba=(0.25, 0.25, 0.28, 1.0), specular=0.8, shininess=0.9, reflectance=0.1),
    "id_band": dict(rgba=(0.95, 0.95, 0.90, 1.0), specular=0.3, shininess=0.3, reflectance=0.0),
    "dressing": dict(rgba=(0.97, 0.97, 0.97, 1.0), specular=0.2, shininess=0.2, reflectance=0.0),
}

# 2-D procedural textures (MuJoCo builtin, no external files)
TEXTURES = {
    "gown": dict(builtin="checker", rgb1=(0.76, 0.85, 0.93), rgb2=(0.68, 0.78, 0.90), width=64, height=64, repeat=(12, 12)),
    "blanket": dict(builtin="checker", rgb1=(0.94, 0.93, 0.89), rgb2=(0.90, 0.89, 0.85), width=64, height=64, repeat=(20, 20)),
    "cap": dict(builtin="checker", rgb1=(0.12, 0.30, 0.55), rgb2=(0.85, 0.85, 0.90), width=32, height=32, repeat=(10, 10)),
}

PATIENT = make_person("patient")
NURSE = make_person("nurse")
PEOPLE = {"patient": PATIENT, "nurse": NURSE}
HUMAN_IDS = {"patient": 1, "nurse": 2}
