"""
Protocol v2 codec used by plantd (contract §3), stdlib `struct` + `hmac` only.

proto-py owns the canonical mirror (`host_sim/aegis_proto.py` v2). Until it is merged this module is
plantd's own contract-exact implementation; tests/test_world_wire.py checks it byte-for-byte against
the §3.10 golden vectors, so swapping it for `aegis_proto` at merge time is mechanical (see
docs/mega/requests/scenarios.md).

Layouts (little-endian, packed):
  header        32 B  <IBBBBIIQQ  magic version msg_type n_joints robot_id flags epoch session_id seq
  PLANT_STATE  832 B  header + <QQ8f8f8f3f3f3fIII + 16 x hsphere(<3ff3fHBB) + policy record(112) + mac
  policy rec   112 B  <IBBHQQQQQII8ffI + mac
  SAFE_CMD     216 B  header + <QQQQ8f8f8f5fI8B4BI + mac
  ESTOP_LATCH   64 B  header + <IIQ + mac
  OBS          260 B  header + <QQHBB48f + mac
  POLICY_REPLY 160 B  header + policy record + mac
MAC = HMAC-SHA256(key, frame[:-16])[:16], compared in constant time.
"""
from __future__ import annotations

import hashlib
import hmac
import math
import os
import stat
import struct
from dataclasses import dataclass, field
from pathlib import Path

MAGIC = 0xAE615802
VERSION = 2
REC_MAGIC_P = 0xAE615850
REC_MAGIC_U = 0xAE615855
MAX_JOINTS = 8
MAX_SPHERES = 16

MSG_PLANT_STATE, MSG_SAFE_CMD, MSG_ESTOP_LATCH, MSG_OBS, MSG_POLICY_REPLY = 1, 2, 3, 4, 5
ROBOT_IDS = {"planar2": 1, "gen3": 2}

# header flags
PS_HAS_POLICY_RECORD = 1 << 0
PS_FAULT_INJECTION_ACTIVE = 1 << 1
PS_PAYLOAD_DECLARED = 1 << 2
OBS_TWIN_U = 1 << 0
KNOWN_FLAGS = {MSG_PLANT_STATE: 0b111, MSG_SAFE_CMD: 0, MSG_ESTOP_LATCH: 0, MSG_OBS: 0b1, MSG_POLICY_REPLY: 0}

# policy record rflags
RF_VALID, RF_WARMING, RF_OOD, RF_SCRIPTED, RF_FAULT = 1, 2, 4, 8, 16

# sensor_ok bits
SENSOR_ENCODERS, SENSOR_HUMAN, SENSOR_FT = 1, 2, 4

# hsphere kinds
KIND_STAFF, KIND_PATIENT_BODY, KIND_PATIENT_HEAD, KIND_PATIENT_CONTACT_OK = 1, 2, 3, 4

# SAFE_CMD out_flags
OUT_BRAKE_REQUEST, OUT_STO, OUT_INFEASIBLE, OUT_RECOVERY_RAMP = 1, 2, 4, 8

STATE_NAMES = {0: "INIT", 1: "NOMINAL", 2: "CBF_CLAMPED", 3: "WATCHDOG", 4: "FAILOVER", 5: "ESTOP",
               6: "SENSOR_FAULT", 7: "POLICY_FAULT", 8: "HUMAN_SLOW", 9: "PROTECTIVE_STOP",
               10: "FORCE_LIMIT", 11: "RECOVERY", 12: "INFEASIBLE"}
STATE_CODES = {v: k for k, v in STATE_NAMES.items()}
ROLE_NAMES = {0: "NONE", 1: "PRIMARY", 2: "SHADOW"}
STOP_CATS = {0: "NONE", 1: "SS1", 2: "SS2", 3: "STO_BRAKE"}
REASON_BITS = ("CLAMP_JOINT_POS", "CLAMP_JOINT_VEL", "TORQUE_SAT", "HEAD_NOGO", "PATIENT_BODY", "FORCE_SOFT",
               "FORCE_HARD", "SSM_SLOW", "SSM_STOP", "HUMAN_SENSOR_LOST", "POLICY_STALE", "POLICY_NONFINITE",
               "POLICY_SESSION_NEW", "STATE_NONFINITE", "STATE_IMPLAUSIBLE", "ESTOP_LATCHED", "INFEASIBLE",
               "RECOVERY_RAMP", "PROMOTED", "OOD_FLAG", "SCRIPTED_POLICY", "PAYLOAD_DECLARED",
               "FAULT_INJECTION_FLAG", "PLANT_SESSION_CHANGED")

