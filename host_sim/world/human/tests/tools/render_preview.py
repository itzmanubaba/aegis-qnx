"""Render preview frames of the humans in the human-stream testbed (EGL, GPU 1).

The bed, cart, IV pole and room are TEST DOUBLES (contract §10.3); the robot is the unmodified
Menagerie Gen3 IK-posed on the RUQ window. These frames show the human stream's own output only;
the real scene is the scene stream's.

    cd host_sim && MUJOCO_GL=egl MUJOCO_EGL_DEVICE_ID=1 python -m world.human.tests.tools.render_preview \\
        --out ../codelab/evidence/human/renders
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path

os.environ.setdefault("MUJOCO_GL", "egl")
os.environ.setdefault("MUJOCO_EGL_DEVICE_ID", "1")

import mujoco  # noqa: E402
import numpy as np  # noqa: E402

from world.human import SCAN_WINDOWS, HumanAnimator  # noqa: E402
from world.human.tests.tools.testbed import build_testbed, ik_probe  # noqa: E402

SHOTS = [  # (script, t, camera, label)
    ("iv_reach", 2.6, "tb_side", "walk-in"),
    ("iv_reach", 4.9, "tb_hero", "step-in"),
    ("iv_reach", 6.5, "tb_hero", "reach-peak"),
    ("iv_reach", 6.5, "tb_head", "reach-peak-head-end"),
    ("handover", 4.6, "tb_hero", "handover"),
    ("arm_lift", 1.6, "close", "patient-arm-lift"),
]


def main(argv=None):
    from PIL import Image

    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    s, m = build_testbed(with_robot=True)
    d = mujoco.MjData(m)
    w = SCAN_WINDOWS["RUQ"]
    ik_probe(m, d, w["pos_w"], w["normal_w"], standoff=0.02)
    r = mujoco.Renderer(m, 720, 1280)
    close = mujoco.MjvCamera()
    close.lookat[:] = [-0.25, 0.0, 0.85]
    close.distance, close.azimuth, close.elevation = 1.5, -70.0, -35.0
    for script, t, cam, label in SHOTS:
        a = HumanAnimator(m, seed=0)
        if script == "arm_lift":
            a.trigger("arm_lift", 1.0)
        else:
            a.start(script, 0.0)
        a.apply(t, d)
        mujoco.mj_forward(m, d)
        r.update_scene(d, camera=close if cam == "close" else cam)
        img = r.render()
        fn = out / f"{label}_{script}_t{t:.1f}.png"
        Image.fromarray(img).save(fn)
        print(fn)


if __name__ == "__main__":
    main()
