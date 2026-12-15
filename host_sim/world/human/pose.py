"""Forward kinematics of a segmented human (pure numpy, no MjData needed)."""
from __future__ import annotations

import numpy as np

from .body import PersonModel

_I3 = np.eye(3)


def fk(person: PersonModel, root_pos, root_R, joint_R: dict | None = None, world_R: dict | None = None,
       world_pos: dict | None = None) -> dict:
    """Compute world poses of every segment.

    joint_R:   segment -> rotation of the segment relative to its parent (applied at the proximal joint)
    world_R:   segment -> absolute world rotation (overrides the chain; children follow it)
    world_pos: segment -> absolute world position of the proximal joint (overrides the chain)
    Returns {segment: (pos_w[3], R_w[3x3])}.
    """
    joint_R = joint_R or {}
    world_R = world_R or {}
    world_pos = world_pos or {}
    out: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for name, seg in person.segments.items():
        if seg.parent is None:
            p = np.asarray(root_pos, dtype=float)
            R = np.asarray(root_R, dtype=float)
        else:
            pp, pR = out[seg.parent]
            p = pp + pR @ seg.offset_np
            jr = joint_R.get(name)
            R = pR if jr is None else pR @ jr
        if name in world_pos:
            p = np.asarray(world_pos[name], dtype=float)
        if name in world_R:
            R = np.asarray(world_R[name], dtype=float)
        out[name] = (p, R)
    return out


def segment_point(poses: dict, person: PersonModel, segment: str, local) -> np.ndarray:
    p, R = poses[segment]
    return p + R @ np.asarray(local, dtype=float)


def proximal_offset_world(poses: dict, person: PersonModel, segment: str) -> np.ndarray:
    """World position where `segment` attaches to its parent (before any world_pos override)."""
    seg = person.segments[segment]
    pp, pR = poses[seg.parent]
    return pp + pR @ np.asarray(seg.offset, dtype=float)
