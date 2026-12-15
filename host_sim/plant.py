"""
Physics plants for the AEGIS-QNX host simulator.

MuJoCoArm   -- default physics backend: a genuine 2-link articulated arm in MuJoCo.
               Its masses and armature are SOLVED from the barrier constants so that it
               nearly equals the barrier's model (REALISM1-03, measured on a 45x41 grid:
               joint-1 gravity and inertia match exactly; joint-0 gravity differs by up to
               2.02 Nm and M00 by up to 23 %; |M01| <= 0.073 kg m^2). It therefore exercises
               only a small, engineered model mismatch -- not "real" mismatch.
RK4Arm      -- analytical 2-DOF reference plant; identical equations to the closed-loop
               C test (qnx_target/tests/test_cbf.c) and to the model the QNX barrier
               uses (cbf_filter.h). Retained for analytical unit tests and --backend rk4.

Both expose: reset(q, dq), step(tau, dt), q, dq.
The unprotected baseline arm additionally has hard stops beyond the software joint
limits so the crash is visible and bounded. These v1 hard stops are a position clamp
with an inelastic velocity flip, not MuJoCo contact (L-24); the v2 world
(host_sim/world/scenarios) uses real MuJoCo joint limits and contacts instead.
Actuators are torque motors saturated at aegis_params.TAU_MAX (REALISM1-02): a real
drive cannot deliver more than its rating.
"""
from __future__ import annotations

import math

import aegis_params as P

HARD_STOP_EXTRA = 0.45  # rad beyond the joint limit where the unprotected arm physically crashes


class RK4Arm:
    name = "rk4"

    def __init__(self, hard_stops: bool = False) -> None:
        self.q = [0.0, 0.0]
        self.dq = [0.0, 0.0]
        self.hard_stops = hard_stops
        self.crashes = 0

    def reset(self, q=(0.0, 0.0), dq=(0.0, 0.0)) -> None:
        self.q = [float(q[0]), float(q[1])]
        self.dq = [float(dq[0]), float(dq[1])]

    @staticmethod
    def _acc(q, dq, tau):
        a0 = (tau[0] - P.DAMPING[0] * dq[0] - P.GRAVITY[0] * math.sin(q[0])) / P.INERTIA[0]
        a1 = (tau[1] - P.DAMPING[1] * dq[1] - P.GRAVITY[1] * math.sin(q[0] + q[1])) / P.INERTIA[1]
        return (a0, a1)

    def _rk4(self, tau, h: float) -> None:
        q, dq = self.q, self.dq
        a1 = self._acc(q, dq, tau)
        q2 = [q[i] + 0.5 * h * dq[i] for i in range(2)]
        v2 = [dq[i] + 0.5 * h * a1[i] for i in range(2)]
        a2 = self._acc(q2, v2, tau)
        q3 = [q[i] + 0.5 * h * v2[i] for i in range(2)]
        v3 = [dq[i] + 0.5 * h * a2[i] for i in range(2)]
        a3 = self._acc(q3, v3, tau)
        q4 = [q[i] + h * v3[i] for i in range(2)]
        v4 = [dq[i] + h * a3[i] for i in range(2)]
        a4 = self._acc(q4, v4, tau)
        self.q = [q[i] + h / 6.0 * (dq[i] + 2 * v2[i] + 2 * v3[i] + v4[i]) for i in range(2)]
        self.dq = [dq[i] + h / 6.0 * (a1[i] + 2 * a2[i] + 2 * a3[i] + a4[i]) for i in range(2)]

    def step(self, tau, dt: float, substeps: int = 4) -> None:
        h = dt / substeps
        for _ in range(substeps):
            self._rk4(tau, h)
        if self.hard_stops:
            self._apply_hard_stops()

    def _apply_hard_stops(self) -> None:
        for i in range(2):
            lo = P.Q_MIN[i] - HARD_STOP_EXTRA
            hi = P.Q_MAX[i] + HARD_STOP_EXTRA
            if self.q[i] > hi or self.q[i] < lo:
                self.q[i] = min(hi, max(lo, self.q[i]))
                if abs(self.dq[i]) > 0.5:
                    self.crashes += 1
                self.dq[i] = -0.2 * self.dq[i]  # inelastic impact

    def violated(self) -> bool:
        return any(self.q[i] < P.Q_MIN[i] or self.q[i] > P.Q_MAX[i] for i in range(2))


