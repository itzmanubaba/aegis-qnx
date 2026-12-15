"""
Safety-envelope parameters shared by the host and the QNX shield.

* **v1** (legacy 2-DOF pendulum): mirror of the AEGIS_P_* constants in qnx_target/src/cbf_filter.h
  (`Q_MIN`, `TAU_MAX`, `C_MIRROR`, ...). Unchanged, still imported by plant.py/bridge.py/policy.py.
* **v2** (contract §2.4, §3.9, §4): `load_robot_params()` reads and validates `robot_params.json`
  (schema `aegis.robot.v1`); the shield/receive/stop constants of §4 are defined once here (`V2_FLOATS`,
  `V2_COUNTS`, design values listed in `DESIGN_VALUES`); `params_block()` serialises everything into the canonical
  little-endian block `aegis_params_block_t` (qnx-core's `aegis_params_v2.h`; Python mirror `PARAMS_V2_LAYOUT`), and
  `params_hash()` = first 16 hex of sha256(block), the value `/dev/aegis/status` reports.

host_sim/tests/test_protocol_sync.py fails if the C and Python sides ever diverge.
"""
from __future__ import annotations

import hashlib
import json
import math
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

NUM_JOINTS = 2

# Safety envelope (rad, rad/s, Nm)
Q_MIN = (-2.2, -2.0)
Q_MAX = (2.2, 2.0)
DQ_MAX = (3.5, 3.5)
TAU_MAX = (18.0, 14.0)

# Plant model (kg m^2, Nm s/rad, Nm)
INERTIA = (0.45, 0.25)
DAMPING = (0.20, 0.15)
GRAVITY = (2.5, 1.2)

# Barrier tuning
A_BRAKE = 12.0
DELTA = 0.05
T_H = 0.03
K_P = 15.0
KD_SAFE = 4.5
CLAMP_EPS = 1e-3
LATENCY = 0.005   # default latency budget (s); controllers accept -L <ms> at runtime

WATCHDOG_MS = 25.0

# name in C (AEGIS_P_<NAME>_<j> or AEGIS_P_<NAME>) -> python value
C_MIRROR = {
    "Q_MIN": Q_MIN, "Q_MAX": Q_MAX, "DQ_MAX": DQ_MAX, "TAU_MAX": TAU_MAX,
    "INERTIA": INERTIA, "DAMPING": DAMPING, "GRAVITY": GRAVITY,
    "A_BRAKE": A_BRAKE, "DELTA": DELTA, "T_H": T_H, "K_P": K_P,
    "KD_SAFE": KD_SAFE, "CLAMP_EPS": CLAMP_EPS, "LATENCY": LATENCY,
}


def margin_pct(h: float, j: int) -> float:
    """Same normalisation as aegis_margin_pct() in aegis_dev.h."""
    half = 0.5 * (Q_MAX[j] - Q_MIN[j]) - DELTA
    if not math.isfinite(h):
        return 0.0   # unknown margin is shown as "no margin", never as a full green bar (WEB2-01)
    return max(0.0, min(100.0, 100.0 * h / half))



# ===================================================================================== v2 (contract §2.4, §4)
ROBOT_SCHEMA = "aegis.robot.v1"
ROBOT_DIR = Path(__file__).resolve().parent / "world" / "robot"
ROBOT_IDS = {"planar2": 1, "gen3": 2}
ROBOT_N = {"planar2": 2, "gen3": 7}
MAX_JOINTS = 8
PER_JOINT_KEYS = ("q_min", "q_max", "q_hard_min", "q_hard_max", "dq_max", "tau_max", "tau_cont", "armature",
                  "damping", "frictionloss", "a_brake", "e_tau")
A_BRAKE_MIN = 2.0         # §2.2: a_brake >= 2.0 rad/s^2 required


class RobotParamsError(RuntimeError):
    pass


def robot_digest(obj: dict) -> str:
    """§2.4: first 16 hex of sha256(json.dumps(obj_without_digest, sort_keys=True, separators=(",",":")))."""
    body = {k: v for k, v in obj.items() if k != "digest"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]


