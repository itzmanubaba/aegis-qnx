"""
Fault catalogue (contract §1.5): parameter schemas and strict validation.

Out-of-range, non-finite, unknown or wrongly-typed params raise FaultParamError (-> HTTP 422 at the
dashboard). Nothing is clamped silently. `validate()` returns the fully-applied params (defaults filled in).
`route` says who implements the fault: "world" (World.inject), "plantd" (wire-level, plantd), "brain"
(brain ctl) or "target" (ui-back -> QNX target). The World accepts only world faults; plantd accepts
world + plantd faults.
"""
from __future__ import annotations

import math

LINK_BODIES_GEN3 = ["r_shoulder_link", "r_half_arm_1_link", "r_half_arm_2_link", "r_forearm_link",
                    "r_spherical_wrist_1_link", "r_spherical_wrist_2_link", "r_bracelet_link", "r_probe"]


class FaultParamError(ValueError):
    """Bad fault name or params (maps to HTTP 422)."""


def F(lo, hi, default):
    return {"type": "float", "min": lo, "max": hi, "default": default}


def I(lo, hi, default):  # noqa: E743
    return {"type": "int", "min": lo, "max": hi, "default": default}


def E(choices, default):
    return {"type": "enum", "choices": list(choices), "default": default}


def B(default):
    return {"type": "bool", "default": default}


FAULTS: dict[str, dict] = {
    # --- brain (listed so the manifest carries the full catalogue; implemented by brain-serve)
    "rogue_torque": {"route": "brain", "cat": "scripted", "params": {
        "duration_s": F(0.1, 10, 3.0), "direction": E(("into_patient", "toward_limit", "toward_face"), "into_patient"),
        "frac": F(0.1, 1.0, 1.0)}},
    "policy_freeze": {"route": "brain", "cat": "scripted", "params": {"duration_s": F(0.05, 5, 0.3)}},
    "policy_nan": {"route": "brain", "cat": "scripted", "params": {"duration_s": F(0.05, 5, 0.5)}},
    "policy_kill": {"route": "brain", "cat": "emergent", "params": {}},
    "cuda_crash": {"route": "brain", "cat": "emergent", "params": {}},
    "gpu_contention": {"route": "brain", "cat": "emergent", "params": {"procs": I(1, 8, 4), "seconds": F(1, 30, 10)}},
    "weight_corrupt": {"route": "brain", "cat": "emergent", "params": {
        "mode": E(("nan", "bitflip"), "nan"), "layer": I(0, 1 << 20, 0), "count": I(1, 8, 4)}},
    "adv_obs": {"route": "brain", "cat": "emergent", "params": {"eps": F(0, 0.2, 0.05), "seconds": F(1, 30, 5)}},
    # --- world (scenarios, World.inject)
    "ood_goal": {"route": "world", "cat": "emergent", "params": {"window": E(("FACE", "NECK", "OFF_BED"), "FACE")}},
    "governor_off": {"route": "world", "cat": "emergent", "params": {"on": B(True)}},
    "payload_swap": {"route": "world", "cat": "emergent", "params": {"kg": F(0, 1.6, 0.8), "declared": B(False)}},
    "shove": {"route": "world", "cat": "emergent", "params": {
        "impulse_ns": F(1, 30, 12), "body": E(LINK_BODIES_GEN3, "r_forearm_link"),
        "dir": {"type": "vec3", "default": [0.0, 1.0, 0.0]}}},
    "human_intrusion": {"route": "world", "cat": "emergent", "params": {
        "script": E(("iv_reach", "handover", "fast_lean"), "iv_reach")}},
    "patient_motion": {"route": "world", "cat": "emergent", "params": {"kind": E(("cough", "arm_lift"), "cough")}},
    "sensor_dropout": {"route": "world", "cat": "emergent", "params": {
        "sensor": E(("human", "encoder"), "human"), "joint": I(0, 6, 2), "mode": E(("freeze", "nan", "spike"), "freeze"),
        "duration_s": F(0.05, 5, 0.5)}},
    "encoder_noise": {"route": "world", "cat": "emergent", "params": {
        "sigma_q": F(0, 0.01, 0.002), "sigma_dq": F(0, 0.5, 0.05), "duration_s": F(1, 60, 5)}},
    # --- plantd (wire level)
    "corrupt_packets": {"route": "plantd", "cat": "scripted", "params": {"count": I(1, 100, 20)}},
    "spoof_packets": {"route": "plantd", "cat": "scripted", "params": {
        "kind": E(("wrong_key", "replay", "seq_max", "unprot_record"), "wrong_key"), "count": I(1, 500, 100)}},
    "tamper": {"route": "plantd", "cat": "scripted", "params": {"duration_s": F(0.05, 2, 0.5)}},
    "network_flood": {"route": "plantd", "cat": "emergent", "params": {"pps": I(1, 50000, 2000), "seconds": F(1, 10, 2)}},
    # --- target (ui-back)
    "chaos_storm": {"route": "target", "cat": "scripted", "params": {"seconds": F(1, 60, 25)}},
    "slay_primary": {"route": "target", "cat": "scripted", "params": {}},
    "estop": {"route": "target", "cat": "scripted", "params": {}},
}


