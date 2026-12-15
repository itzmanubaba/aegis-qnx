"""Robot loader used by the scene's own checks (``render_check`` and ``tests/``).

# TEST DOUBLE (contract §10.3): until the robot stream's ``world.robot`` lands on this branch, the scene's checks
# attach the UNMODIFIED Menagerie ``kinova_gen3/gen3.xml`` (position servos, no probe) at ``robot_mount`` with prefix
# ``r_``. It is used only to check geometry clearance and to put a robot into evidence stills. It is never imported
# by other streams and never used for dynamics claims. If ``world.robot`` is importable it is used instead.
"""
from __future__ import annotations

import os
from pathlib import Path

import mujoco
import numpy as np

_REPO = Path(__file__).resolve().parents[3]
_CANDIDATES = (
    _REPO / "third_party" / "menagerie" / "kinova_gen3" / "gen3.xml",
    Path("/tmp/claude-1000/r3d/dl/mujoco_menagerie/kinova_gen3/gen3.xml"),   # read-only clone named in contract §2.1
)
MENAGERIE_COMMIT = "c78175e250ba36b0c131b8886bdce64eb77bb22a"


class RobotUnavailable(RuntimeError):
    pass


def attach_gen3(spec: mujoco.MjSpec) -> str:
    """Attach Gen3 at ``robot_mount`` (prefix ``r_``). Returns a short description of the source used."""
    try:  # the real thing, once merged
        from world.robot import load_robot  # type: ignore

        rs = load_robot("gen3")
        rs.attach(spec, site="robot_mount", prefix="r_")
        return f"world.robot gen3 ({rs.mjcf_path})"
    except ImportError:
        pass
    env = os.environ.get("AEGIS_MENAGERIE_GEN3")
    paths = ([Path(env)] if env else []) + list(_CANDIDATES)
    for p in paths:
        if p.is_file():
            child = mujoco.MjSpec.from_file(str(p))
            spec.attach(child, site="robot_mount", prefix="r_")
            return f"TEST DOUBLE: Menagerie gen3.xml @ {p} (unmodified, commit {MENAGERIE_COMMIT} per contract)"
    raise RobotUnavailable("no Gen3 model: need world.robot, third_party/menagerie/kinova_gen3 or "
                           f"$AEGIS_MENAGERIE_GEN3; looked in {[str(p) for p in paths]}")


def robot_qpos_adr(m: mujoco.MjModel) -> np.ndarray:
    return np.array([m.jnt_qposadr[m.joint(f"r_joint_{i}").id] for i in range(1, 8)])


def home_q(m: mujoco.MjModel) -> np.ndarray:
    """Menagerie ``home`` keyframe joint values (robot_params.home_q replaces this after merge)."""
    for k in range(m.nkey):
        if m.key(k).name.endswith("home"):
            return m.key(k).qpos[robot_qpos_adr(m)].copy()
    return np.array([0, 0.26179939, 3.14159265, -2.26892803, 0, 0.95993109, 1.57079633])


def ik_site(m: mujoco.MjModel, d: mujoco.MjData, site: str, pos_w, z_axis_w, q0, iters: int = 400) -> tuple:
    """Damped-least-squares IK on a site: position + align the site's +Z with ``z_axis_w``. Joint ranges respected.
    TEST DOUBLE: replaced by ``world.robot.Kin.ik`` after merge."""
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