MJCF = """
<mujoco model="aegis_2dof">
  <option timestep="0.0005" gravity="0 0 -9.81" integrator="RK4"/>
  <worldbody>
    <body name="link1" pos="0 0 0">
      <joint name="j0" type="hinge" axis="0 1 0" damping="{d0}" armature="{arm0}"/>
      <geom type="capsule" fromto="0 0 0 0 0 -{l1}" size="0.03" mass="0.0001"/>
      <site name="m1" pos="0 0 -{c1}" size="0.01"/>
      <body name="link1mass" pos="0 0 -{c1}"><inertial pos="0 0 0" mass="{m1}" diaginertia="1e-5 1e-5 1e-5"/></body>
      <body name="link2" pos="0 0 -{l1}">
        <joint name="j1" type="hinge" axis="0 1 0" damping="{d1}" armature="{arm1}"/>
        <geom type="capsule" fromto="0 0 0 0 0 -{l2}" size="0.025" mass="0.0001"/>
        <body name="link2mass" pos="0 0 -{c2}"><inertial pos="0 0 0" mass="{m2}" diaginertia="1e-5 1e-5 1e-5"/></body>
      </body>
    </body>
  </worldbody>
  <actuator>
    <motor joint="j0" gear="1" ctrllimited="true" ctrlrange="-{t0} {t0}"/>
    <motor joint="j1" gear="1" ctrllimited="true" ctrlrange="-{t1} {t1}"/>
  </actuator>
</mujoco>
"""


class MuJoCoArm(RK4Arm):
    """Articulated 2-link arm in MuJoCo. Joint angles measured from hanging-down."""

    name = "mujoco"

    def __init__(self, hard_stops: bool = False) -> None:
        super().__init__(hard_stops)
        import mujoco  # noqa: F401  (ImportError -> caller falls back to RK4)

        self._mj = mujoco
        g = 9.81
        # l1 == c2 keeps link-2's share of joint-0 gravity (m2 g (l1 + c2)) within the model's 2.5 Nm.
        l1, c1, c2 = 0.30, 0.15, 0.30
        # link2 point mass gives the joint-1 gravity amplitude of the barrier model;
        # link1 mass makes the total joint-0 gravity amplitude (at q1 = 0) match too.
        m2 = P.GRAVITY[1] / (g * c2)
        m1 = max(0.01, (P.GRAVITY[0] - m2 * g * (l1 + c2)) / (g * c1))
        m1 = max(m1, 0.01)
        # Geared joints: reflected rotor inertia dominates -> nearly decoupled like the model.
        arm1 = max(0.0, P.INERTIA[1] - m2 * c2 * c2)
        # M11(q1) = arm0 + m1 c1^2 + m2 (l1^2 + c2^2 + 2 l1 c2 cos q1): match the model at q1 = 0.
        arm0 = max(0.0, P.INERTIA[0] - m1 * c1 * c1 - m2 * (l1 * l1 + c2 * c2 + 2 * l1 * c2))
        xml = MJCF.format(d0=P.DAMPING[0], d1=P.DAMPING[1], arm0=arm0, arm1=arm1,
                          l1=l1, l2=0.6, c1=c1, c2=c2, m1=m1, m2=m2,
                          t0=P.TAU_MAX[0], t1=P.TAU_MAX[1])
        self.model = mujoco.MjModel.from_xml_string(xml)
        self.data = mujoco.MjData(self.model)

    def reset(self, q=(0.0, 0.0), dq=(0.0, 0.0)) -> None:
        self.data.qpos[:] = q
        self.data.qvel[:] = dq
        self._mj.mj_forward(self.model, self.data)
        self._sync()

    def _sync(self) -> None:
        self.q = [float(self.data.qpos[0]), float(self.data.qpos[1])]
        self.dq = [float(self.data.qvel[0]), float(self.data.qvel[1])]

    def step(self, tau, dt: float, substeps: int = 4) -> None:
        self.data.ctrl[:] = tau
        n = max(1, int(round(dt / self.model.opt.timestep)))
        for _ in range(n):
            self._mj.mj_step(self.model, self.data)
        self._sync()
        if self.hard_stops:
            self._apply_hard_stops()
            self.data.qpos[:] = self.q
            self.data.qvel[:] = self.dq


def make_arm(backend: str = "mujoco", hard_stops: bool = False) -> RK4Arm:
    if backend == "mujoco":
        try:
            return MuJoCoArm(hard_stops)
        except ImportError as exc:
            raise RuntimeError(
                "MuJoCo physics backend requested, but `mujoco` is not installed "
                "(run `make setup` or pass `--backend rk4`)."
            ) from exc
    if backend == "rk4":
        return RK4Arm(hard_stops)
    raise ValueError(f"unknown physics backend: {backend!r} (expected 'mujoco' or 'rk4')")
