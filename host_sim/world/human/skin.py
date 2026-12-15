"""Contact parameters of the patient's skin and the measured force-indentation curve.

The skin is modelled with MuJoCo soft contacts (contract §1.3: "Skin uses soft solref/solimp"). The
impedance ramps from ``dmin`` at the surface to ``dmax`` at ``width`` of penetration, which gives the
stiffening, tissue-like force curve (soft at first, then bottoming out). Skin geoms carry
``priority = 1`` so their parameters win over the probe's when the two touch (MuJoCo rule: the
higher-priority geom decides solref, solimp and friction). Friction 0.4 matches the gel-covered probe
face of contract §2.3.

IMPORTANT (MuJoCo physics, not a tissue property): MuJoCo soft contacts are expressed in acceleration
units, so the equilibrium force for a given penetration scales with the effective mass of whatever
presses on the skin. ``SKIN_FORCE_CURVE`` is therefore measured with the real Kinova Gen3 arm
(Menagerie model) pressing a 0.25 kg probe-sized box on the scan windows — the configuration that
matters for the scenario — and ``tools/measure_skin.py`` also records the curve for rigid indenters
of fixed mass so the dependence is visible. All of these numbers are DESIGN VALUES, tuned so that the
target 8 N lands near 6 mm (contract §1.3), not measured on human tissue.
"""
from __future__ import annotations

# geom role -> (solref, solimp, friction). Negative solref = direct (stiffness, damping).
SKIN_PARAMS = {
    # abdomen: scanning surface; soft, stiffening toward ~25 mm (DESIGN VALUE)
    "abdomen": dict(solref=(-1500.0, -60.0), solimp=(0.05, 0.995, 0.030, 0.35, 2.0), friction=(0.4, 0.005, 0.0001)),
    # chest, pelvis (soft tissue over bone)
    "soft": dict(solref=(-2500.0, -70.0), solimp=(0.10, 0.995, 0.020, 0.40, 2.0), friction=(0.5, 0.005, 0.0001)),
    # limbs (muscle)
    "firm": dict(solref=(-4000.0, -90.0), solimp=(0.20, 0.995, 0.015, 0.40, 2.0), friction=(0.6, 0.005, 0.0001)),
}

# (indentation_m, force_n). Filled from the measurement in tools/measure_skin.py; see
# codelab/evidence/human/skin_force_curve.json for the raw run (window, arm configuration, settling).
SKIN_FORCE_CURVE: list[tuple[float, float]] = []

SKIN_CURVE_SOURCE = "codelab/evidence/human/skin_force_curve.json"