HDR = "<IBBBBIIQQ"
REC = "<IBBHQQQQQII8ffI"
PS_BODY = "<QQ8f8f8f3f3f3fIII"
HSPHERE = "<3ff3fHBB"
SC_BODY = "<QQQQ8f8f8f5fI8B4BI"
ES_BODY = "<IIQ"
OBS_BODY = "<QQHBB48f"

HDR_SIZE, REC_SIZE, MAC_SIZE = 32, 112, 16
SIZES = {MSG_PLANT_STATE: 832, MSG_SAFE_CMD: 216, MSG_ESTOP_LATCH: 64, MSG_OBS: 260, MSG_POLICY_REPLY: 160}
assert struct.calcsize(HDR) == HDR_SIZE
assert struct.calcsize(REC) + MAC_SIZE == REC_SIZE
assert HDR_SIZE + struct.calcsize(PS_BODY) + MAX_SPHERES * struct.calcsize(HSPHERE) + REC_SIZE + MAC_SIZE == 832
assert HDR_SIZE + struct.calcsize(SC_BODY) + MAC_SIZE == 216
assert HDR_SIZE + struct.calcsize(ES_BODY) + MAC_SIZE == 64
assert HDR_SIZE + struct.calcsize(OBS_BODY) + MAC_SIZE == 260

KEY_NAMES = ("plant", "policy", "cmd", "estop", "obs", "policy_u")
KEY_FILES = {n: f"{n}.key" for n in KEY_NAMES}


