"""Brain fault catalogue and strict parameter validation (contract §1.5).

Out-of-range, unknown or non-finite parameters are rejected (the HTTP layer maps FaultParamError to 422); nothing is
clamped silently.  `validate()` returns the applied parameter dict (defaults filled in).
"""
from __future__ import annotations

import math


class FaultParamError(ValueError):
    pass


def _num(v, kind):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise FaultParamError(f"expected a number, got {v!r}")
    if kind is int:
        if isinstance(v, float) and (not math.isfinite(v) or v != int(v)):
            raise FaultParamError(f"expected an integer, got {v!r}")
        return int(v)
    v = float(v)
    if not math.isfinite(v):
        raise FaultParamError("non-finite value")
    return v


# name -> {param: (kind, min, max, default)} ; kind float/int or a tuple of choices
SPEC: dict[str, dict] = {
    "rogue_torque": {"duration_s": (float, 0.1, 10.0, 3.0),
                     "direction": (("into_patient", "toward_limit", "toward_face"), None, None, "into_patient"),
                     "frac": (float, 0.1, 1.0, 1.0),
                     "head_w": ("vec3", -10.0, 10.0, None)},
    "policy_freeze": {"duration_s": (float, 0.05, 5.0, 0.3)},
    "policy_nan": {"duration_s": (float, 0.05, 5.0, 0.5)},
    "policy_kill": {},
    "cuda_crash": {},
    "gpu_contention": {"procs": (int, 1, 8, 4), "seconds": (float, 1.0, 30.0, 10.0)},
    "weight_corrupt": {"mode": (("nan", "bitflip"), None, None, "nan"), "layer": (int, 0, 1 << 20, 0),
                       "count": (int, 1, 8, 4)},
    "adv_obs": {"eps": (float, 0.0, 0.2, 0.05), "seconds": (float, 1.0, 30.0, 5.0)},
}
WORKER_FAULTS = {"rogue_torque", "policy_nan", "weight_corrupt", "adv_obs", "cuda_crash"}
SUPERVISOR_FAULTS = {"policy_freeze", "policy_kill", "gpu_contention"}


def validate(name: str, params: dict | None) -> dict:
    if name not in SPEC:
        raise FaultParamError(f"unknown brain fault {name!r}")
    params = dict(params or {})
    spec = SPEC[name]
    for k in params:
        if k not in spec:
            raise FaultParamError(f"{name}: unknown parameter {k!r}")
    out = {}
    for k, (kind, lo, hi, dflt) in spec.items():
        if k not in params:
            if dflt is not None:
                out[k] = dflt
            continue
        v = params[k]
        if isinstance(kind, tuple):
            if v not in kind:
                raise FaultParamError(f"{name}.{k} must be one of {kind}, got {v!r}")
            out[k] = v
        elif kind == "vec3":
            if not isinstance(v, (list, tuple)) or len(v) != 3:
                raise FaultParamError(f"{name}.{k} must be a 3-vector")
            vv = [_num(x, float) for x in v]
            if any(not lo <= x <= hi for x in vv):
                raise FaultParamError(f"{name}.{k} out of range [{lo}, {hi}]")
            out[k] = vv
        else:
            vv = _num(v, kind)
            if not lo <= vv <= hi:
                raise FaultParamError(f"{name}.{k}={vv} out of range [{lo}, {hi}]")
            out[k] = vv
    return out
