"""Shared helpers for world.robot tests (not a fixture module of any other stream)."""
from __future__ import annotations

import sys
from pathlib import Path

HOST_SIM = Path(__file__).resolve().parents[3]
REPO = HOST_SIM.parent
if str(HOST_SIM) not in sys.path:
    sys.path.insert(0, str(HOST_SIM))

# Contract v2 §1.2 mount (owned by scene); used to test attach + frames.
MOUNT_POS = [0.15, -0.66, 0.74]
MOUNT_QUAT = [0.70710678, 0.0, 0.0, 0.70710678]


def composed(robot: str = "gen3"):
    """Minimal parent spec (floor + robot_mount site) with the robot attached; returns (spec, model)."""
    import warnings

    import mujoco

    from world.robot import load_robot

    spec = load_robot(robot)
    p = mujoco.MjSpec()
    p.option.timestep = 0.001
    p.option.integrator = mujoco.mjtIntegrator.mjINT_IMPLICITFAST
    pos = MOUNT_POS if robot == "gen3" else spec.params["base_in_world"]["pos"]
    quat = MOUNT_QUAT if robot == "gen3" else spec.params["base_in_world"]["quat"]
    p.worldbody.add_site(name="robot_mount", pos=pos, quat=quat)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        spec.attach(p)
        return spec, p.compile()