@dataclass(frozen=True)
class RobotParams:
    robot: str
    robot_id: int
    n: int
    joint_names: tuple
    q_min: tuple
    q_max: tuple
    q_hard_min: tuple
    q_hard_max: tuple
    dq_max: tuple
    tau_max: tuple
    tau_cont: tuple
    a_brake: tuple
    e_tau: tuple
    delta: float
    payload_max_kg: float
    digest: str
    raw: dict

    @property
    def keepout_max(self) -> tuple:
        return tuple(q - self.delta for q in self.q_max)

    @property
    def keepout_min(self) -> tuple:
        return tuple(q + self.delta for q in self.q_min)

    @property
    def q_hard_abs(self) -> tuple:
        return tuple(max(abs(a), abs(b)) for a, b in zip(self.q_hard_min, self.q_hard_max))


def validate_robot_params(obj: dict, *, verify_digest: bool = True) -> RobotParams:
    """Validate a parsed robot_params.json; raise RobotParamsError naming the first problem."""
    def fail(msg):
        raise RobotParamsError(msg)
    if obj.get("schema") != ROBOT_SCHEMA:
        fail(f"schema {obj.get('schema')!r} != {ROBOT_SCHEMA!r}")
    robot = obj.get("robot")
    if robot not in ROBOT_IDS:
        fail(f"unknown robot {robot!r}")
    if obj.get("robot_id") != ROBOT_IDS[robot]:
        fail(f"robot_id {obj.get('robot_id')} != {ROBOT_IDS[robot]} for {robot}")
    n = obj.get("n")
    if n != ROBOT_N[robot]:
        fail(f"n {n} != {ROBOT_N[robot]} for {robot}")
    if len(obj.get("joint_names", ())) != n:
        fail("joint_names length != n")
    for key in PER_JOINT_KEYS:
        v = obj.get(key)
        if not isinstance(v, list) or len(v) != n:
            fail(f"{key} must be a list of {n} numbers")
        if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in v):
            fail(f"{key} has a non-finite or non-numeric entry")
    for key in ("delta", "payload_max_kg"):
        v = obj.get(key)
        if not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
            fail(f"{key} must be a finite number >= 0")
    d = obj["delta"]
    for j in range(n):
        lo, hi, hlo, hhi = obj["q_min"][j], obj["q_max"][j], obj["q_hard_min"][j], obj["q_hard_max"][j]
        if not (hlo <= lo and hi <= hhi):
            fail(f"joint {j}: software limits [{lo}, {hi}] not inside hard stops [{hlo}, {hhi}]")
        if not lo + d < hi - d:
            fail(f"joint {j}: keep-out band empty (q_min+delta >= q_max-delta)")
        for key in ("dq_max", "tau_max", "tau_cont"):
            if obj[key][j] <= 0:
                fail(f"joint {j}: {key} must be > 0")
        if obj["a_brake"][j] < A_BRAKE_MIN:
            fail(f"joint {j}: a_brake {obj['a_brake'][j]} < {A_BRAKE_MIN} rad/s^2 (contract §2.2)")
        if obj["e_tau"][j] < 0:
            fail(f"joint {j}: e_tau must be >= 0")
    if verify_digest:
        want = robot_digest(obj)
        if obj.get("digest") != want:
            fail(f"digest {obj.get('digest')!r} != computed {want!r} (file edited without regenerating?)")
    t = lambda k: tuple(float(x) for x in obj[k])  # noqa: E731
    return RobotParams(robot=robot, robot_id=obj["robot_id"], n=n, joint_names=tuple(obj["joint_names"]),
                       q_min=t("q_min"), q_max=t("q_max"), q_hard_min=t("q_hard_min"), q_hard_max=t("q_hard_max"),
                       dq_max=t("dq_max"), tau_max=t("tau_max"), tau_cont=t("tau_cont"), a_brake=t("a_brake"),
                       e_tau=t("e_tau"), delta=float(d), payload_max_kg=float(obj["payload_max_kg"]),
                       digest=str(obj.get("digest", "")), raw=obj)


