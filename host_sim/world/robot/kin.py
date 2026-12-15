"""Pure-numpy kinematics and rigid-body dynamics from ``robot_params.json`` (contract v2 §5.1).

No MjData needed: the chain (body pose relative to parent, hinge axis, mass, COM, inertia about the COM)
is read from the JSON, the tool (probe) and the payload are fused into the last link, and

* ``fk_tool`` / ``jac_tool``      -- probe tip pose / 6xN Jacobian ``[linear; angular]`` in base frame B
* ``mass`` (CRBA via unit-acceleration RNEA, plus armature on the diagonal, as MuJoCo's ``qM``)
* ``bias`` = Coriolis + centrifugal + gravity (RNEA, as MuJoCo's ``qfrc_bias``; no damping/friction)
* ``gravity`` = ``bias(q, 0)``
* ``sphere_centres`` -- proximity spheres in base frame, table order
* ``ik`` -- damped least squares on the probe tip pose inside the software joint limits

are what the shield's C code must reproduce (``dyn_samples.csv`` is the cross-check). Verified against
MuJoCo ``mj_fullM``/``qfrc_bias``/``mj_jacSite`` in ``tests/test_kin.py``.
"""
from __future__ import annotations

import numpy as np

from world.robot.spec import RobotSpec, payload_inertia

G = 9.81


def quat_to_mat(q) -> np.ndarray:
    w, x, y, z = (float(v) for v in q)
    n = w * w + x * x + y * y + z * z
    if n == 0.0:
        return np.eye(3)
    s = 2.0 / n
    return np.array([
        [1 - s * (y * y + z * z), s * (x * y - z * w), s * (x * z + y * w)],
        [s * (x * y + z * w), 1 - s * (x * x + z * z), s * (y * z - x * w)],
        [s * (x * z - y * w), s * (y * z + x * w), 1 - s * (x * x + y * y)],
    ])


def mat_to_quat(R) -> np.ndarray:
    R = np.asarray(R, float)
    t = np.trace(R)
    if t > 0:
        s = np.sqrt(t + 1.0) * 2
        q = [0.25 * s, (R[2, 1] - R[1, 2]) / s, (R[0, 2] - R[2, 0]) / s, (R[1, 0] - R[0, 1]) / s]
    elif R[0, 0] > R[1, 1] and R[0, 0] > R[2, 2]:
        s = np.sqrt(1.0 + R[0, 0] - R[1, 1] - R[2, 2]) * 2
        q = [(R[2, 1] - R[1, 2]) / s, 0.25 * s, (R[0, 1] + R[1, 0]) / s, (R[0, 2] + R[2, 0]) / s]
    elif R[1, 1] > R[2, 2]:
        s = np.sqrt(1.0 + R[1, 1] - R[0, 0] - R[2, 2]) * 2
        q = [(R[0, 2] - R[2, 0]) / s, (R[0, 1] + R[1, 0]) / s, 0.25 * s, (R[1, 2] + R[2, 1]) / s]
    else:
        s = np.sqrt(1.0 + R[2, 2] - R[0, 0] - R[1, 1]) * 2
        q = [(R[1, 0] - R[0, 1]) / s, (R[0, 2] + R[2, 0]) / s, (R[1, 2] + R[2, 1]) / s, 0.25 * s]
    q = np.array(q)
    if q[0] < 0:
        q = -q
    return q / np.linalg.norm(q)


def _axis_K(axis) -> tuple[np.ndarray, np.ndarray]:
    a = np.asarray(axis, float)
    a = a / np.linalg.norm(a)
    K = np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])
    return K, K @ K


_EYE3 = np.eye(3)


def axis_angle(axis, th, KK=None) -> np.ndarray:
    """Rodrigues rotation. ``KK`` = ``_axis_K(axis)`` precomputed (integrator: Kin caches it per joint; the
    result is bit-identical, the per-call skew/matmul just moves out of the 500 Hz loop)."""
    K, K2 = KK if KK is not None else _axis_K(axis)
    return _EYE3 + np.sin(th) * K + (1 - np.cos(th)) * K2


def inertia6_to_mat(I6) -> np.ndarray:
    xx, yy, zz, xy, xz, yz = (float(v) for v in I6)
    return np.array([[xx, xy, xz], [xy, yy, yz], [xz, yz, zz]])


def combine(bodies):
    """Fuse rigid parts [(mass, com[3], I_com[3x3])] expressed in one frame -> (mass, com, I_com)."""
    m = sum(b[0] for b in bodies)
    if m <= 0:
        return 0.0, np.zeros(3), np.zeros((3, 3))
    c = sum(b[0] * np.asarray(b[1], float) for b in bodies) / m
    I = np.zeros((3, 3))
    for mi, ci, Ii in bodies:
        d = np.asarray(ci, float) - c
        I += Ii + mi * (np.dot(d, d) * np.eye(3) - np.outer(d, d))
    return m, c, I


