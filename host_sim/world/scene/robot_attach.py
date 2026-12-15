"""Robot loader used by the scene's own checks (``render_check`` and ``tests/``).

Integrator (merge of mega/robot): this was the scene stream's TEST DOUBLE loader (unmodified Menagerie Gen3 from a
local clone). The robot stream's ``world.robot`` is now in the tree, so the scene checks attach the real torque-
controlled Gen3 (with probe) at ``robot_mount`` (prefix ``r_``) and nothing else.
"""
from __future__ import annotations

from pathlib import Path

import mujoco
import numpy as np



class RobotUnavailable(RuntimeError):
    pass


def attach_gen3(spec: mujoco.MjSpec) -> str:
    """Attach the robot stream's Gen3 at ``robot_mount`` (prefix ``r_``). Returns a short description of the source."""
    try:
        from world.robot import load_robot
    except ImportError as exc:
        raise RobotUnavailable(f"world.robot is not importable: {exc}") from exc
    rs = load_robot("gen3")
    rs.attach(spec, site="robot_mount", prefix="r_")
    return f"world.robot gen3 ({rs.mjcf_path})"


def robot_qpos_adr(m: mujoco.MjModel) -> np.ndarray:
    return np.array([m.jnt_qposadr[m.joint(f"r_joint_{i}").id] for i in range(1, 8)])


def home_q(m: mujoco.MjModel) -> np.ndarray:
    """robot_params.json ``home_q`` (the robot stream's collision-free home pose)."""
    from world.robot import load_robot
    return np.asarray(load_robot("gen3").params["home_q"], float)


def ik_site(m: mujoco.MjModel, d: mujoco.MjData, site: str, pos_w, z_axis_w, q0, iters: int = 400) -> tuple:
    """Damped-least-squares IK on a site: position + align the site's +Z with ``z_axis_w``. Joint ranges respected.
    (Site IK on the composed model; world.robot.Kin.ik works in the robot base frame without the scene.)"""
    adr = robot_qpos_adr(m)
    dofs = np.array([m.jnt_dofadr[m.joint(f"r_joint_{i}").id] for i in range(1, 8)])
    sid = m.site(site).id
    q = np.array(q0, float)
    jp = np.zeros((3, m.nv))
    jr = np.zeros((3, m.nv))
    za = np.asarray(z_axis_w, float) / np.linalg.norm(z_axis_w)
    err = np.inf
    for _ in range(iters):
        d.qpos[adr] = q
        mujoco.mj_kinematics(m, d)
        mujoco.mj_comPos(m, d)
        x = d.site_xpos[sid]
        z = d.site_xmat[sid].reshape(3, 3)[:, 2]
        e_p = np.asarray(pos_w) - x
        e_r = np.cross(z, za)
        err = float(np.linalg.norm(e_p))
        if err < 1e-4 and np.linalg.norm(e_r) < 1e-3:
            break
        mujoco.mj_jacSite(m, d, jp, jr, sid)
        J = np.vstack([jp[:, dofs], 0.3 * jr[:, dofs]])
        e = np.concatenate([e_p, 0.3 * e_r])
        dq = J.T @ np.linalg.solve(J @ J.T + 1e-4 * np.eye(6), e)
        q = q + np.clip(dq, -0.2, 0.2)
        for i, a in enumerate(adr):
            jid = m.jnt_qposadr.tolist().index(a)
            if m.jnt_limited[jid]:
                lo, hi = m.jnt_range[jid]
                q[i] = np.clip(q[i], lo, hi)
    return q, err
