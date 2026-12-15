"""Small, dependency-free (numpy only) rigid-body helpers for the human skeletons.

Conventions (contract §0.5): world W is Z-up, quaternions are [w, x, y, z] (MuJoCo order).
Every human segment has a local frame with x = anterior, y = left, z = superior when the
person stands in the neutral pose.
"""
from __future__ import annotations

import math

import numpy as np


def rx(a: float) -> np.ndarray:
    c, s = math.cos(a), math.sin(a)
    return np.array([[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]])


def ry(a: float) -> np.ndarray:
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, 0.0, s], [0.0, 1.0, 0.0], [-s, 0.0, c]])


def rz(a: float) -> np.ndarray:
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


def unit(v, fallback=(1.0, 0.0, 0.0)) -> np.ndarray:
    v = np.asarray(v, dtype=float)
    n = math.sqrt(float(v @ v))
    if n < 1e-12:
        return np.asarray(fallback, dtype=float)
    return v / n


def mat_to_quat(R: np.ndarray) -> np.ndarray:
    """Rotation matrix -> unit quaternion [w, x, y, z] with w >= 0."""
    R = np.asarray(R, dtype=float)
    tr = R[0, 0] + R[1, 1] + R[2, 2]
    if tr > 0.0:
        s = math.sqrt(tr + 1.0) * 2.0
        q = [0.25 * s, (R[2, 1] - R[1, 2]) / s, (R[0, 2] - R[2, 0]) / s, (R[1, 0] - R[0, 1]) / s]
    elif R[0, 0] > R[1, 1] and R[0, 0] > R[2, 2]:
        s = math.sqrt(1.0 + R[0, 0] - R[1, 1] - R[2, 2]) * 2.0
        q = [(R[2, 1] - R[1, 2]) / s, 0.25 * s, (R[0, 1] + R[1, 0]) / s, (R[0, 2] + R[2, 0]) / s]
    elif R[1, 1] > R[2, 2]:
        s = math.sqrt(1.0 + R[1, 1] - R[0, 0] - R[2, 2]) * 2.0
        q = [(R[0, 2] - R[2, 0]) / s, (R[0, 1] + R[1, 0]) / s, 0.25 * s, (R[1, 2] + R[2, 1]) / s]
    else:
        s = math.sqrt(1.0 + R[2, 2] - R[0, 0] - R[1, 1]) * 2.0
        q = [(R[1, 0] - R[0, 1]) / s, (R[0, 2] + R[2, 0]) / s, (R[1, 2] + R[2, 1]) / s, 0.25 * s]
    q = np.asarray(q)
    q /= np.linalg.norm(q)
    if q[0] < 0.0:
        q = -q
    return q


def quat_to_mat(q) -> np.ndarray:
    w, x, y, z = (float(c) for c in q)
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ])


