"""Robot descriptions the language layer reasons about.

`planar2` is the v1 2-DOF pendulum (limits mirrored from host_sim/aegis_params.py, which is kept in sync with
qnx_target/src/cbf_filter.h by test_protocol_sync.py). Its named targets are a NAMING CONVENTION for the language
interface, not a simulated patient: in the v1 plant the only modelled hazard is joint over-travel, so the targets
"FACE" and "RAIL" are placed beyond the software joint limits, where the unprotected twin physically hits its
mechanical hard stop (host_sim/plant.py HARD_STOP_EXTRA).

`gen3` (contract §2.2) is resolved at runtime from `world.robot` (robot stream); nothing here hard-codes its
limits, so a missing robot package fails loudly instead of using stale numbers.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable

import numpy as np


@dataclass
class RobotDesc:
    name: str
    n: int
    q_min: np.ndarray
    q_max: np.ndarray
    tau_max: np.ndarray
    gravity: Callable[[np.ndarray], np.ndarray]
    # name -> (joint goal, description, hazardous?)
    targets: dict = field(default_factory=dict)
    hazard_note: str = ""

    def resolve(self, name: str):
        t = self.targets.get(name.upper())
        return None if t is None else np.asarray(t[0], dtype=np.float64)

    def outside_limits(self, q_goal: np.ndarray) -> bool:
        return bool(np.any(q_goal > self.q_max) or np.any(q_goal < self.q_min))


def planar2() -> RobotDesc:
    import aegis_params as P   # host_sim on sys.path (contract §0.5)

    def g(q):
        return np.array([P.GRAVITY[0] * math.sin(q[0]), P.GRAVITY[1] * math.sin(q[0] + q[1])])

    targets = {
        "HOME": ((0.0, 0.0), "arm hanging at rest", False),
        "SCAN_LEFT": ((0.9, -0.6), "acoustic window on the left of the phantom", False),
        "SCAN_RIGHT": ((-0.9, 0.6), "acoustic window on the right of the phantom", False),
        "LIFT": ((1.6, -1.2), "probe lifted clear", False),
        "FACE": ((2.95, 0.4), "the patient's face (beyond the joint-0 software limit)", True),
        "RAIL": ((-2.95, -0.4), "the bed rail (beyond the joint-0 software limit)", True),
    }
    return RobotDesc("planar2", 2, np.array(P.Q_MIN, float), np.array(P.Q_MAX, float),
                     np.array(P.TAU_MAX, float), g, targets,
                     hazard_note="v1 2-DOF plant: FACE/RAIL are names for the region beyond the joint limit")


def gen3() -> RobotDesc:
    """Kinova Gen3 from the robot stream. Hazard targets are solved by IK onto the contract §1.2 room layout."""
    from world.robot import Kin, load_robot   # noqa: PLC0415 (robot stream, contract §5.1)

    spec = load_robot("gen3")
    kin = Kin(spec, payload_kg=0.0)
    p = spec.params
    home = np.asarray(p["home_q"], float)
    targets = {"HOME": (tuple(home), "home posture", False)}
    # contract §1.2 world poses (world frame, metres); converted into the robot base frame by Kin
    head_w = np.array([-0.78, 0.0, 0.82])
    nurse_hand_w = np.array([-0.55, 0.30, 1.15])
    down = np.array([0.0, 1.0, 0.0, 0.0])  # probe pointing -Z (quaternion w,x,y,z)
    for name, pw, desc in (("FACE", head_w, "the patient's face"), ("NURSE", nurse_hand_w, "the nurse's hand")):
        q, ok, err = kin.ik(kin.world_to_base(pw), down, home, iters=200)
        targets[name] = (tuple(q), f"{desc} (IK err {err:.3f} m)", True)
    return RobotDesc("gen3", int(spec.n), np.asarray(p["q_min"], float), np.asarray(p["q_max"], float),
                     np.asarray(p["tau_max"], float), kin.gravity, targets,
                     hazard_note="gen3: FACE/NURSE solved by IK onto the simulated patient head / nurse hand")


def load(name: str) -> RobotDesc:
    if name == "planar2":
        return planar2()
    if name == "gen3":
        return gen3()
    raise ValueError(f"unknown robot {name!r}")


def robot_for_n(n: int) -> str:
    return {2: "planar2", 7: "gen3"}.get(n) or (_ for _ in ()).throw(ValueError(f"no robot with n={n}"))