def robot_params_path(robot: str) -> Path:
    return ROBOT_DIR / robot / "robot_params.json"


def load_robot_params(robot: str | None = None, path: str | Path | None = None, *,
                      verify_digest: bool = True) -> RobotParams:
    """Load + validate `host_sim/world/robot/<robot>/robot_params.json` (or an explicit path).
    Robot defaults to $AEGIS_ROBOT. A missing file is an error, never a silent default (contract §0.1 rule 4)."""
    import os
    if path is None:
        robot = robot or os.environ.get("AEGIS_ROBOT")
        if not robot:
            raise RobotParamsError("no robot given and AEGIS_ROBOT unset")
        path = robot_params_path(robot)
    path = Path(path)
    if not path.is_file():
        raise RobotParamsError(f"robot params file {path} not found (robot stream publishes it, contract §2.4)")
    try:
        obj = json.loads(path.read_text())
    except json.JSONDecodeError as e:
        raise RobotParamsError(f"{path}: invalid JSON: {e}") from None
    rp = validate_robot_params(obj, verify_digest=verify_digest)
    if robot is not None and rp.robot != robot:
        raise RobotParamsError(f"{path} describes {rp.robot!r}, expected {robot!r}")
    return rp


# ---------------------------------------------------------------- §3.9 / §4 constants (single source; C mirrors)
# Floats are SI (s, m, N, rad). The C header names them AEGIS_P2_<NAME>[_<UNIT>] (ms/us/ints where it chose so);
# the name/unit map is C_PARAM_DEFINES in tests/test_protocol_sync.py, which fails on any value drift.
V2_FLOATS: dict[str, float] = {
    "DT": 0.002,                    # control period (500 Hz plant control)
    "LATENCY": 0.008,               # latency budget L (DV; campaign measures the envelope)
    "T_EFF": max(2 * 0.002, 1.5 * 0.008),   # T_eff = max(2 dt, 1.5 L) = 0.012
    "T_T": 0.15,                    # task-row ECBF horizon (DV); k1 = 2/T_t, k0 = 1/T_t^2
    "D_MIN_HEAD": 0.10, "D_MIN_BODY": 0.08, "D_MIN_CONTACT_OK": 0.08, "D_MIN_PROBE_CONTACT_OK": -0.02,
    "D_STOP": 0.20, "D_SLOW": 0.70, "T_STOP": 0.25,          # SSM (DV)
    "SSM_RESUME_MARGIN": 0.05, "SSM_RESUME_HOLD": 0.300,
    "F_SOFT": 20.0, "F_HARD": 35.0, "K_F": 0.05,              # probe force (DV, not standard limits)
    "F_HARD_DWELL": 0.010, "F_CLEAR": 5.0, "F_CLEAR_HOLD": 0.200, "FORCE_RETRACT": 0.01,
    "T_S": 0.15,                    # SS1 deceleration time constant
    "STO_DQ": 0.02, "STO_TIMEOUT": 0.500,
    "WATCHDOG": 0.025, "POLICY_PERIOD": 0.010, "POLICY_FAULT_CLEAR": 1.0,
    "RECOVERY_RAMP": 0.300, "ESTOP_RESET_WINDOW": 10.0,
    "SENSOR_NO_STATE": 0.010, "SESSION_SWITCH": 0.500,
    "PLAUS_Q_MARGIN": 0.2, "PLAUS_DQ_FACTOR": 3.0, "PLAUS_STEP_SLACK": 0.01,
    "SAFE_CMD_FRESH": 0.020, "BRAKE_VISCOUS": 30.0, "BRAKE_COULOMB_FRAC": 0.8,
    "HANG": 0.020, "BIND_FAIL_EXIT": 0.050, "DEADLINE_MISS": 0.0005, "LOCKSTEP_TOL": 1e-4,
    "W_HEAD": 1e4, "W_STAFF": 1e3, "W_BODY": 1e2,             # Tier-B QP slack weights
    "PAYLOAD_CMD_MAX": 2.0,
    # qnx-core implementation constants (not in the contract text; mirrored from aegis_params_v2.h, DV)
    "SS1_DONE_DQ": 0.05,            # SS1 -> SS2 when max|dq| below this ...
    "SS1_MAX": 0.500,               # ... or after this long
    "SENSOR_CLEAR": 0.100,          # good states needed before SENSOR_FAULT can clear
    "ROW_HORIZON": 1.0,             # task rows only for pairs closer than this (m)
}
V2_COUNTS: dict[str, int] = {
    "DRAIN_MAX": 64, "SEQ_JUMP_MAX": 100000, "POLICY_STALE_MAX": 15, "RECOVERY_FRESH": 5,
    "SENSOR_FAULT_CONSEC": 3, "ACK_WINDOW": 25, "TASK_ROWS_MAX": 6, "HILDRETH_SWEEPS": 40,
    "MAX_SPHERES": 16, "STATUS_MAX": 8192, "CMD_MAX_LEN": 128, "ESTOP_TICKS": 3,
}
# Marked *DV* in the contract: must be labelled "design value" wherever shown.
DESIGN_VALUES = frozenset({"LATENCY", "T_EFF", "T_T", "D_MIN_HEAD", "D_MIN_BODY", "D_MIN_CONTACT_OK",
                           "D_MIN_PROBE_CONTACT_OK", "D_STOP", "D_SLOW", "T_STOP", "F_SOFT", "F_HARD", "K_F",
                           "WATCHDOG", "BRAKE_VISCOUS", "BRAKE_COULOMB_FRAC", "HANG", "KP_HOLD", "KD_HOLD",
                           "SS1_DONE_DQ", "SS1_MAX", "SENSOR_CLEAR", "ROW_HORIZON"})
