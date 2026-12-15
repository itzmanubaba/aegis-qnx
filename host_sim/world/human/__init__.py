"""world.human — the simulated patient and nurse (contract §1.3, §5.3).

SIMULATED PATIENT & NURSE (scripted, kinematic). Kinematic mocap bodies posed every physics step;
contacts with them are real MuJoCo contacts.

    from world.human import attach_humans, HumanAnimator, SCAN_WINDOWS, SKIN_FORCE_CURVE, Sphere
"""
from __future__ import annotations

import numpy as np

from .animator import NURSE_SCRIPTS, PATIENT_EVENTS, HumanAnimator
from .build import attach_humans, scan_window_local
from .scripts import (IV_PUMP, NURSE_DOOR, NURSE_STOP, PATIENT_ROOT, REACH_PEAK, initial_poses)
from .skin import SKIN_FORCE_CURVE, SKIN_PARAMS
from .spheres import (KIND_NAMES, KIND_PATIENT_BODY, KIND_PATIENT_CONTACT_OK, KIND_PATIENT_HEAD, KIND_STAFF,
                      Sphere)

LABEL = "SIMULATED PATIENT & NURSE (scripted, kinematic)"


def _scan_windows() -> dict:
    poses = initial_poses()["patient"]  # t = 0, mid-breath (breathing offset 0)
    out = {}
    for name in ("RUQ", "LUQ", "SUBX", "SUPRA"):
        seg, p, n, ax = scan_window_local(name)
        P, R = poses[seg]
        out[name] = {"site": f"patient_scan_{name}", "segment": f"patient_{seg}",
                     "pos_w": [round(float(v), 6) for v in P + R @ p],
                     "normal_w": [round(float(v), 6) for v in R @ n],
                     "axis_w": [round(float(v), 6) for v in R @ ax]}
    return out


def _landmarks() -> dict:
    from .body import PATIENT
    poses = initial_poses()["patient"]
    hp, hR = poses["head"]
    head_c = hp + hR @ np.asarray(PATIENT.dims["head_centre_local"])
    ap, aR = poses["abdomen"]
    abd_g = next(g for g in PATIENT.segments["abdomen"].geoms if g.name == "abdomen")
    abd_top = ap + aR @ (np.asarray(abd_g.pos) + np.array([abd_g.size[0], 0.0, 0.0]))
    return {"pelvis_hip_centre_w": [round(float(v), 4) for v in poses["pelvis"][0]],
            "head_centre_w": [round(float(v), 4) for v in head_c],
            "abdomen_skin_top_w": [round(float(v), 4) for v in abd_top],
            "patient_height_m": PATIENT.height}


SCAN_WINDOWS: dict = _scan_windows()
PATIENT_LANDMARKS: dict = _landmarks()

__all__ = [
    "attach_humans", "HumanAnimator", "SCAN_WINDOWS", "SKIN_FORCE_CURVE", "SKIN_PARAMS", "Sphere",
    "KIND_STAFF", "KIND_PATIENT_BODY", "KIND_PATIENT_HEAD", "KIND_PATIENT_CONTACT_OK", "KIND_NAMES",
    "NURSE_SCRIPTS", "PATIENT_EVENTS", "PATIENT_LANDMARKS", "LABEL", "NURSE_DOOR", "NURSE_STOP", "IV_PUMP",
    "REACH_PEAK", "PATIENT_ROOT",
]
