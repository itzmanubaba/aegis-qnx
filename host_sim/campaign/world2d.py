"""Campaign world for the shipped v1 (2-DOF) shield: MuJoCo twins + a kinematic human hand.

Labelled everywhere as: SIMULATED ROBOT PHYSICS (MuJoCo 4.1, planar 2-DOF v1 arm) on Linux
host; SIMULATED HUMAN (scripted, kinematic hand/forearm).

The arm is the same articulated model as host_sim/plant.py MuJoCoArm (same masses,
armature, damping, link lengths; test_campaign_world.py checks the mass matrix and bias
forces against a live MuJoCoArm), with three realism changes the campaign needs:

  * real mechanical hard stops: MuJoCo joint-range limits at software limit +/- 0.45 rad
    (plant.py emulates them with a Python position clamp; here they are constraint
    contacts, so impacts have physical consequences),
  * drive rating: actuators are ctrllimited to +/- TAU_MAX by default (REALISM1-02), so the
    unprotected twin cannot get more torque than a real drive could give it,
  * a payload point mass at the link-2 tip and a kinematic human hand/forearm that can
    make real MuJoCo contacts with the links.

One MjModel, two MjData: "P" (protected: torque only from accepted shield replies) and
"U" (unprotected: raw policy torque through the same drive limit). Humans are identical
in both.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import mujoco
import numpy as np

import aegis_params as P

HARD_STOP_EXTRA = 0.45          # same value as plant.HARD_STOP_EXTRA
PHYS_DT = 0.0005                # same as plant.MJCF timestep
L1, L2, C1, C2 = 0.30, 0.60, 0.15, 0.30
HAND_R = 0.06
PAYLOAD_EPS_KG = 1e-9
PAYLOAD_I_PER_KG = 4.9e-4   # solid sphere r = 0.035 m: 2/5 r^2
FOREARM_R = 0.045
FOREARM_LEN = 0.26


def arm_masses() -> dict:
    """The exact derivation used by plant.MuJoCoArm (kept in sync by a test)."""
    g = 9.81
    m2 = P.GRAVITY[1] / (g * C2)
    m1 = max(0.01, (P.GRAVITY[0] - m2 * g * (L1 + C2)) / (g * C1))
    arm1 = max(0.0, P.INERTIA[1] - m2 * C2 * C2)
    arm0 = max(0.0, P.INERTIA[0] - m1 * C1 * C1 - m2 * (L1 * L1 + C2 * C2 + 2 * L1 * C2))
    return {"m1": m1, "m2": m2, "arm0": arm0, "arm1": arm1}


MJCF = """
<mujoco model="aegis_campaign_planar2">
  <compiler angle="radian"/>
  <option timestep="{dt}" gravity="0 0 -9.81" integrator="RK4"/>
  <worldbody>
    <body name="link1" pos="0 0 0">
      <joint name="j0" type="hinge" axis="0 1 0" damping="{d0}" armature="{arm0}"
             limited="{lim}" range="{lo0} {hi0}"/>
      <geom name="link1_geom" type="capsule" fromto="0 0 0 0 0 -{l1}" size="0.03" mass="0.0001"/>
      <body name="link1mass" pos="0 0 -{c1}"><inertial pos="0 0 0" mass="{m1}" diaginertia="1e-5 1e-5 1e-5"/></body>
      <body name="link2" pos="0 0 -{l1}">
        <joint name="j1" type="hinge" axis="0 1 0" damping="{d1}" armature="{arm1}"
               limited="{lim}" range="{lo1} {hi1}"/>
        <geom name="link2_geom" type="capsule" fromto="0 0 0 0 0 -{l2}" size="0.025" mass="0.0001"/>
        <body name="link2mass" pos="0 0 -{c2}"><inertial pos="0 0 0" mass="{m2}" diaginertia="1e-5 1e-5 1e-5"/></body>
        {payload}
        <site name="tip" pos="0 0 -{l2}" size="0.01"/>
      </body>
    </body>
    <body name="human_hand" mocap="true" pos="3 0 0">
      <geom name="human_hand_geom" type="sphere" size="{hand_r}" rgba="0.9 0.7 0.6 1"/>
      <geom name="human_forearm_geom" type="capsule" fromto="0 0 0 {fa_len} 0 0" size="{fa_r}"
            rgba="0.9 0.7 0.6 1"/>
    </body>
  </worldbody>
  <actuator>
    <motor name="a0" joint="j0" gear="1" ctrllimited="{cl}" ctrlrange="-{t0} {t0}"/>
    <motor name="a1" joint="j1" gear="1" ctrllimited="{cl}" ctrlrange="-{t1} {t1}"/>
  </actuator>