# §4.6 SS2 hold gains (DV). Contract gives 7 values (gen3); planar2 uses the first n (documented choice).
KP_HOLD = (60.0, 60.0, 60.0, 60.0, 20.0, 20.0, 20.0)
KD_HOLD = (8.0, 8.0, 8.0, 8.0, 2.0, 2.0, 2.0)

for _k in ("DT", "LATENCY"):
    assert V2_FLOATS[_k] > 0
assert V2_FLOATS["T_EFF"] == max(2 * V2_FLOATS["DT"], 1.5 * V2_FLOATS["LATENCY"])


def t_eff(dt: float = V2_FLOATS["DT"], latency: float = V2_FLOATS["LATENCY"]) -> float:
    """§4.2: T_eff = max(2 dt, 1.5 L)."""
    return max(2.0 * dt, 1.5 * latency)


def ecbf_gains(t_t: float = V2_FLOATS["T_T"]) -> tuple[float, float]:
    """§4.3: (k1, k0) = (2/T_t, 1/T_t^2)."""
    return 2.0 / t_t, 1.0 / (t_t * t_t)


def ssm_scale(d_h: float, v_c: float) -> float:
    """§4.4 speed-and-separation scale s in [0, 1] (reference implementation; QNX computes the real one)."""
    if not (math.isfinite(d_h) and math.isfinite(v_c)):
        return 0.0                      # fail-safe
    f = V2_FLOATS
    d_eff = d_h - max(0.0, v_c) * f["T_STOP"]
    return min(1.0, max(0.0, (d_eff - f["D_STOP"]) / (f["D_SLOW"] - f["D_STOP"])))