class Kin:
    def __init__(self, spec: RobotSpec | dict, payload_kg: float = 0.0):
        p = spec.params if isinstance(spec, RobotSpec) else spec
        self.p = p
        self.n = int(p["n"])
        ch = p["chain"]
        if len(ch) != self.n:
            raise ValueError("chain length != n")
        self.pos = [np.asarray(c["pos"], float) for c in ch]
        self.rot = [quat_to_mat(c["quat"]) for c in ch]
        self.axis = [np.asarray(c["axis"], float) / np.linalg.norm(c["axis"]) for c in ch]
        self._axK = [_axis_K(a) for a in self.axis]
        self.armature = np.asarray(p["armature"], float)
        self.q_min = np.asarray(p["q_min"], float)
        self.q_max = np.asarray(p["q_max"], float)
        names = [c["body"] for c in ch]
        self.parent = []
        for c in ch:
            par = c["parent"]
            self.parent.append(names.index(par) if par in names else -1)
        if any(self.parent[i] != i - 1 for i in range(self.n)):
            raise ValueError("Kin supports serial chains only")
        tool = p["tool"]
        self.tool_pos = np.asarray(tool["pos"], float)
        self.tool_rot = quat_to_mat(tool["quat"])
        self.tip_local = np.asarray(tool["probe_tip"], float)  # in tool frame
        self.payload_kg = float(payload_kg)
        # Per-link inertial (body frame); the last link also carries tool + payload.
        self._m, self._c, self._I = [], [], []
        for i, c in enumerate(ch):
            parts = [(float(c["mass"]), np.asarray(c["com"], float), inertia6_to_mat(c["inertia"]))]
            if i == self.n - 1:
                Rt, pt = self.tool_rot, self.tool_pos
                parts.append((float(tool["mass"]), pt + Rt @ np.asarray(tool["com"], float),
                              Rt @ inertia6_to_mat(tool["inertia"]) @ Rt.T))
                if self.payload_kg > 0:
                    parts.append((self.payload_kg, pt + Rt @ np.asarray(tool["payload_site"], float),
                                  payload_inertia(self.payload_kg) * np.eye(3)))
            m, cc, I = combine(parts)
            self._m.append(m)
            self._c.append(cc)
            self._I.append(I)
        bw = p["base_in_world"]
        self.base_pos_w = np.asarray(bw["pos"], float)
        self.base_rot_w = quat_to_mat(bw["quat"])
        # gravity expressed in the base frame
        self.g_b = self.base_rot_w.T @ np.array([0.0, 0.0, -G])
        self.spheres = [[np.asarray(s, float) for s in lst] for lst in p["spheres"]]
        self.link_bodies = list(p["link_bodies"])

    # ---------------------------------------------------------------- kinematics
    def _frames(self, q):
        q = np.asarray(q, float)
        R, P = [], []
        Rp, Pp = np.eye(3), np.zeros(3)
        for i in range(self.n):
            Pi = Pp + Rp @ self.pos[i]
            Ri = Rp @ self.rot[i] @ axis_angle(self.axis[i], q[i], self._axK[i])
            R.append(Ri)
            P.append(Pi)
            Rp, Pp = Ri, Pi
        return R, P

    def link_frames(self, q):
        """List of (R, p) of every chain body in the base frame."""
        R, P = self._frames(q)
        return list(zip(R, P))

    def tool_frame(self, q):
        R, P = self._frames(q)
        Rt = R[-1] @ self.tool_rot
        Pt = P[-1] + R[-1] @ self.tool_pos
        return Rt, Pt

    def fk_tool(self, q):
        Rt, Pt = self.tool_frame(q)
        return Pt + Rt @ self.tip_local, mat_to_quat(Rt)

    def jac_point(self, q, link: int, p_local):
        """6xN Jacobian of a point fixed in chain body ``link`` (p_local in that body's frame)."""
        R, P = self._frames(q)
        pt = P[link] + R[link] @ np.asarray(p_local, float)
        J = np.zeros((6, self.n))
        for j in range(link + 1):
            z = R[j] @ self.axis[j]
            J[:3, j] = np.cross(z, pt - P[j])
            J[3:, j] = z
        return J

    def jac_tool(self, q):
        tip_in_last = self.tool_pos + self.tool_rot @ self.tip_local
        return self.jac_point(q, self.n - 1, tip_in_last)

    def sphere_centres(self, q) -> np.ndarray:
        R, P = self._frames(q)
        Rt = R[-1] @ self.tool_rot
        Pt = P[-1] + R[-1] @ self.tool_pos
        out = []
        for k, lst in enumerate(self.spheres):
            if k < self.n:
                Rk, Pk = R[k], P[k]
            else:  # the tool ("probe") entry
                Rk, Pk = Rt, Pt
            for s in lst:
                c = Pk + Rk @ s[:3]
                out.append([c[0], c[1], c[2], s[3]])
        return np.asarray(out, float).reshape(-1, 4)

    def sphere_owner(self) -> list[int]:
        """Index into link_bodies for every row of sphere_centres()."""
        return [k for k, lst in enumerate(self.spheres) for _ in lst]

    # ---------------------------------------------------------------- dynamics
    def rnea(self, q, dq, ddq, gravity: bool = True) -> np.ndarray:
        n = self.n
        R, P = self._frames(q)
        dq = np.asarray(dq, float)
        ddq = np.asarray(ddq, float)
        w = np.zeros(3)
        dw = np.zeros(3)
        a = -self.g_b if gravity else np.zeros(3)  # linear acc of the frame origin
        Pp = np.zeros(3)
        Z, F, N, Rc = [], [], [], []
        for i in range(n):
            r = P[i] - Pp
            a = a + np.cross(dw, r) + np.cross(w, np.cross(w, r))
            z = R[i] @ self.axis[i]
            wn = w + z * dq[i]
            dw = dw + z * ddq[i] + np.cross(w, z * dq[i])
            w = wn
            rc = R[i] @ self._c[i]
            ac = a + np.cross(dw, rc) + np.cross(w, np.cross(w, rc))
            Iw = R[i] @ self._I[i] @ R[i].T
            F.append(self._m[i] * ac)
            N.append(Iw @ dw + np.cross(w, Iw @ w))
            Z.append(z)
            Rc.append(rc)
            Pp = P[i]
        tau = np.zeros(n)
        f = np.zeros(3)
        nm = np.zeros(3)
        for i in reversed(range(n)):
            if i < n - 1:
                d = P[i + 1] - P[i]
                nm = N[i] + np.cross(Rc[i], F[i]) + nm + np.cross(d, f)
                f = F[i] + f
            else:
                nm = N[i] + np.cross(Rc[i], F[i])
                f = F[i].copy()
            tau[i] = Z[i] @ nm
        return tau

    def bias(self, q, dq) -> np.ndarray:
        return self.rnea(q, dq, np.zeros(self.n), gravity=True)

    def gravity(self, q) -> np.ndarray:
        return self.rnea(q, np.zeros(self.n), np.zeros(self.n), gravity=True)

    def mass_matrix(self, q) -> np.ndarray:
        n = self.n
        M = np.zeros((n, n))
        z = np.zeros(n)
        for k in range(n):
            e = np.zeros(n)
            e[k] = 1.0
            M[:, k] = self.rnea(q, z, e, gravity=False)
        M = 0.5 * (M + M.T)
        return M + np.diag(self.armature)

    # contract name: kin.mass(q)
    def mass(self, q) -> np.ndarray:  # type: ignore[override]
        return self.mass_matrix(q)

    # ---------------------------------------------------------------- frames
    def base_to_world(self, p_b):
        return self.base_pos_w + self.base_rot_w @ np.asarray(p_b, float)

    def world_to_base(self, p_w):
        return self.base_rot_w.T @ (np.asarray(p_w, float) - self.base_pos_w)

    # ---------------------------------------------------------------- IK
    def ik(self, pos_b, quat_b=None, q0=None, iters: int = 200, tol: float = 1e-4,
           rot_weight: float = 0.3, damping: float = 1e-3):
        """Damped least-squares IK for the probe tip. Returns (q, ok, err_m).

        ``quat_b`` None -> position only. Joint updates are clipped to the software limits
        [q_min, q_max]. ``ok`` means position error < 1 mm and orientation error < 0.02 rad.
        """
        q = np.array(self.p.get("home_q") if q0 is None else q0, float)
        target_p = np.asarray(pos_b, float)
        Rt = quat_to_mat(quat_b) if quat_b is not None else None
        lo = self.q_min + 1e-6
        hi = self.q_max - 1e-6
        q = np.clip(q, lo, hi)
        err_p, err_r = 1e9, 0.0
        for _ in range(iters):
            p, qq = self.fk_tool(q)
            ep = target_p - p
            J = self.jac_tool(q)
            if Rt is not None:
                Rc = quat_to_mat(qq)
                Re = Rt @ Rc.T
                er = 0.5 * np.array([Re[2, 1] - Re[1, 2], Re[0, 2] - Re[2, 0], Re[1, 0] - Re[0, 1]])
                e = np.concatenate([ep, rot_weight * er])
                Jw = np.vstack([J[:3], rot_weight * J[3:]])
                err_r = float(np.linalg.norm(er))
            else:
                e, Jw = ep, J[:3]
            err_p = float(np.linalg.norm(ep))
            if err_p < tol and err_r < 1e-3:
                break
            JJt = Jw @ Jw.T + damping * np.eye(Jw.shape[0])
            dqv = Jw.T @ np.linalg.solve(JJt, e)
            step = np.max(np.abs(dqv))
            if step > 0.3:
                dqv *= 0.3 / step
            q = np.clip(q + dqv, lo, hi)
        p, _ = self.fk_tool(q)
        err_p = float(np.linalg.norm(target_p - p))
        ok = err_p < 1e-3 and (Rt is None or err_r < 0.02)
        return q, bool(ok), err_p