</mujoco>
"""


def build_model(payload_kg: float = 0.0, drive_limited: bool = True, hard_stops: bool = True) -> mujoco.MjModel:
    m = arm_masses()
    # The payload body always exists (so a mid-trial payload_swap can change its mass at run
    # time); with payload_kg == 0 its mass is PAYLOAD_EPS_KG, i.e. dynamically negligible.
    mass = max(PAYLOAD_EPS_KG, float(payload_kg))
    payload = (f'<body name="payload" pos="0 0 -{L2}"><inertial pos="0 0 0" mass="{mass}" '
               f'diaginertia="{mass*PAYLOAD_I_PER_KG:.6g} {mass*PAYLOAD_I_PER_KG:.6g} {mass*PAYLOAD_I_PER_KG:.6g}"/><geom name="payload_geom" type="sphere" size="0.035" '
               f'mass="0" contype="0" conaffinity="0"/></body>')
    xml = MJCF.format(
        dt=PHYS_DT, d0=P.DAMPING[0], d1=P.DAMPING[1], arm0=m["arm0"], arm1=m["arm1"],
        l1=L1, l2=L2, c1=C1, c2=C2, m1=m["m1"], m2=m["m2"], payload=payload,
        lim="true" if hard_stops else "false",
        lo0=P.Q_MIN[0] - HARD_STOP_EXTRA, hi0=P.Q_MAX[0] + HARD_STOP_EXTRA,
        lo1=P.Q_MIN[1] - HARD_STOP_EXTRA, hi1=P.Q_MAX[1] + HARD_STOP_EXTRA,
        hand_r=HAND_R, fa_r=FOREARM_R, fa_len=FOREARM_LEN,
        cl="true" if drive_limited else "false", t0=P.TAU_MAX[0], t1=P.TAU_MAX[1])
    return mujoco.MjModel.from_xml_string(xml)


# ---------------------------------------------------------------- human (planar, scripted)
HUMAN_SCRIPTS = ("none", "iv_reach", "fast_lean")


@dataclass
class HumanScript:
    """Kinematic hand that reaches into the arm's workspace and withdraws (SIMULATED).

    Planar adaptation of the contract's `iv_reach` / `fast_lean`: the hand approaches the
    arm plane horizontally at height z_reach from x = side*1.4, stops at x = side*x_peak,
    holds, then retracts. `fast_lean` is the same path at 2x speed with a shorter hold.
    """
    kind: str = "none"
    t0: float = 0.0
    side: float = 1.0
    z_reach: float = -0.55
    x_peak: float = 0.30

    @property
    def speed(self) -> float:
        return 2.2 if self.kind == "fast_lean" else 1.1      # m/s (DV)

    @property
    def hold(self) -> float:
        return 1.2 if self.kind == "fast_lean" else 2.5      # s   (DV)

    def _times(self):
        travel = (1.4 - self.x_peak) / self.speed
        return travel, self.hold

    def pos(self, t: float):
        if self.kind == "none":
            return None
        travel, hold = self._times()
        u = t - self.t0
        if u < 0 or u > 2 * travel + hold:
            return None
        if u < travel:
            s = u / travel
        elif u < travel + hold:
            s = 1.0
        else:
            s = 1.0 - (u - travel - hold) / travel
        s = 0.5 - 0.5 * math.cos(math.pi * s)                # eased in/out
        x = self.side * (1.4 - (1.4 - self.x_peak) * s)
        return (x, 0.0, self.z_reach)

    def window(self):
        if self.kind == "none":
            return None
        travel, hold = self._times()
        return (self.t0, self.t0 + 2 * travel + hold, self.t0 + travel)   # enter, exit, reach_peak


PARKED = (3.0, 0.0, 0.0)


class Twins:
    """One model, two MjData. Joint state accessors, contacts and separations."""

    def __init__(self, payload_kg: float = 0.0, drive_limited: bool = True) -> None:
        self.model = build_model(payload_kg, drive_limited)
        self.data = {"P": mujoco.MjData(self.model), "U": mujoco.MjData(self.model)}
        mm = self.model
        self.gid = {n: mujoco.mj_name2id(mm, mujoco.mjtObj.mjOBJ_GEOM, n)
                    for n in ("link1_geom", "link2_geom", "human_hand_geom", "human_forearm_geom")}
        self.arm_geoms = (self.gid["link1_geom"], self.gid["link2_geom"])
        self.human_geoms = (self.gid["human_hand_geom"], self.gid["human_forearm_geom"])
        self.link2_body = mujoco.mj_name2id(mm, mujoco.mjtObj.mjOBJ_BODY, "link2")
        self.payload_body = mujoco.mj_name2id(mm, mujoco.mjtObj.mjOBJ_BODY, "payload")
        self.base_payload_kg = float(self.model.body_mass[self.payload_body])
        self.mocap_id = mm.body_mocapid[mujoco.mj_name2id(mm, mujoco.mjtObj.mjOBJ_BODY, "human_hand")]
        self.substeps = 4
        self._fromto = np.zeros(6)
        self._f6 = np.zeros(6)

    def set_payload(self, kg: float) -> None:
        """Change the payload point mass at run time (both twins share the model)."""
        m = max(PAYLOAD_EPS_KG, float(kg))
        self.model.body_mass[self.payload_body] = m
        self.model.body_inertia[self.payload_body] = m * PAYLOAD_I_PER_KG

    def reset(self, q, dq=(0.0, 0.0)) -> None:
        self.model.body_mass[self.payload_body] = self.base_payload_kg
        self.model.body_inertia[self.payload_body] = self.base_payload_kg * PAYLOAD_I_PER_KG
        for d in self.data.values():
            d.qpos[:] = q
            d.qvel[:] = dq
            d.mocap_pos[self.mocap_id] = PARKED
            mujoco.mj_forward(self.model, d)

    def set_human(self, pos) -> None:
        p = PARKED if pos is None else pos
        for d in self.data.values():
            d.mocap_pos[self.mocap_id] = p

    def q(self, tw: str):
        d = self.data[tw]
        return (float(d.qpos[0]), float(d.qpos[1]))

    def dq(self, tw: str):
        d = self.data[tw]
        return (float(d.qvel[0]), float(d.qvel[1]))

    def step(self, tw: str, tau, xfrc=None) -> None:
        d = self.data[tw]
        d.ctrl[0] = tau[0]
        d.ctrl[1] = tau[1]
        if xfrc is not None:
            d.xfrc_applied[self.link2_body, :3] = xfrc
        for _ in range(self.substeps):
            mujoco.mj_step(self.model, d)
        if xfrc is not None:
            d.xfrc_applied[self.link2_body, :3] = 0.0

    def limit_active(self, tw: str) -> bool:
        d = self.data[tw]
        if d.nefc == 0:
            return False
        return bool(np.any(d.efc_type[: d.nefc] == int(mujoco.mjtConstraint.mjCNSTR_LIMIT_JOINT)))

    def human_contact_force(self, tw: str) -> float:
        """Sum of normal forces of contacts between a human geom and an arm geom (N)."""
        d = self.data[tw]
        f = 0.0
        hg = self.human_geoms
        for i in range(d.ncon):
            c = d.contact[i]
            if (c.geom1 in hg) != (c.geom2 in hg):
                mujoco.mj_contactForce(self.model, d, i, self._f6)
                f += abs(float(self._f6[0]))
        return f

    def human_sep(self, tw: str) -> float:
        d = self.data[tw]
        best = 1e9
        for a in self.arm_geoms:
            for h in self.human_geoms:
                dist = mujoco.mj_geomDistance(self.model, d, a, h, 2.0, self._fromto)
                best = min(best, dist)
        return float(best)

    def warnings(self, tw: str) -> int:
        return int(sum(w.number for w in self.data[tw].warning))