def box_velocity_bounds(rp: RobotParams, q: Sequence[float], s: float = 1.0,
                        latency: float = V2_FLOATS["LATENCY"]) -> tuple[list[float], list[float]]:
    """§4.2 reference: per-joint (v_up, v_lo). Python mirror for displays/tests; QNX enforces the real one."""
    v_up, v_lo = [], []
    for j in range(rp.n):
        hi, lo, a = rp.q_max[j] - rp.delta, rp.q_min[j] + rp.delta, rp.a_brake[j]
        v_up.append(min(s * rp.dq_max[j], math.sqrt(2 * a * max(0.0, hi - q[j]))) - a * latency)
        v_lo.append(max(-s * rp.dq_max[j], -math.sqrt(2 * a * max(0.0, q[j] - lo))) + a * latency)
    return v_up, v_lo


def h_joint(rp: RobotParams, q: Sequence[float]) -> list[float]:
    """§4.2: normalised joint margin, finite always. Implemented exactly as the contract formula
    min(q_hi - q, q - q_lo) / (q_hi - q_lo) / 2, clipped to [0, 1]; non-finite q -> 0 (fail toward no margin)."""
    out = []
    for j in range(rp.n):
        hi, lo = rp.q_max[j] - rp.delta, rp.q_min[j] + rp.delta
        if not math.isfinite(q[j]):
            out.append(0.0)
            continue
        out.append(min(1.0, max(0.0, min(hi - q[j], q[j] - lo) / (hi - lo) / 2.0)))
    return out


# ---------------------------------------------------------------- canonical params block + params_hash
# Canonical params block = the bytes of qnx-core's `aegis_params_block_t` (shared/aegis_params_v2.h; qnx-core owns
# the layout, this is its mirror and test_protocol_sync parses the C struct and fails on any drift).
# Packed little-endian, doubles IEEE-754, joint slots >= n are 0.0. Mirrored from the qnx-core header snapshot
# sha256 1f039c6b0e09fac0... (2026-12-15); see docs/mega/requests/proto-py.md.
PARAMS_V2_SCHEMA = 2
LATENCY_RANGE = (0.001, 0.080)            # -L outside [1, 80] ms is refused (CBF1-05; AEGIS_P2_LATENCY_MS_MIN/MAX)
WATCHDOG_RANGE = (0.005, 0.200)           # AEGIS_P2_WATCHDOG_MS_MIN/MAX
LIE_FF = 1                                # CBF2-01: include dv_bound/dt in the box (AEGIS_P2_LIE_FF)
PER_JOINT_BLOCK = ("q_min", "q_max", "dq_max", "tau_max", "a_brake", "e_tau", "kp", "kd")
# block field -> V2_FLOATS key, for the 12 scalar tail fields
BLOCK_TAIL = (("t_t_s", "T_T"), ("d_min_head_m", "D_MIN_HEAD"), ("d_min_body_m", "D_MIN_BODY"),
              ("d_min_probe_ok_m", "D_MIN_PROBE_CONTACT_OK"), ("d_stop_m", "D_STOP"), ("d_slow_m", "D_SLOW"),
              ("t_stop_s", "T_STOP"), ("f_soft_n", "F_SOFT"), ("f_hard_n", "F_HARD"), ("k_f", "K_F"),
              ("t_s_s", "T_S"), ("recovery_ramp_s", "RECOVERY_RAMP"))
# (field, struct code, count) -- C: typedef struct __attribute__((packed)) {...} aegis_params_block_t;
PARAMS_V2_LAYOUT: list[tuple[str, str, int]] = (
    [("schema", "I", 1), ("robot_id", "B", 1), ("n", "B", 1), ("lie_ff", "B", 1), ("reserved", "B", 1),
     ("dt_s", "d", 1), ("latency_s", "d", 1), ("t_eff_s", "d", 1), ("watchdog_s", "d", 1), ("delta", "d", 1),
     ("payload_declared_kg", "d", 1)]
    + [(k, "d", MAX_JOINTS) for k in PER_JOINT_BLOCK]
    + [(f, "d", 1) for f, _k in BLOCK_TAIL]
)
PARAMS_V2_FMT = "<" + "".join(f"{c}{code}" if c > 1 else code for _n, code, c in PARAMS_V2_LAYOUT)
PARAMS_V2_SIZE = struct.calcsize(PARAMS_V2_FMT)
assert PARAMS_V2_SIZE == 664, PARAMS_V2_SIZE


