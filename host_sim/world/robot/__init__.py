"""world.robot -- robot models, analytic kinematics/dynamics and C code generation (contract v2 §2, §5.1).

    from world.robot import load_robot, RobotSpec, Kin, codegen
    spec = load_robot("gen3")          # or "planar2"
    kin = Kin(spec, payload_kg=0.0)

Everything here is SIMULATION: the MJCF is the MuJoCo Menagerie Kinova Gen3 model (BSD-3-Clause,
Copyright (c) 2018, Kinova inc.) converted to torque actuation, plus project-authored tool/sensors.
"""
from world.robot.spec import ROBOTS, RobotSpec, load_robot, set_payload  # noqa: F401
from world.robot.kin import Kin  # noqa: F401
# `codegen` is a submodule: `from world.robot import codegen` imports it on demand (keeps
# `python -m world.robot.codegen` free of the double-import warning).

__all__ = ["ROBOTS", "RobotSpec", "load_robot", "set_payload", "Kin", "codegen"]