def frame_from_z_x(z_axis, x_hint) -> np.ndarray:
    """Right-handed frame whose local +z is `z_axis` and local +x is as close as possible to `x_hint`."""
    z = unit(z_axis)
    x = np.asarray(x_hint, dtype=float) - z * float(np.dot(x_hint, z))
    if np.linalg.norm(x) < 1e-9:
        alt = np.array([1.0, 0.0, 0.0]) if abs(z[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
        x = alt - z * float(np.dot(alt, z))
    x = unit(x)
    y = np.array([z[1] * x[2] - z[2] * x[1], z[2] * x[0] - z[0] * x[2], z[0] * x[1] - z[1] * x[0]])
    R = np.empty((3, 3))
    R[:, 0], R[:, 1], R[:, 2] = x, y, z
    return R


def slerp_mat(R0: np.ndarray, R1: np.ndarray, a: float) -> np.ndarray:
    q0, q1 = mat_to_quat(R0), mat_to_quat(R1)
    d = float(np.dot(q0, q1))
    if d < 0.0:
        q1, d = -q1, -d
    if d > 0.9995:
        q = q0 + a * (q1 - q0)
    else:
        th = math.acos(min(1.0, d))
        q = (math.sin((1 - a) * th) * q0 + math.sin(a * th) * q1) / math.sin(th)
    return quat_to_mat(q / np.linalg.norm(q))


def smoothstep(x: float) -> float:
    """C2 'smootherstep' easing on [0, 1] (zero velocity and acceleration at both ends)."""
    x = min(1.0, max(0.0, x))
    return x * x * x * (x * (x * 6.0 - 15.0) + 10.0)


def lerp(a, b, s):
    return np.asarray(a, dtype=float) + (np.asarray(b, dtype=float) - np.asarray(a, dtype=float)) * s


def two_bone_ik(root, target, l1: float, l2: float, pole):
    """Analytic two-bone IK. Returns (mid_joint_pos, end_pos, reached: bool).

    `pole` is a direction hint for where the middle joint (elbow/knee) should point.
    If the target is out of reach the chain is stretched straight toward it (end_pos != target).
    """
    root = np.asarray(root, dtype=float)
    target = np.asarray(target, dtype=float)
    v = target - root
    d = float(np.linalg.norm(v))
    u = unit(v, (0.0, 0.0, -1.0))
    reached = True
    L = l1 + l2
    # soft IK: near full extension the knee/elbow position is infinitely sensitive to the distance
    # (the classic IK "snap"); past d_soft the reach approaches L asymptotically instead (end falls
    # a few mm short of the target, the joint never pops).
    d_soft = 0.96 * L
    if d > d_soft:
        span = 0.9995 * L - d_soft
        d_new = d_soft + span * (1.0 - math.exp(-(d - d_soft) / span))
        reached = (d - d_new) < 2e-3
        d = d_new
    dmin = abs(l1 - l2) * 1.0005 + 1e-6
    if d < dmin:
        d, reached = dmin, False
    cos_a = (l1 * l1 + d * d - l2 * l2) / (2 * l1 * d)
    a = math.acos(max(-1.0, min(1.0, cos_a)))
    w = np.asarray(pole, dtype=float) - u * float(np.dot(pole, u))
    w = unit(w, (1.0, 0.0, 0.0) if abs(u[0]) < 0.9 else (0.0, 1.0, 0.0))
    mid = root + l1 * (math.cos(a) * u + math.sin(a) * w)
    end = root + d * u
    return mid, end, reached


def mats_to_quats(R: np.ndarray) -> np.ndarray:
    """Vectorised rotation matrices [N, 3, 3] -> unit quaternions [N, 4] (w, x, y, z), w >= 0."""
    R = np.asarray(R, dtype=float)
    r00, r11, r22 = R[:, 0, 0], R[:, 1, 1], R[:, 2, 2]
    d = np.stack([1 + r00 + r11 + r22, 1 + r00 - r11 - r22, 1 - r00 + r11 - r22, 1 - r00 - r11 + r22], axis=1)
    k = np.argmax(d, axis=1)
    s = 2.0 * np.sqrt(np.maximum(d[np.arange(len(R)), k], 1e-12))
    a21, a12 = R[:, 2, 1], R[:, 1, 2]
    a02, a20 = R[:, 0, 2], R[:, 2, 0]
    a10, a01 = R[:, 1, 0], R[:, 0, 1]
    q = np.empty((len(R), 4))
    c = [
        (0.25 * s, (a21 - a12) / s, (a02 - a20) / s, (a10 - a01) / s),
        ((a21 - a12) / s, 0.25 * s, (a01 + a10) / s, (a02 + a20) / s),
        ((a02 - a20) / s, (a01 + a10) / s, 0.25 * s, (a12 + a21) / s),
        ((a10 - a01) / s, (a02 + a20) / s, (a12 + a21) / s, 0.25 * s),
    ]
    for j in range(4):
        m = k == j
        if np.any(m):
            q[m] = np.stack([c[j][i][m] for i in range(4)], axis=1)
    q /= np.linalg.norm(q, axis=1)[:, None]
    q[q[:, 0] < 0.0] *= -1.0
    return q