def _pad8(vals: Sequence[float]) -> list[float]:
    vals = list(vals)
    return vals + [0.0] * (MAX_JOINTS - len(vals))


def _runtime(latency: float | None, watchdog: float | None) -> tuple[float, float]:
    lat = V2_FLOATS["LATENCY"] if latency is None else latency
    wd = V2_FLOATS["WATCHDOG"] if watchdog is None else watchdog
    for name, v, (lo, hi) in (("latency", lat, LATENCY_RANGE), ("watchdog", wd, WATCHDOG_RANGE)):
        if not (isinstance(v, (int, float)) and math.isfinite(v) and lo <= v <= hi):
            raise ValueError(f"{name} must be finite in [{lo}, {hi}] s, got {v!r}")
    return float(lat), float(wd)


def params_block(rp: RobotParams, *, latency: float | None = None, watchdog: float | None = None,
                 payload_kg: float | None = None) -> bytes:
    """Canonical params block (bytes of aegis_params_block_t). Runtime -L / watchdog / declared payload are part
    of the law, so a primary and a shadow that differ in any of them report different params_hash
    (FAILOVER2-05, CBF2-04). `payload_kg` is the operator-declared payload (`PAYLOAD <kg>`), 0 when none."""
    lat, wd = _runtime(latency, watchdog)
    pay = 0.0 if payload_kg is None else float(payload_kg)
    if not (math.isfinite(pay) and 0.0 <= pay <= rp.payload_max_kg):
        raise ValueError(f"payload_kg must be in [0, {rp.payload_max_kg}] kg, got {payload_kg!r}")
    args: list = [PARAMS_V2_SCHEMA, rp.robot_id, rp.n, LIE_FF, 0,
                  V2_FLOATS["DT"], lat, t_eff(V2_FLOATS["DT"], lat), wd, rp.delta, pay]
    per = {"q_min": rp.q_min, "q_max": rp.q_max, "dq_max": rp.dq_max, "tau_max": rp.tau_max,
           "a_brake": rp.a_brake, "e_tau": rp.e_tau, "kp": KP_HOLD[:rp.n], "kd": KD_HOLD[:rp.n]}
    for k in PER_JOINT_BLOCK:
        args += _pad8(per[k])
    args += [V2_FLOATS[k] for _f, k in BLOCK_TAIL]
    return struct.pack(PARAMS_V2_FMT, *args)


def params_hash(rp: RobotParams, *, latency: float | None = None, watchdog: float | None = None,
                payload_kg: float | None = None) -> str:
    """First 16 hex of sha256(params_block) -- the `params_hash` in /dev/aegis/status and the manifest."""
    return hashlib.sha256(params_block(rp, latency=latency, watchdog=watchdog,
                                       payload_kg=payload_kg)).hexdigest()[:16]


def params_json(rp: RobotParams, *, latency: float | None = None, watchdog: float | None = None,
                payload_kg: float | None = None) -> dict:
    """The hashed block as named JSON (what /dev/aegis/params should show) + params_hash + the robot digest and
    the design-value list. JSON-safe (no NaN: every value is validated finite)."""
    vals = struct.unpack(PARAMS_V2_FMT, params_block(rp, latency=latency, watchdog=watchdog, payload_kg=payload_kg))
    out: dict = {"schema": "aegis.params.v2", "robot": rp.robot, "robot_digest": rp.digest}
    i = 0
    for name, _code, cnt in PARAMS_V2_LAYOUT:
        chunk = list(vals[i:i + cnt])
        i += cnt
        out["block_schema" if name == "schema" else name] = chunk[:rp.n] if cnt == MAX_JOINTS else chunk[0]
    out["design_values"] = sorted(k.lower() for k in DESIGN_VALUES)
    out["params_hash"] = params_hash(rp, latency=latency, watchdog=watchdog, payload_kg=payload_kg)
    return out
