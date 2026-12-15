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
    # abdomen: scanning surface. Tuned with tools/measure_skin.py (Gen3 + probe on RUQ) so that 8 N lands
    # near 6 mm with a stiffening curve (~2 mm at 2 N, ~10 mm at 20 N). DESIGN VALUE.
    "abdomen": dict(solref=(-600.0, -40.0), solimp=(0.18, 0.95, 0.050, 0.5, 2.0), friction=(0.4, 0.005, 0.0001)),
    # pelvis front (SUPRA window), chest: soft tissue over bone, a little stiffer. DESIGN VALUE.
    "soft": dict(solref=(-1000.0, -45.0), solimp=(0.22, 0.95, 0.040, 0.5, 2.0), friction=(0.5, 0.005, 0.0001)),
    # limbs (muscle). DESIGN VALUE.
    "firm": dict(solref=(-2500.0, -70.0), solimp=(0.30, 0.95, 0.030, 0.5, 2.0), friction=(0.6, 0.005, 0.0001)),
}

# (indentation_m, force_n). Filled from the measurement in tools/measure_skin.py; see
# codelab/evidence/human/skin_force_curve.json for the raw run (window, arm configuration, settling).
# Generated from the 2026-12-15T12:43:36Z run (git 4ca44ef), configuration A, window RUQ, all points settled.
SKIN_FORCE_CURVE: list[tuple[float, float]] = [
    (0.001, 0.977),
    (0.00197, 1.957),
    (0.00368, 3.92),
    (0.00506, 5.882),
    (0.00619, 7.845),
    (0.00791, 11.774),
    (0.0092, 15.728),
    (0.01024, 19.739),
]

SKIN_CURVE_SOURCE = "codelab/evidence/human/skin_force_curve.json"