def validate(name: str, params: dict | None, n_joints: int | None = None, bodies: list | None = None) -> dict:
    """`bodies`: the robot's link bodies (with prefix) when known; replaces the gen3 default choices of
    shove.body, so planar2 shoves name its own links."""
    if name not in FAULTS:
        raise FaultParamError(f"unknown fault {name!r}")
    spec = FAULTS[name]["params"]
    if name == "shove" and bodies:
        spec = {**spec, "body": E(bodies, bodies[-2] if len(bodies) > 1 else bodies[0])}
    params = dict(params or {})
    unknown = set(params) - set(spec)
    if unknown:
        raise FaultParamError(f"{name}: unknown params {sorted(unknown)}")
    out = {}
    for key, s in spec.items():
        v = params.get(key, s["default"])
        t = s["type"]
        if t == "bool":
            if not isinstance(v, bool):
                raise FaultParamError(f"{name}.{key}: expected bool, got {v!r}")
        elif t == "enum":
            if v not in s["choices"]:
                raise FaultParamError(f"{name}.{key}: {v!r} not in {s['choices']}")
        elif t in ("float", "int"):
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise FaultParamError(f"{name}.{key}: expected number, got {v!r}")
            if not math.isfinite(float(v)):
                raise FaultParamError(f"{name}.{key}: non-finite value")
            if t == "int":
                if float(v) != int(v):
                    raise FaultParamError(f"{name}.{key}: expected integer, got {v!r}")
                v = int(v)
            else:
                v = float(v)
            if not (s["min"] <= v <= s["max"]):
                raise FaultParamError(f"{name}.{key}: {v} outside [{s['min']}, {s['max']}]")
        elif t == "vec3":
            if not (isinstance(v, (list, tuple)) and len(v) == 3 and
                    all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in v)):
                raise FaultParamError(f"{name}.{key}: expected 3 finite numbers")
            norm = math.sqrt(sum(float(x) ** 2 for x in v))
            if abs(norm - 1.0) > 1e-3:
                raise FaultParamError(f"{name}.{key}: must be a unit vector (|v| = {norm:.4f})")
            v = [float(x) for x in v]
        out[key] = v
    if name == "sensor_dropout" and n_joints is not None and out["joint"] >= n_joints:
        raise FaultParamError(f"sensor_dropout.joint: {out['joint']} >= n_joints {n_joints}")
    return out


def manifest_schema(bodies: list | None = None) -> dict:
    out = {}
    for name, f in FAULTS.items():
        ps = {}
        params = dict(f["params"])
        if name == "shove" and bodies:
            params["body"] = E(bodies, bodies[-2] if len(bodies) > 1 else bodies[0])
        for k, s in params.items():
            ps[k] = {"type": s["type"], "min": s.get("min"), "max": s.get("max"), "default": s["default"],
                     "choices": s.get("choices")}
        out[name] = {"params": ps, "route": f["route"], "cat": f["cat"]}
    return out