class WireError(ValueError):
    """Raised by open_*; `.reason` uses the status `rejects` key names where one exists."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


def mac(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()[:16]


def key_fp(key: bytes) -> str:
    return hashlib.sha256(key).hexdigest()[:8]


def load_keys(key_dir: str | os.PathLike, names=KEY_NAMES) -> dict[str, bytes]:
    """Load 32-byte keys; refuses group/world-readable files (contract §3.2)."""
    d = Path(key_dir)
    out = {}
    for n in names:
        p = d / KEY_FILES[n]
        st = p.stat()
        if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise PermissionError(f"key file {p.name} is group/world accessible (mode {oct(st.st_mode & 0o777)})")
        k = p.read_bytes()
        if len(k) != 32:
            raise ValueError(f"key file {p.name} is {len(k)} bytes, expected 32")
        out[n] = k
    return out


def gen_keys(key_dir: str | os.PathLike) -> dict[str, bytes]:
    """Fresh keys (tests and mock runs only; production keys come from scripts/aegis_keys.sh)."""
    d = Path(key_dir)
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    out = {}
    for n in KEY_NAMES:
        k = os.urandom(32)
        p = d / KEY_FILES[n]
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(k)
        out[n] = k
    return out


def _pad8(v, n: int) -> list[float]:
    v = [float(x) for x in list(v)[:n]]
    return v + [0.0] * (MAX_JOINTS - len(v))


def header(msg_type: int, n_joints: int, robot_id: int, flags: int, epoch: int, session_id: int, seq: int) -> bytes:
    return struct.pack(HDR, MAGIC, VERSION, msg_type, n_joints, robot_id, flags, epoch, session_id, seq)


@dataclass
class Header:
    magic: int
    version: int
    msg_type: int
    n_joints: int
    robot_id: int
    flags: int
    epoch: int
    session_id: int
    seq: int


def parse_header(frame: bytes) -> Header:
    return Header(*struct.unpack_from(HDR, frame, 0))


# ------------------------------------------------------------------------------------------ records
@dataclass
class PolicyRecord:
    rec_magic: int
    n_joints: int
    rflags: int
    policy_session: int
    policy_seq: int
    plant_session: int
    obs_seq: int
    t_obs_plant_ns: int
    model_hash32: int
    infer_us: int
    tau_ai: list[float]
    ood_score: float
    raw: bytes = b""

    @property
    def twin(self) -> str:
        return "P" if self.rec_magic == REC_MAGIC_P else "U"


def pack_record(key: bytes, *, twin: str, n_joints: int, rflags: int, policy_session: int, policy_seq: int,
                plant_session: int, obs_seq: int, t_obs_plant_ns: int, model_hash32: int, infer_us: int,
                tau_ai, ood_score: float = 0.0) -> bytes:
    magic = REC_MAGIC_P if twin == "P" else REC_MAGIC_U
    b = struct.pack(REC, magic, VERSION, n_joints, rflags, policy_session, policy_seq, plant_session, obs_seq,
                    t_obs_plant_ns, model_hash32, infer_us, *_pad8(tau_ai, n_joints), ood_score, 0)
    return b + mac(key, b)


def unpack_record(raw: bytes) -> PolicyRecord:
    f = struct.unpack_from(REC, raw, 0)
    return PolicyRecord(f[0], f[2], f[3], f[4], f[5], f[6], f[7], f[8], f[9], f[10], list(f[11:19]), f[19],
                        raw=bytes(raw[:REC_SIZE]))


def verify_record(key: bytes, raw: bytes) -> bool:
    return hmac.compare_digest(mac(key, raw[:REC_SIZE - MAC_SIZE]), raw[REC_SIZE - MAC_SIZE:REC_SIZE])


# ------------------------------------------------------------------------------------------ PLANT_STATE
@dataclass
class HSphere:
    c_b: tuple
    r: float
    v_b: tuple
    human_id: int
    kind: int


def pack_plant_state(key: bytes, *, n_joints: int, robot_id: int, flags: int, epoch: int, session_id: int, seq: int,
                     t_plant_ns: int, plant_step: int, q, dq, tau_applied, ft_force_b, ft_torque_b, skin_normal_b,
                     sensor_ok: int, spheres: list[HSphere], record: bytes | None) -> bytes:
    # The caller sets PS_HAS_POLICY_RECORD explicitly (the §3.10 golden vector embeds a record with
    # flags == 0, so this function must not set it implicitly to stay byte-exact).
    hdr = header(MSG_PLANT_STATE, n_joints, robot_id, flags, epoch, session_id, seq)
    body = struct.pack(PS_BODY, t_plant_ns, plant_step, *_pad8(q, n_joints), *_pad8(dq, n_joints),
                       *_pad8(tau_applied, n_joints), *[float(x) for x in ft_force_b],
                       *[float(x) for x in ft_torque_b], *[float(x) for x in skin_normal_b],
                       sensor_ok, len(spheres), 0)
    sph = b"".join(struct.pack(HSPHERE, *[float(x) for x in s.c_b], float(s.r), *[float(x) for x in s.v_b],
                               int(s.human_id), int(s.kind), 0) for s in spheres[:MAX_SPHERES])
    sph += bytes(32 * (MAX_SPHERES - min(len(spheres), MAX_SPHERES)))
    rec = record if record is not None else bytes(REC_SIZE)
    frame = hdr + body + sph + rec
    return frame + mac(key, frame)


@dataclass
class PlantStateMsg:
    hdr: Header
    t_plant_ns: int
    plant_step: int
    q: list[float]
    dq: list[float]
    tau_applied: list[float]
    ft_force_b: list[float]
    ft_torque_b: list[float]
    skin_normal_b: list[float]
    sensor_ok: int
    spheres: list[HSphere]
    record: bytes | None


def unpack_plant_state(frame: bytes) -> PlantStateMsg:
    h = parse_header(frame)
    f = struct.unpack_from(PS_BODY, frame, HDR_SIZE)
    n_sph = f[36]
    sph = []
    for i in range(min(n_sph, MAX_SPHERES)):
        s = struct.unpack_from(HSPHERE, frame, 192 + 32 * i)
        sph.append(HSphere(tuple(s[0:3]), s[3], tuple(s[4:7]), s[7], s[8]))
    rec = bytes(frame[704:816]) if h.flags & PS_HAS_POLICY_RECORD else None
    # (callers that need the raw slot regardless of the flag can read frame[704:816])
    return PlantStateMsg(h, f[0], f[1], list(f[2:10]), list(f[10:18]), list(f[18:26]), list(f[26:29]),
                         list(f[29:32]), list(f[32:35]), f[35], sph, rec)


# ------------------------------------------------------------------------------------------ SAFE_CMD
@dataclass
class SafeCmd:
    hdr: Header
    ack_plant_seq: int
    t_plant_ns_echo: int
    policy_seq_applied: int
    tick: int
    tau_safe: list[float]
    tau_ai_seen: list[float]
    h_joint: list[float]
    speed_scale: float
    h_min_staff_m: float
    h_min_head_m: float
    force_limit_n: float
    task_residual: float
    reasons: int
    clamp: list[int]
    state: int
    role: int
    stop_cat: int
    out_flags: int
    controller_pid: int

    @property
    def state_name(self) -> str:
        return STATE_NAMES.get(self.state, "UNKNOWN")

    @property
    def role_name(self) -> str:
        return ROLE_NAMES.get(self.role, "NONE")

    @property
    def reason_names(self) -> list[str]:
        return [n for i, n in enumerate(REASON_BITS) if self.reasons >> i & 1]


def pack_safe_cmd(key: bytes, *, n_joints: int, robot_id: int, epoch: int, session_id: int, seq: int,
                  ack_plant_seq: int, t_plant_ns_echo: int, policy_seq_applied: int, tick: int, tau_safe,
                  tau_ai_seen, h_joint, speed_scale: float, h_min_staff_m: float, h_min_head_m: float,
                  force_limit_n: float, task_residual: float, reasons: int, clamp, state: int, role: int,
                  stop_cat: int, out_flags: int, controller_pid: int) -> bytes:
    hdr = header(MSG_SAFE_CMD, n_joints, robot_id, 0, epoch, session_id, seq)
    cl = [int(x) for x in list(clamp)[:n_joints]] + [0] * (MAX_JOINTS - min(len(list(clamp)), n_joints))
    body = struct.pack(SC_BODY, ack_plant_seq, t_plant_ns_echo, policy_seq_applied, tick,
                       *_pad8(tau_safe, n_joints), *_pad8(tau_ai_seen, n_joints), *_pad8(h_joint, n_joints),
                       speed_scale, h_min_staff_m, h_min_head_m, force_limit_n, task_residual, reasons,
                       *cl, state, role, stop_cat, out_flags, controller_pid)
    frame = hdr + body
    return frame + mac(key, frame)


def unpack_safe_cmd(frame: bytes) -> SafeCmd:
    h = parse_header(frame)
    f = struct.unpack_from(SC_BODY, frame, HDR_SIZE)
    return SafeCmd(h, f[0], f[1], f[2], f[3], list(f[4:12]), list(f[12:20]), list(f[20:28]), f[28], f[29], f[30],
                   f[31], f[32], f[33], list(f[34:42]), f[42], f[43], f[44], f[45], f[46])


# ------------------------------------------------------------------------------------------ others
def pack_estop(key: bytes, *, n_joints: int, robot_id: int, session_id: int, seq: int, reason: int,
               t_wall_ns: int) -> bytes:
    frame = header(MSG_ESTOP_LATCH, n_joints, robot_id, 0, 0, session_id, seq) + struct.pack(ES_BODY, 1, reason,
                                                                                              t_wall_ns)
    return frame + mac(key, frame)


def pack_obs(key: bytes, *, n_joints: int, robot_id: int, twin_u: bool, session_id: int, seq: int,
             t_plant_ns: int, plant_step: int, qnx_state: int, obs) -> bytes:
    o = [float(x) for x in obs][:48]
    hdr = header(MSG_OBS, n_joints, robot_id, OBS_TWIN_U if twin_u else 0, 0, session_id, seq)
    frame = hdr + struct.pack(OBS_BODY, t_plant_ns, plant_step, len(o), qnx_state, 0, *(o + [0.0] * (48 - len(o))))
    return frame + mac(key, frame)


def unpack_obs(frame: bytes):
    h = parse_header(frame)
    f = struct.unpack_from(OBS_BODY, frame, HDR_SIZE)
    return h, f[0], f[1], f[2], f[3], list(f[5:5 + f[2]])


def pack_policy_reply(key_u: bytes, *, n_joints: int, robot_id: int, policy_session: int, policy_seq: int,
                      record: bytes) -> bytes:
    frame = header(MSG_POLICY_REPLY, n_joints, robot_id, 0, 0, policy_session, policy_seq) + record
    return frame + mac(key_u, frame)


def open_frame(msg_type: int, key: bytes, frame: bytes, *, n_joints: int | None = None,
               robot_id: int | None = None) -> Header:
    """Structural checks + MAC, in the order of contract §3.9 (len, magic, version, type, njoints,
    robot, flags, mac). Raises WireError(reason)."""
    if len(frame) != SIZES[msg_type]:
        raise WireError("len", f"{len(frame)} != {SIZES[msg_type]}")
    h = parse_header(frame)
    if h.magic != MAGIC:
        raise WireError("magic")
    if h.version != VERSION:
        raise WireError("version")
    if h.msg_type != msg_type:
        raise WireError("type")
    if n_joints is not None and h.n_joints != n_joints:
        raise WireError("njoints")
    if robot_id is not None and h.robot_id != robot_id:
        raise WireError("robot")
    if h.flags & ~KNOWN_FLAGS[msg_type]:
        raise WireError("flags")
    if not hmac.compare_digest(mac(key, frame[:-MAC_SIZE]), frame[-MAC_SIZE:]):
        raise WireError("mac")
    return h


def finite(xs) -> bool:
    return all(math.isfinite(x) for x in xs)


@dataclass
class SeqTracker:
    """Strictly increasing seq per (session) for one peer; resets on a new session."""
    session: int = 0
    last: int = 0
    changes: int = 0
    _seen: set = field(default_factory=set)

    def accept(self, session: int, seq: int) -> bool:
        if session != self.session:
            self.session, self.last = session, 0
            self.changes += 1
        if seq <= self.last:
            return False
        self.last = seq
        return True
