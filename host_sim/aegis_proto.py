"""
Python mirror of the AEGIS wire protocols.

* **v1** (legacy, `shared/protocol.h`): two packed little-endian 56-byte packets with a CRC-32. Kept importable
  and unchanged for the variant-B take (contract §3.11): `pack_plant`, `unpack_cmd`, `CmdPacket`, ...
* **v2** (contract §3, C header `shared/aegis_proto_v2.h` owned by qnx-core): authenticated (HMAC-SHA256 truncated
  to 16 bytes, one key per message type), N-joint (<= 8), session/seq/epoch framed. Every layout below is declared
  once as a field table (`LAYOUTS`) from which the struct formats, sizes and offsets are derived, so the sync test
  (`tests/test_protocol_sync.py`) can compare names, offsets and sizes with both the C header and the contract.

Cross-checked against the C headers and docs/mega/CONTRACT.md by host_sim/tests/test_protocol_sync.py.
"""
from __future__ import annotations

import hashlib
import hmac
import math
import os
import stat
import struct
import zlib
from dataclasses import dataclass, field, replace
from enum import IntEnum
from pathlib import Path
from typing import Iterable, Sequence

AEGIS_MAGIC = 0xAE615800
AEGIS_VERSION = 1
CTRL_PORT = 5555

FLAG_POLICY_VALID = 0x0001
FLAG_FAULT_INJECTED = 0x0002

# ===================================================================================== protocol v1 (legacy)
# aegis_plant_packet_t: magic u32, version u16, flags u16, seq u64, host_ts u64,
#                       q[2] f32, dq[2] f32, tau_ai[2] f32, crc32 u32, reserved u32
PLANT_FMT = "<IHHQQ2f2f2fII"
# aegis_cmd_packet_t:   magic u32, version u16, state u16, seq u64, tick u64,
#                       tau_safe[2] f32, cbf_margin[2] f32, role u32, clamps u32, failovers u32, crc32 u32
CMD_FMT = "<IHHQQ2f2fIIII"
PLANT_SIZE = struct.calcsize(PLANT_FMT)
CMD_SIZE = struct.calcsize(CMD_FMT)
assert PLANT_SIZE == 56 and CMD_SIZE == 56
PLANT_CRC_OFFSET = 48
CMD_CRC_OFFSET = 52

STATE_NAMES = {0: "INIT", 1: "NOMINAL", 2: "CBF_CLAMPED", 3: "WATCHDOG", 4: "FAILOVER", 5: "ESTOP"}
ROLE_NAMES = {0: "NONE", 1: "PRIMARY", 2: "SHADOW"}


def crc32(data: bytes) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


def pack_plant(seq: int, ts_ns: int, q, dq, tau_ai, flags: int) -> bytes:
    body = struct.pack("<IHHQQ2f2f2f", AEGIS_MAGIC, AEGIS_VERSION, flags & 0xFFFF, seq, ts_ns,
                       q[0], q[1], dq[0], dq[1], tau_ai[0], tau_ai[1])
    return body + struct.pack("<II", crc32(body), 0)


@dataclass
class CmdPacket:
    state: int
    seq: int
    tick: int
    tau_safe: tuple[float, float]
    cbf_margin: tuple[float, float]
    role: int
    clamp_events: int
    failover_count: int

    @property
    def state_name(self) -> str:
        return STATE_NAMES.get(self.state, "UNKNOWN")

    @property
    def role_name(self) -> str:
        return ROLE_NAMES.get(self.role, "NONE")


def unpack_cmd(data: bytes) -> CmdPacket | None:
    """Validate size, magic, version and CRC32; returns None for anything invalid."""
    if len(data) != CMD_SIZE:
        return None
    f = struct.unpack(CMD_FMT, data)
    if f[0] != AEGIS_MAGIC or f[1] != AEGIS_VERSION:
        return None
    if crc32(data[:CMD_CRC_OFFSET]) != f[12]:
        return None
    return CmdPacket(state=f[2], seq=f[3], tick=f[4], tau_safe=(f[5], f[6]), cbf_margin=(f[7], f[8]),
                     role=f[9], clamp_events=f[10], failover_count=f[11])


def pack_cmd_for_test(state, seq, tick, tau_safe, margin, role, clamps, failovers) -> bytes:
    """Build a valid QNX->host packet (used by tests / the pure-Python reference target)."""
    body = struct.pack("<IHHQQ2f2fIII", AEGIS_MAGIC, AEGIS_VERSION, state, seq, tick,
                       tau_safe[0], tau_safe[1], margin[0], margin[1], role, clamps, failovers)
    return body + struct.pack("<I", crc32(body))


# ===================================================================================== protocol v2 (contract §3)
MAGIC_V2 = 0xAE615802            # bytes 02 58 61 ae
VERSION_V2 = 2
REC_MAGIC_P = 0xAE615850         # protected-twin policy record, signed with k2 (policy.key)
REC_MAGIC_U = 0xAE615855         # unprotected-twin policy record, signed with k6 (policy_u.key)
MAX_JOINTS = 8                   # AEGIS_MAX_JOINTS: wire joint arrays always have 8 slots
MAX_SPHERES = 16
OBS_MAX = 48                     # obs[48] slots in an OBS frame
MAC_SIZE = 16                    # HMAC-SHA256 truncated to 16 bytes
KEY_SIZE = 32


class MsgType(IntEnum):
    PLANT_STATE = 1
    SAFE_CMD = 2
    ESTOP_LATCH = 3
    OBS = 4
    POLICY_REPLY = 5


class RobotId(IntEnum):
    PLANAR2 = 1
    GEN3 = 2


ROBOT_NAMES = {RobotId.PLANAR2: "planar2", RobotId.GEN3: "gen3"}
ROBOT_IDS = {v: k for k, v in ROBOT_NAMES.items()}
ROBOT_N = {RobotId.PLANAR2: 2, RobotId.GEN3: 7}

# Header flags, per message type (§3.3). Unknown bits must be 0 (reject `flags`).
PS_FLAG_HAS_POLICY_RECORD = 1 << 0
PS_FLAG_FAULT_INJECTION_ACTIVE = 1 << 1     # informational only, never trusted
PS_FLAG_PAYLOAD_DECLARED = 1 << 2
OBS_FLAG_TWIN_U = 1 << 0
KNOWN_HEADER_FLAGS = {
    MsgType.PLANT_STATE: PS_FLAG_HAS_POLICY_RECORD | PS_FLAG_FAULT_INJECTION_ACTIVE | PS_FLAG_PAYLOAD_DECLARED,
    MsgType.SAFE_CMD: 0, MsgType.ESTOP_LATCH: 0, MsgType.OBS: OBS_FLAG_TWIN_U, MsgType.POLICY_REPLY: 0,
}
# Header `epoch` is meaningful only for SAFE_CMD (controller epoch) and PLANT_STATE (echo); "else 0".
EPOCH_ZERO_TYPES = (MsgType.ESTOP_LATCH, MsgType.OBS, MsgType.POLICY_REPLY)

# Policy record rflags (§3.5)
RF_VALID, RF_WARMING, RF_OOD, RF_SCRIPTED, RF_FAULT_INJECTION_ACTIVE = (1 << i for i in range(5))
KNOWN_RFLAGS = 0x1F
RFLAG_NAMES = ["VALID", "WARMING", "OOD", "SCRIPTED", "FAULT_INJECTION_ACTIVE"]

# PLANT_STATE sensor_ok bits
SENSOR_ENCODERS, SENSOR_HUMAN, SENSOR_FORCE_TORQUE = 1, 2, 4
KNOWN_SENSOR_OK = 0x7


class SphereKind(IntEnum):
    STAFF = 1
    PATIENT_BODY = 2
    PATIENT_HEAD = 3
    PATIENT_CONTACT_OK = 4


# SAFE_CMD per-joint clamp byte bits, out_flags bits, roles, stop categories (§3.6)
CLAMP_UPPER, CLAMP_LOWER, CLAMP_TORQUE_SAT, CLAMP_TASK_ROW = 1, 2, 4, 8
KNOWN_CLAMP_BITS = 0x0F
OUT_BRAKE_REQUEST, OUT_STO, OUT_INFEASIBLE, OUT_RECOVERY_RAMP = 1, 2, 4, 8
KNOWN_OUT_FLAGS = 0x0F


class Role(IntEnum):
    PRIMARY = 1
    SHADOW = 2


class StopCat(IntEnum):
    NONE = 0
    SS1 = 1
    SS2 = 2
    STO_BRAKE = 3


class EstopAction(IntEnum):
    LATCH = 1          # the only valid action; reset is never possible over UDP


class EstopReason(IntEnum):
    OPERATOR = 1
    DASHBOARD = 2
    PLANT_FAILSAFE = 3
    TEST = 4


class State(IntEnum):
    """§4.7 state codes. Names are exactly the JSON strings."""
    INIT = 0
    NOMINAL = 1
    CBF_CLAMPED = 2
    WATCHDOG = 3
    FAILOVER = 4
    ESTOP = 5
    SENSOR_FAULT = 6
    POLICY_FAULT = 7
    HUMAN_SLOW = 8
    PROTECTIVE_STOP = 9
    FORCE_LIMIT = 10
    RECOVERY = 11
    INFEASIBLE = 12


# Reported by priority, highest first (§4.7).
STATE_PRIORITY = (State.ESTOP, State.SENSOR_FAULT, State.POLICY_FAULT, State.WATCHDOG, State.PROTECTIVE_STOP,
                  State.FORCE_LIMIT, State.INFEASIBLE, State.RECOVERY, State.FAILOVER, State.HUMAN_SLOW,
                  State.CBF_CLAMPED, State.NOMINAL, State.INIT)
STATE_NAMES_V2 = {int(s): s.name for s in State}

# §4.8 reason bits (bit index -> name). JSON lists names, never numbers.
REASON_BITS = {
    0: "CLAMP_JOINT_POS", 1: "CLAMP_JOINT_VEL", 2: "TORQUE_SAT", 3: "HEAD_NOGO", 4: "PATIENT_BODY",
    5: "FORCE_SOFT", 6: "FORCE_HARD", 7: "SSM_SLOW", 8: "SSM_STOP", 9: "HUMAN_SENSOR_LOST", 10: "POLICY_STALE",
    11: "POLICY_NONFINITE", 12: "POLICY_SESSION_NEW", 13: "STATE_NONFINITE", 14: "STATE_IMPLAUSIBLE",
    15: "ESTOP_LATCHED", 16: "INFEASIBLE", 17: "RECOVERY_RAMP", 18: "PROMOTED", 19: "OOD_FLAG",
    20: "SCRIPTED_POLICY", 21: "PAYLOAD_DECLARED", 22: "FAULT_INJECTION_FLAG", 23: "PLANT_SESSION_CHANGED",
}
REASON_MASK = {name: 1 << bit for bit, name in REASON_BITS.items()}
KNOWN_REASONS = sum(REASON_MASK.values())
CLAMP_GLOW_REASONS = sum(1 << b for b in range(7))   # "a clamp glow is drawn only when bits 0-6 are set"


def reason_names(mask: int) -> list[str]:
    """u32 reasons -> list of names (ascending bit order). Unknown bits raise: they are a protocol error."""
    if mask & ~KNOWN_REASONS:
        raise ValueError(f"unknown reason bits 0x{mask & ~KNOWN_REASONS:08x}")
    return [n for b, n in REASON_BITS.items() if mask & (1 << b)]


def reasons_mask(names: Iterable[str]) -> int:
    m = 0
    for n in names:
        m |= REASON_MASK[n]
    return m


# Reject reason names == keys of status `rejects` (§4.10), in the receive-rule order of §3.9.
REJECT_KEYS = ("len", "magic", "version", "type", "njoints", "robot", "flags", "mac", "padding", "session",
               "peer", "replay", "seq_jump", "nonfinite", "implausible", "policy_mac", "policy_wrong_twin",
               "policy_session", "policy_stale", "estop_mac")
# Reasons used only by the plant-side SAFE_CMD receiver (§3.9 "plantd, SAFE_CMD"); not status keys.
PLANT_REJECT_KEYS = ("len", "magic", "version", "type", "njoints", "robot", "flags", "mac", "padding", "ack",
                     "epoch", "replay", "nonfinite", "tau_limit")


class ProtoError(ValueError):
    """A frame failed a receive rule. `reason` is one of REJECT_KEYS (or PLANT_REJECT_KEYS for plantd rules)."""

    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


# ------------------------------------------------------------------ layout tables (single source of offsets)
# (field name, struct code, count). Offsets/sizes are derived; the sync test compares them with C + contract.
LAYOUTS: dict[str, list[tuple[str, str, int]]] = {
    "header": [("magic", "I", 1), ("version", "B", 1), ("msg_type", "B", 1), ("n_joints", "B", 1),
               ("robot_id", "B", 1), ("flags", "I", 1), ("epoch", "I", 1), ("session_id", "Q", 1),
               ("seq", "Q", 1)],
    "hsphere": [("c_b", "f", 3), ("r", "f", 1), ("v_b", "f", 3), ("human_id", "H", 1), ("kind", "B", 1),
                ("reserved", "B", 1)],
    "policy_record": [("rec_magic", "I", 1), ("version", "B", 1), ("n_joints", "B", 1), ("rflags", "H", 1),
                      ("policy_session", "Q", 1), ("policy_seq", "Q", 1), ("plant_session", "Q", 1),
                      ("obs_seq", "Q", 1), ("t_obs_plant_ns", "Q", 1), ("model_hash32", "I", 1),
                      ("infer_us", "I", 1), ("tau_ai", "f", MAX_JOINTS), ("ood_score", "f", 1),
                      ("reserved", "I", 1), ("mac", "s", MAC_SIZE)],
    "plant_state": [("hdr", "header", 1), ("t_plant_ns", "Q", 1), ("plant_step", "Q", 1),
                    ("q", "f", MAX_JOINTS), ("dq", "f", MAX_JOINTS), ("tau_applied", "f", MAX_JOINTS),
                    ("ft_force_b", "f", 3), ("ft_torque_b", "f", 3), ("skin_normal_b", "f", 3),
                    ("sensor_ok", "I", 1), ("n_spheres", "I", 1), ("reserved0", "I", 1),
                    ("spheres", "hsphere", MAX_SPHERES), ("policy_record", "policy_record", 1),
                    ("mac", "s", MAC_SIZE)],
    "safe_cmd": [("hdr", "header", 1), ("ack_plant_seq", "Q", 1), ("t_plant_ns_echo", "Q", 1),
                 ("policy_seq_applied", "Q", 1), ("tick", "Q", 1), ("tau_safe", "f", MAX_JOINTS),
                 ("tau_ai_seen", "f", MAX_JOINTS), ("h_joint", "f", MAX_JOINTS), ("speed_scale", "f", 1),
                 ("h_min_staff_m", "f", 1), ("h_min_head_m", "f", 1), ("force_limit_n", "f", 1),
                 ("task_residual", "f", 1), ("reasons", "I", 1), ("clamp", "B", MAX_JOINTS), ("state", "B", 1),
                 ("role", "B", 1), ("stop_cat", "B", 1), ("out_flags", "B", 1), ("controller_pid", "I", 1),
                 ("mac", "s", MAC_SIZE)],
    "estop_latch": [("hdr", "header", 1), ("action", "I", 1), ("reason", "I", 1), ("t_wall_ns", "Q", 1),
                    ("mac", "s", MAC_SIZE)],
    "obs": [("hdr", "header", 1), ("t_plant_ns", "Q", 1), ("plant_step", "Q", 1), ("obs_dim", "H", 1),
            ("qnx_state", "B", 1), ("reserved", "B", 1), ("obs", "f", OBS_MAX), ("mac", "s", MAC_SIZE)],
    "policy_reply": [("hdr", "header", 1), ("policy_record", "policy_record", 1), ("mac", "s", MAC_SIZE)],
}
_SCALAR_SIZE = {"B": 1, "H": 2, "I": 4, "Q": 8, "f": 4, "s": 1}


def layout_size(name: str) -> int:
    total = 0
    for _f, code, count in LAYOUTS[name]:
        total += (layout_size(code) if code in LAYOUTS else _SCALAR_SIZE[code]) * count
    return total


def layout_offsets(name: str, flatten: bool = False, prefix: str = "") -> dict[str, int]:
    """Field -> byte offset. With flatten=True nested structs appear as 'hdr.seq', 'spheres[0].r', ...
    (array elements of nested structs only for index 0, the pattern C _Static_asserts use)."""
    out: dict[str, int] = {}
    off = 0
    for f, code, count in LAYOUTS[name]:
        out[prefix + f] = off
        if code in LAYOUTS:
            sub = layout_size(code)
            if flatten:
                inner = f"{prefix}{f}[0]." if count > 1 else f"{prefix}{f}."
                for k, v in layout_offsets(code, True, inner).items():
                    out[k] = off + v
            off += sub * count
        else:
            off += _SCALAR_SIZE[code] * count
    return out


def layout_format(name: str) -> str:
    """struct format (without '<') of a layout, nested structs inlined."""
    fmt = ""
    for _f, code, count in LAYOUTS[name]:
        if code in LAYOUTS:
            fmt += layout_format(code) * count
        elif code == "s":
            fmt += f"{count}s"
        else:
            fmt += f"{count}{code}" if count > 1 else code
    return fmt


HEADER_FMT = "<" + layout_format("header")
HSPHERE_FMT = "<" + layout_format("hsphere")
REC_BODY_FMT = "<" + layout_format("policy_record")[:-3]           # without the 16s mac
HEADER_SIZE = layout_size("header")                                  # 32
HSPHERE_SIZE = layout_size("hsphere")                                # 32
POLICY_RECORD_SIZE = layout_size("policy_record")                    # 112
PLANT_STATE_SIZE = layout_size("plant_state")                        # 832
SAFE_CMD_SIZE = layout_size("safe_cmd")                              # 216
ESTOP_LATCH_SIZE = layout_size("estop_latch")                        # 64
OBS_SIZE = layout_size("obs")                                        # 260
POLICY_REPLY_SIZE = layout_size("policy_reply")                      # 160
MSG_SIZE = {MsgType.PLANT_STATE: PLANT_STATE_SIZE, MsgType.SAFE_CMD: SAFE_CMD_SIZE,
            MsgType.ESTOP_LATCH: ESTOP_LATCH_SIZE, MsgType.OBS: OBS_SIZE, MsgType.POLICY_REPLY: POLICY_REPLY_SIZE}
MSG_LAYOUT = {MsgType.PLANT_STATE: "plant_state", MsgType.SAFE_CMD: "safe_cmd", MsgType.ESTOP_LATCH: "estop_latch",
              MsgType.OBS: "obs", MsgType.POLICY_REPLY: "policy_reply"}
# key name (file <name>.key) that signs each message type (§3.2)
MSG_KEY = {MsgType.PLANT_STATE: "plant", MsgType.SAFE_CMD: "cmd", MsgType.ESTOP_LATCH: "estop",
           MsgType.OBS: "obs", MsgType.POLICY_REPLY: "policy_u"}
for _n, _sz in (("header", 32), ("hsphere", 32), ("policy_record", 112), ("plant_state", 832), ("safe_cmd", 216),
                ("estop_latch", 64), ("obs", 260), ("policy_reply", 160)):
    assert layout_size(_n) == _sz, (_n, layout_size(_n))
    assert struct.calcsize("<" + layout_format(_n)) == _sz, _n


def obs_dim_for(n: int) -> int:
    """aegis.obs.v1: obs_dim = 4n + 12."""
    return 4 * n + 12


# ------------------------------------------------------------------ crypto + keys
KEY_NAMES = ("plant", "policy", "cmd", "estop", "obs", "policy_u")


def hmac_sha256(key: bytes, data: bytes) -> bytes:
    """Full 32-byte HMAC-SHA256 (any key length; RFC 4231 test surface)."""
    return hmac.new(key, data, hashlib.sha256).digest()


def mac16(key: bytes, data: bytes) -> bytes:
    """HMAC-SHA256(key, data)[0:16] with a 32-byte AEGIS key."""
    if len(key) != KEY_SIZE:
        raise ValueError(f"key must be {KEY_SIZE} bytes, got {len(key)}")
    return hmac_sha256(key, data)[:MAC_SIZE]


def key_fp(key: bytes) -> str:
    """Key fingerprint: first 8 hex chars of sha256(key). The only thing about a key that may be logged."""
    return hashlib.sha256(key).hexdigest()[:8]


class KeyLoadError(RuntimeError):
    pass


def load_keys(key_dir: str | os.PathLike, names: Sequence[str]) -> dict[str, bytes]:
    """Load `<name>.key` (32 raw bytes) for each requested name.

    Least privilege: load only the names a process needs (plantd never asks for `policy`). Refuses (like the
    controllers) a missing file, a file that is not exactly 32 bytes, a file or directory that is group/world
    accessible, a symlink, or an unknown name. Error messages carry paths and fingerprints only, never key bytes.
    """
    d = Path(key_dir)
    try:
        dst = os.stat(d)
    except FileNotFoundError:
        raise KeyLoadError(f"key dir {d} does not exist") from None
    if not stat.S_ISDIR(dst.st_mode):
        raise KeyLoadError(f"key dir {d} is not a directory")
    if dst.st_mode & 0o077:
        raise KeyLoadError(f"key dir {d} has mode {oct(dst.st_mode & 0o777)}; must not be group/world accessible")
    out: dict[str, bytes] = {}
    for name in names:
        if name not in KEY_NAMES:
            raise KeyLoadError(f"unknown key name {name!r}; expected one of {KEY_NAMES}")
        path = d / f"{name}.key"
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except FileNotFoundError:
            raise KeyLoadError(f"key file {path} missing") from None
        except OSError as e:
            raise KeyLoadError(f"key file {path}: {e.strerror}") from None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise KeyLoadError(f"key file {path} is not a regular file")
            if st.st_mode & 0o077:
                raise KeyLoadError(f"key file {path} has mode {oct(st.st_mode & 0o777)}; must be 0600")
            data = os.read(fd, KEY_SIZE + 1)
        finally:
            os.close(fd)
        if len(data) != KEY_SIZE:
            raise KeyLoadError(f"key file {path} is {len(data)} bytes, expected {KEY_SIZE}")
        out[name] = data
    return out


def write_key(path: str | os.PathLike, key: bytes | None = None) -> str:
    """Create a 0600 key file (exclusive create; never overwrites). Returns the fingerprint. For tests/tools."""
    key = os.urandom(KEY_SIZE) if key is None else key
    if len(key) != KEY_SIZE:
        raise ValueError("key must be 32 bytes")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.write(fd, key)
    finally:
        os.close(fd)
    return key_fp(key)


# ------------------------------------------------------------------ dataclasses
def _pad(values: Sequence[float] | None, size: int, n: int | None = None, what: str = "array") -> tuple:
    vals = tuple(values) if values is not None else ()
    if len(vals) > size:
        raise ValueError(f"{what}: {len(vals)} values > {size} slots")
    if n is not None and len(vals) > n and any(float(v) != 0.0 for v in vals[n:]):
        raise ValueError(f"{what}: non-zero value in a slot >= n_joints={n}")
    if n is not None:
        vals = vals[:n]                     # padding is written as exactly 0 (never -0.0)
    return vals + (0,) * (size - len(vals))


@dataclass
class Header:
    msg_type: int
    n_joints: int
    robot_id: int
    session_id: int
    seq: int
    flags: int = 0
    epoch: int = 0
    magic: int = MAGIC_V2
    version: int = VERSION_V2

    def pack(self) -> bytes:
        return struct.pack(HEADER_FMT, self.magic, self.version, self.msg_type, self.n_joints, self.robot_id,
                           self.flags, self.epoch, self.session_id, self.seq)

    @classmethod
    def unpack(cls, b: bytes) -> "Header":
        if len(b) < HEADER_SIZE:
            raise ProtoError("len", f"{len(b)} < header {HEADER_SIZE}")
        m, v, t, n, r, fl, ep, sid, seq = struct.unpack_from(HEADER_FMT, b, 0)
        return cls(msg_type=t, n_joints=n, robot_id=r, session_id=sid, seq=seq, flags=fl, epoch=ep, magic=m,
                   version=v)


@dataclass
class HSphere:
    c_b: tuple = (0.0, 0.0, 0.0)
    r: float = 0.0
    v_b: tuple = (0.0, 0.0, 0.0)
    human_id: int = 0
    kind: int = 0
    reserved: int = 0

    def pack(self) -> bytes:
        return struct.pack(HSPHERE_FMT, *self.c_b, self.r, *self.v_b, self.human_id, self.kind, self.reserved)

    @classmethod
    def unpack(cls, b: bytes, off: int = 0) -> "HSphere":
        f = struct.unpack_from(HSPHERE_FMT, b, off)
        return cls(c_b=tuple(f[0:3]), r=f[3], v_b=tuple(f[4:7]), human_id=f[7], kind=f[8], reserved=f[9])


@dataclass
class PolicyRecord:
    """§3.5. `tau_ai` is padded to 8 slots on pack. `mac` is filled by seal_record()/unpack_policy_record()."""
    n_joints: int
    policy_session: int
    policy_seq: int
    plant_session: int
    obs_seq: int
    t_obs_plant_ns: int
    tau_ai: Sequence[float]
    rflags: int = RF_VALID
    model_hash32: int = 0
    infer_us: int = 0
    ood_score: float = 0.0
    rec_magic: int = REC_MAGIC_P
    version: int = VERSION_V2
    reserved: int = 0
    mac: bytes = b""

    @property
    def twin(self) -> str:
        return {REC_MAGIC_P: "P", REC_MAGIC_U: "U"}.get(self.rec_magic, "?")

    @property
    def flag_names(self) -> list[str]:
        return [n for i, n in enumerate(RFLAG_NAMES) if self.rflags & (1 << i)]


def pack_policy_record(rec: PolicyRecord) -> bytes:
    """96-byte record body (everything before the mac)."""
    tau = _pad(rec.tau_ai, MAX_JOINTS, rec.n_joints, "tau_ai")
    return struct.pack(REC_BODY_FMT, rec.rec_magic, rec.version, rec.n_joints, rec.rflags, rec.policy_session,
                       rec.policy_seq, rec.plant_session, rec.obs_seq, rec.t_obs_plant_ns, rec.model_hash32,
                       rec.infer_us, *tau, rec.ood_score, rec.reserved)


def seal_record(key: bytes, body: bytes) -> bytes:
    if len(body) != POLICY_RECORD_SIZE - MAC_SIZE:
        raise ValueError(f"record body must be {POLICY_RECORD_SIZE - MAC_SIZE} bytes, got {len(body)}")
    return body + mac16(key, body)


def unpack_policy_record(b: bytes, off: int = 0) -> PolicyRecord:
    f = struct.unpack_from(REC_BODY_FMT, b, off)
    return PolicyRecord(rec_magic=f[0], version=f[1], n_joints=f[2], rflags=f[3], policy_session=f[4],
                        policy_seq=f[5], plant_session=f[6], obs_seq=f[7], t_obs_plant_ns=f[8], model_hash32=f[9],
                        infer_us=f[10], tau_ai=tuple(f[11:19]), ood_score=f[19], reserved=f[20],
                        mac=bytes(b[off + POLICY_RECORD_SIZE - MAC_SIZE: off + POLICY_RECORD_SIZE]))


@dataclass
class PlantState:
    hdr: Header
    t_plant_ns: int
    plant_step: int
    q: Sequence[float]
    dq: Sequence[float]
    tau_applied: Sequence[float] = ()
    ft_force_b: tuple = (0.0, 0.0, 0.0)
    ft_torque_b: tuple = (0.0, 0.0, 0.0)
    skin_normal_b: tuple = (0.0, 0.0, 0.0)
    sensor_ok: int = KNOWN_SENSOR_OK
    spheres: Sequence[HSphere] = ()
    policy_record: bytes = b""          # 112 sealed bytes embedded verbatim, b"" = none (sent as zeros)
    n_spheres: int | None = None        # defaults to len(spheres)
    reserved0: int = 0
    mac: bytes = b""


@dataclass
class SafeCmd:
    hdr: Header
    ack_plant_seq: int
    t_plant_ns_echo: int
    policy_seq_applied: int
    tick: int
    tau_safe: Sequence[float]
    tau_ai_seen: Sequence[float] = ()
    h_joint: Sequence[float] = ()
    speed_scale: float = 1.0
    h_min_staff_m: float = 99.0
    h_min_head_m: float = 99.0
    force_limit_n: float = 0.0
    task_residual: float = 0.0
    reasons: int = 0
    clamp: Sequence[int] = ()
    state: int = State.INIT
    role: int = Role.PRIMARY
    stop_cat: int = StopCat.NONE
    out_flags: int = 0
    controller_pid: int = 0
    mac: bytes = b""

    @property
    def state_name(self) -> str:
        return STATE_NAMES_V2.get(self.state, "UNKNOWN")

    @property
    def reason_names(self) -> list[str]:
        return reason_names(self.reasons)


@dataclass
class EstopLatch:
    hdr: Header
    reason: int = EstopReason.OPERATOR
    t_wall_ns: int = 0
    action: int = EstopAction.LATCH
    mac: bytes = b""


@dataclass
class Obs:
    hdr: Header
    t_plant_ns: int
    plant_step: int
    obs: Sequence[float]
    obs_dim: int | None = None          # defaults to len(obs)
    qnx_state: int = 0
    reserved: int = 0
    mac: bytes = b""


@dataclass
class PolicyReply:
    hdr: Header
    policy_record: bytes                # 112 sealed bytes (P: k2, U: k6)
    mac: bytes = b""


# ------------------------------------------------------------------ pack (body without mac) / unpack (whole frame)
_PS_BODY_FMT = "<QQ8f8f8f3f3f3fIII"
_SC_BODY_FMT = "<QQQQ8f8f8ffffffI8BBBBBI"
_ES_BODY_FMT = "<IIQ"
_OBS_BODY_FMT = "<QQHBB48f"


def _check_hdr_type(h: Header, t: MsgType):
    if h.msg_type != t:
        raise ValueError(f"header msg_type {h.msg_type} != {int(t)}")


def pack_plant_state(ps: PlantState) -> bytes:
    h = ps.hdr
    _check_hdr_type(h, MsgType.PLANT_STATE)
    n = h.n_joints
    spheres = list(ps.spheres)
    if len(spheres) > MAX_SPHERES:
        raise ValueError(f"{len(spheres)} spheres > {MAX_SPHERES}")
    nsph = len(spheres) if ps.n_spheres is None else ps.n_spheres
    rec = ps.policy_record or bytes(POLICY_RECORD_SIZE)
    if len(rec) != POLICY_RECORD_SIZE:
        raise ValueError(f"policy_record must be {POLICY_RECORD_SIZE} bytes")
    body = struct.pack(_PS_BODY_FMT, ps.t_plant_ns, ps.plant_step, *_pad(ps.q, MAX_JOINTS, n, "q"),
                       *_pad(ps.dq, MAX_JOINTS, n, "dq"), *_pad(ps.tau_applied, MAX_JOINTS, n, "tau_applied"),
                       *ps.ft_force_b, *ps.ft_torque_b, *ps.skin_normal_b, ps.sensor_ok, nsph, ps.reserved0)
    sph = b"".join(s.pack() for s in spheres) + bytes(HSPHERE_SIZE * (MAX_SPHERES - len(spheres)))
    return h.pack() + body + sph + rec


def unpack_plant_state(b: bytes) -> PlantState:
    _need(b, PLANT_STATE_SIZE)
    f = struct.unpack_from(_PS_BODY_FMT, b, HEADER_SIZE)
    nsph = f[36]
    off = layout_offsets("plant_state")["spheres"]
    spheres = [HSphere.unpack(b, off + i * HSPHERE_SIZE) for i in range(min(nsph, MAX_SPHERES))]
    roff = layout_offsets("plant_state")["policy_record"]
    return PlantState(hdr=Header.unpack(b), t_plant_ns=f[0], plant_step=f[1], q=tuple(f[2:10]),
                      dq=tuple(f[10:18]), tau_applied=tuple(f[18:26]), ft_force_b=tuple(f[26:29]),
                      ft_torque_b=tuple(f[29:32]), skin_normal_b=tuple(f[32:35]), sensor_ok=f[35],
                      spheres=spheres, n_spheres=nsph, reserved0=f[37],
                      policy_record=bytes(b[roff:roff + POLICY_RECORD_SIZE]), mac=bytes(b[-MAC_SIZE:]))


def pack_safe_cmd(sc: SafeCmd) -> bytes:
    h = sc.hdr
    _check_hdr_type(h, MsgType.SAFE_CMD)
    n = h.n_joints
    body = struct.pack(_SC_BODY_FMT, sc.ack_plant_seq, sc.t_plant_ns_echo, sc.policy_seq_applied, sc.tick,
                       *_pad(sc.tau_safe, MAX_JOINTS, n, "tau_safe"),
                       *_pad(sc.tau_ai_seen, MAX_JOINTS, n, "tau_ai_seen"),
                       *_pad(sc.h_joint, MAX_JOINTS, n, "h_joint"), sc.speed_scale, sc.h_min_staff_m,
                       sc.h_min_head_m, sc.force_limit_n, sc.task_residual, sc.reasons,
                       *_pad(sc.clamp, MAX_JOINTS, n, "clamp"), sc.state, sc.role, sc.stop_cat, sc.out_flags,
                       sc.controller_pid)
    return h.pack() + body


def unpack_safe_cmd(b: bytes) -> SafeCmd:
    _need(b, SAFE_CMD_SIZE)
    f = struct.unpack_from(_SC_BODY_FMT, b, HEADER_SIZE)
    return SafeCmd(hdr=Header.unpack(b), ack_plant_seq=f[0], t_plant_ns_echo=f[1], policy_seq_applied=f[2],
                   tick=f[3], tau_safe=tuple(f[4:12]), tau_ai_seen=tuple(f[12:20]), h_joint=tuple(f[20:28]),
                   speed_scale=f[28], h_min_staff_m=f[29], h_min_head_m=f[30], force_limit_n=f[31],
                   task_residual=f[32], reasons=f[33], clamp=tuple(f[34:42]), state=f[42], role=f[43],
                   stop_cat=f[44], out_flags=f[45], controller_pid=f[46], mac=bytes(b[-MAC_SIZE:]))


def pack_estop_latch(es: EstopLatch) -> bytes:
    _check_hdr_type(es.hdr, MsgType.ESTOP_LATCH)
    return es.hdr.pack() + struct.pack(_ES_BODY_FMT, es.action, es.reason, es.t_wall_ns)


def unpack_estop_latch(b: bytes) -> EstopLatch:
    _need(b, ESTOP_LATCH_SIZE)
    a, r, t = struct.unpack_from(_ES_BODY_FMT, b, HEADER_SIZE)
    return EstopLatch(hdr=Header.unpack(b), action=a, reason=r, t_wall_ns=t, mac=bytes(b[-MAC_SIZE:]))


def pack_obs(o: Obs) -> bytes:
    _check_hdr_type(o.hdr, MsgType.OBS)
    vals = _pad(o.obs, OBS_MAX, None, "obs")
    dim = len(tuple(o.obs)) if o.obs_dim is None else o.obs_dim
    return o.hdr.pack() + struct.pack(_OBS_BODY_FMT, o.t_plant_ns, o.plant_step, dim, o.qnx_state, o.reserved,
                                      *vals)


def unpack_obs(b: bytes) -> Obs:
    _need(b, OBS_SIZE)
    f = struct.unpack_from(_OBS_BODY_FMT, b, HEADER_SIZE)
    return Obs(hdr=Header.unpack(b), t_plant_ns=f[0], plant_step=f[1], obs_dim=f[2], qnx_state=f[3],
               reserved=f[4], obs=tuple(f[5:5 + OBS_MAX]), mac=bytes(b[-MAC_SIZE:]))


def pack_policy_reply(pr: PolicyReply) -> bytes:
    _check_hdr_type(pr.hdr, MsgType.POLICY_REPLY)
    if len(pr.policy_record) != POLICY_RECORD_SIZE:
        raise ValueError(f"policy_record must be {POLICY_RECORD_SIZE} bytes")
    return pr.hdr.pack() + pr.policy_record


def unpack_policy_reply(b: bytes) -> PolicyReply:
    _need(b, POLICY_REPLY_SIZE)
    return PolicyReply(hdr=Header.unpack(b), policy_record=bytes(b[HEADER_SIZE:HEADER_SIZE + POLICY_RECORD_SIZE]),
                       mac=bytes(b[-MAC_SIZE:]))


def _need(b: bytes, size: int):
    if len(b) != size:
        raise ProtoError("len", f"{len(b)} != {size}")


PACK = {MsgType.PLANT_STATE: pack_plant_state, MsgType.SAFE_CMD: pack_safe_cmd,
        MsgType.ESTOP_LATCH: pack_estop_latch, MsgType.OBS: pack_obs, MsgType.POLICY_REPLY: pack_policy_reply}
UNPACK = {MsgType.PLANT_STATE: unpack_plant_state, MsgType.SAFE_CMD: unpack_safe_cmd,
          MsgType.ESTOP_LATCH: unpack_estop_latch, MsgType.OBS: unpack_obs, MsgType.POLICY_REPLY: unpack_policy_reply}


def seal(msg_type: int, key: bytes, body: bytes) -> bytes:
    """Append the 16-byte MAC to a packed body (`len == size - 16`, header msg_type must match)."""
    t = MsgType(msg_type)
    if len(body) != MSG_SIZE[t] - MAC_SIZE:
        raise ValueError(f"{t.name} body must be {MSG_SIZE[t] - MAC_SIZE} bytes, got {len(body)}")
    if body[5] != t:
        raise ValueError(f"header msg_type {body[5]} != {t.name}")
    return bytes(body) + mac16(key, body)


def pack_sealed(msg, key: bytes) -> bytes:
    """Convenience: pack any v2 message dataclass and seal it with `key`."""
    t = MsgType(msg.hdr.msg_type)
    return seal(t, key, PACK[t](msg))


# ------------------------------------------------------------------ validation (stateless, §3.9 order)
def _all_finite(vals: Iterable[float]) -> bool:
    return all(math.isfinite(v) for v in vals)


def _zero(vals: Iterable[float]) -> bool:
    # exactly 0.0 (-0.0 has the sign bit set; it is not "exactly 0.0f" on the wire)
    return all(struct.pack("<f", v) == b"\0\0\0\0" if isinstance(v, float) else v == 0 for v in vals)


_SPHERE_KINDS = frozenset(int(k) for k in SphereKind)


def _check_padding(t: MsgType, m, n: int):
    """Unused joint slots exactly 0.0f, reserved fields 0, unused spheres all-zero (§0.5, §3.4-3.8)."""
    def bad(what):
        raise ProtoError("padding", what)
    if t == MsgType.PLANT_STATE:
        for nm in ("q", "dq", "tau_applied"):
            if not _zero(getattr(m, nm)[n:]):
                bad(f"{nm}[{n}:] not zero")
        if m.reserved0 != 0:
            bad("reserved0")
        if m.n_spheres > MAX_SPHERES:
            bad(f"n_spheres {m.n_spheres} > {MAX_SPHERES}")
        if m.sensor_ok & ~KNOWN_SENSOR_OK:
            bad("sensor_ok unknown bits")
        for s in m.spheres:
            if s.reserved != 0:
                bad("hsphere.reserved")
            if s.kind not in _SPHERE_KINDS:
                bad(f"hsphere.kind {s.kind}")
        off = layout_offsets("plant_state")["spheres"] + HSPHERE_SIZE * m.n_spheres
        end = layout_offsets("plant_state")["policy_record"]
        if m._raw[off:end].count(0) != end - off:
            bad("unused hsphere entries not all-zero")
        if not (m.hdr.flags & PS_FLAG_HAS_POLICY_RECORD):
            if m.policy_record.count(0) != POLICY_RECORD_SIZE:
                bad("policy_record present but HAS_POLICY_RECORD clear")
        else:   # structural record rules are checked with the frame (before the record's own MAC), as qnx-core does
            rec = unpack_policy_record(m.policy_record)
            if rec.reserved != 0 or rec.rflags & ~KNOWN_RFLAGS or not _zero(rec.tau_ai[n:]):
                bad("embedded policy record reserved/rflags/tau_ai padding")
    elif t == MsgType.SAFE_CMD:
        for nm in ("tau_safe", "tau_ai_seen", "h_joint", "clamp"):
            if not _zero(getattr(m, nm)[n:]):
                bad(f"{nm}[{n}:] not zero")
        if any(c & ~KNOWN_CLAMP_BITS for c in m.clamp):
            bad("clamp unknown bits")
        if m.out_flags & ~KNOWN_OUT_FLAGS or m.reasons & ~KNOWN_REASONS:
            bad("out_flags/reasons unknown bits")
        if m.state not in STATE_NAMES_V2 or m.role not in (1, 2) or m.stop_cat not in (0, 1, 2, 3):
            bad("state/role/stop_cat out of range")
    elif t == MsgType.ESTOP_LATCH:
        if m.action != EstopAction.LATCH or m.reason not in (1, 2, 3, 4):
            bad("action/reason out of range")
    elif t == MsgType.OBS:
        if m.reserved != 0 or m.obs_dim > OBS_MAX:
            bad("obs reserved/obs_dim")
        if not _zero(m.obs[m.obs_dim:]):
            bad(f"obs[{m.obs_dim}:] not zero")


def _check_record_padding(rec: PolicyRecord):
    if rec.reserved != 0 or not _zero(rec.tau_ai[rec.n_joints:]):
        raise ProtoError("padding", "policy record reserved/tau_ai padding")


def _check_finite(t: MsgType, m):
    if t == MsgType.PLANT_STATE:
        vals = list(m.q) + list(m.dq) + list(m.tau_applied) + list(m.ft_force_b) + list(m.ft_torque_b) \
            + list(m.skin_normal_b)
        for s in m.spheres:
            vals += list(s.c_b) + [s.r] + list(s.v_b)
    elif t == MsgType.SAFE_CMD:
        vals = list(m.tau_safe) + list(m.tau_ai_seen) + list(m.h_joint) + [m.speed_scale, m.h_min_staff_m,
                                                                          m.h_min_head_m, m.force_limit_n,
                                                                          m.task_residual]
    elif t == MsgType.OBS:
        vals = list(m.obs)
    else:
        vals = []
    if not _all_finite(vals):
        raise ProtoError("nonfinite", "non-finite float")


def open_(msg_type: int, key: bytes, frame: bytes, *, expect_n: int | None = None,
          expect_robot: int | None = None, check_finite: bool = False):
    """Validate + authenticate + unpack one frame. Order (§3.9): len -> magic -> version -> type ->
    njoints/robot -> flags -> mac -> padding [-> nonfinite if check_finite]. Raises ProtoError(reason).

    Stateless: session pinning, replay and plausibility need the stateful receivers below. The embedded policy
    record of a PLANT_STATE/POLICY_REPLY is *not* authenticated here (use open_record with k2/k6).
    """
    t = MsgType(msg_type)
    frame = bytes(frame)
    if len(frame) != MSG_SIZE[t]:
        raise ProtoError("len", f"{len(frame)} != {MSG_SIZE[t]}")
    h = Header.unpack(frame)
    if h.magic != MAGIC_V2:
        raise ProtoError("magic", f"0x{h.magic:08x}")
    if h.version != VERSION_V2:
        raise ProtoError("version", str(h.version))
    if h.msg_type != t:
        raise ProtoError("type", f"{h.msg_type} != {int(t)}")
    if not 1 <= h.n_joints <= MAX_JOINTS or (expect_n is not None and h.n_joints != expect_n):
        raise ProtoError("njoints", str(h.n_joints))
    if h.robot_id not in ROBOT_NAMES or (expect_robot is not None and h.robot_id != expect_robot) \
            or ROBOT_N[RobotId(h.robot_id)] != h.n_joints:
        raise ProtoError("robot", f"robot_id {h.robot_id} n {h.n_joints}")
    if h.flags & ~KNOWN_HEADER_FLAGS[t]:
        raise ProtoError("flags", f"0x{h.flags:08x}")
    if not hmac.compare_digest(mac16(key, frame[:-MAC_SIZE]), frame[-MAC_SIZE:]):
        raise ProtoError("estop_mac" if t == MsgType.ESTOP_LATCH else "mac")
    m = UNPACK[t](frame)
    m._raw = frame
    if t in EPOCH_ZERO_TYPES and h.epoch != 0:
        raise ProtoError("padding", "epoch must be 0 for this type")
    _check_padding(t, m, h.n_joints)
    if t == MsgType.POLICY_REPLY:
        rec = unpack_policy_record(m.policy_record)
        if rec.n_joints != h.n_joints:
            raise ProtoError("njoints", "record n_joints != header n_joints")
    if check_finite:
        _check_finite(t, m)
    return m


def open_record(key: bytes, rec: bytes, *, twin: str = "P", expect_n: int | None = None) -> PolicyRecord:
    """Authenticate an embedded 112-byte policy record. Reasons: policy_wrong_twin (magic of the other twin or
    garbage), padding (version/n/reserved), policy_mac. P records are signed with k2, U records with k6."""
    rec = bytes(rec)
    if len(rec) != POLICY_RECORD_SIZE:
        raise ProtoError("len", f"record {len(rec)} != {POLICY_RECORD_SIZE}")
    r = unpack_policy_record(rec)
    want = REC_MAGIC_P if twin == "P" else REC_MAGIC_U
    if r.rec_magic != want:
        raise ProtoError("policy_wrong_twin", f"rec_magic 0x{r.rec_magic:08x}")
    if r.version != VERSION_V2 or not 1 <= r.n_joints <= MAX_JOINTS or (
            expect_n is not None and r.n_joints != expect_n):
        raise ProtoError("njoints" if r.version == VERSION_V2 else "version", "record version/n_joints")
    if not hmac.compare_digest(mac16(key, rec[:-MAC_SIZE]), rec[-MAC_SIZE:]):
        raise ProtoError("policy_mac")
    if r.rflags & ~KNOWN_RFLAGS:
        raise ProtoError("flags", f"record rflags 0x{r.rflags:04x}")
    _check_record_padding(r)
    return r


# ------------------------------------------------------------------ stateful reference receivers (§3.9)
@dataclass
class RxLimits:
    """Plausibility envelope for the QNX PLANT_STATE rules: |q| <= q_hard+0.2, |dq| <= 3*dq_max,
    |dq_step| <= 3*dq_max*dt + 0.01 (dt from the plant clock of the two accepted states)."""
    q_hard_abs: Sequence[float]
    dq_max: Sequence[float]


class PlantStateRx:
    """Pure-Python reference model of the QNX PLANT_STATE + embedded policy record receive rules (§3.9).

    Not used in any control path: it is the executable specification the C receiver is differential-tested
    against (fuzz/qnx-core), and what plantd-side tools can use to pre-check frames. Counters use the status
    `rejects` keys.
    """
    SESSION_SWITCH_NS = 500_000_000
    SEQ_JUMP_MAX = 100_000
    POLICY_STALE_MAX = 15

    def __init__(self, plant_key: bytes, policy_key: bytes, *, n: int, robot_id: int, limits: RxLimits):
        self.k1, self.k2 = plant_key, policy_key
        self.n, self.robot_id, self.limits = n, robot_id, limits
        self.rejects = {k: 0 for k in REJECT_KEYS}
        self.pinned: tuple[int, object] | None = None     # (session_id, src addr)
        self.last_valid_ns: int | None = None            # receiver monotonic time of last accepted state
        self.last_seq = 0
        self.last_state: PlantState | None = None
        self.session_changes = 0
        self.last_policy: tuple[int, int] | None = None   # (policy_session, policy_seq) last accepted
        self.consecutive_bad = 0

    @property
    def sensor_fault(self) -> bool:
        """3 consecutive nonfinite/implausible states -> SENSOR_FAULT (§3.9)."""
        return self.consecutive_bad >= 3

    def _rej(self, e: ProtoError):
        self.rejects[e.reason] += 1
        if e.reason in ("nonfinite", "implausible"):
            self.consecutive_bad += 1
        raise e

    def accept(self, frame: bytes, src, now_ns: int):
        """Returns (PlantState, PolicyRecord | None, record_status) where record_status is 'none', 'new',
        'no_news', 'new_session' or a reject key for the record (the state itself is still accepted)."""
        try:
            m = open_(MsgType.PLANT_STATE, self.k1, frame, expect_n=self.n, expect_robot=self.robot_id)
        except ProtoError as e:
            self._rej(e)
        h = m.hdr
        if h.session_id == 0:
            self._rej(ProtoError("session", "session_id 0"))
        switching = False
        last_seq, last_state = self.last_seq, self.last_state
        if self.pinned is not None and (h.session_id, src) != self.pinned:
            quiet = self.last_valid_ns is None or now_ns - self.last_valid_ns >= self.SESSION_SWITCH_NS
            if not quiet:
                self._rej(ProtoError("session" if h.session_id != self.pinned[0] else "peer"))
            switching, last_seq, last_state = True, 0, None
        if h.seq <= last_seq:
            self._rej(ProtoError("replay", f"{h.seq} <= {last_seq}"))
        if last_seq and h.seq - last_seq > self.SEQ_JUMP_MAX:
            self._rej(ProtoError("seq_jump", f"+{h.seq - last_seq}"))
        try:
            _check_finite(MsgType.PLANT_STATE, m)
        except ProtoError as e:
            self._rej(e)
        L = self.limits
        for j in range(self.n):
            if abs(m.q[j]) > L.q_hard_abs[j] + 0.2 or abs(m.dq[j]) > 3 * L.dq_max[j]:
                self._rej(ProtoError("implausible", f"joint {j}"))
        if last_state is not None:
            dt = max(0, m.t_plant_ns - last_state.t_plant_ns) * 1e-9
            for j in range(self.n):
                if abs(m.q[j] - last_state.q[j]) > 3 * L.dq_max[j] * dt + 0.01:
                    self._rej(ProtoError("implausible", f"joint {j} step"))
        # accepted: commit the pin (first packet pins; a switch counts session_changes)
        if switching:
            self.session_changes += 1
        self.pinned = (h.session_id, src)
        self.consecutive_bad = 0
        self.last_seq, self.last_state, self.last_valid_ns = h.seq, m, now_ns
        if not h.flags & PS_FLAG_HAS_POLICY_RECORD:
            return m, None, "none"
        rec_status, rec = self._record(m)
        return m, rec, rec_status

    def _record(self, m: PlantState):
        raw = m.policy_record
        if struct.unpack_from("<I", raw)[0] == REC_MAGIC_U:
            self.rejects["policy_wrong_twin"] += 1
            return "policy_wrong_twin", None
        try:
            r = open_record(self.k2, raw, twin="P", expect_n=self.n)
        except ProtoError as e:
            key = e.reason if e.reason in self.rejects else "policy_mac"
            self.rejects[key] += 1
            return key, None
        if r.plant_session != self.pinned[0]:
            self.rejects["policy_session"] += 1
            return "policy_session", None
        if r.obs_seq > m.hdr.seq or m.hdr.seq - r.obs_seq > self.POLICY_STALE_MAX:
            self.rejects["policy_stale"] += 1
            return "policy_stale", None
        key = (r.policy_session, r.policy_seq)
        if self.last_policy is not None and key == self.last_policy:
            return "no_news", r
        status = "new_session" if self.last_policy is None or r.policy_session != self.last_policy[0] else "new"
        if status == "new" and r.policy_seq < self.last_policy[1]:
            return "no_news", r        # older record of the same session: not news (never moves time back)
        self.last_policy = key
        return status, r


class SafeCmdRx:
    """Reference model of the plantd SAFE_CMD rules (§3.9): MAC k3, ack window [last_sent-25, last_sent],
    epoch fencing (lower epoch rejected; higher epoch with a new session = takeover), strict seq per controller
    session, finite and |tau_safe| <= tau_max. `fresh(now)`: accepted <= 20 ms ago (wall)."""
    ACK_WINDOW = 25
    FRESH_NS = 20_000_000

    def __init__(self, cmd_key: bytes, *, n: int, robot_id: int, tau_max: Sequence[float]):
        self.k3, self.n, self.robot_id, self.tau_max = cmd_key, n, robot_id, tuple(tau_max)
        self.rejects = {k: 0 for k in PLANT_REJECT_KEYS}
        self.max_epoch = 0
        self.last_seq: dict[int, int] = {}       # controller session -> last seq
        self.last_sent = 0
        self.last_ok_ns: int | None = None
        self.takeovers = 0
        self.current_session: int | None = None

    def note_sent(self, plant_seq: int):
        self.last_sent = max(self.last_sent, plant_seq)

    def accept(self, frame: bytes, now_ns: int) -> SafeCmd:
        try:
            m = open_(MsgType.SAFE_CMD, self.k3, frame, expect_n=self.n, expect_robot=self.robot_id)
            if not self.last_sent - self.ACK_WINDOW <= m.ack_plant_seq <= self.last_sent:
                raise ProtoError("ack", f"ack {m.ack_plant_seq} outside [{self.last_sent - self.ACK_WINDOW}, "
                                        f"{self.last_sent}]")
            if m.hdr.epoch < self.max_epoch:
                raise ProtoError("epoch", f"{m.hdr.epoch} < {self.max_epoch}")
            sid = m.hdr.session_id
            if sid == 0 or m.hdr.seq <= self.last_seq.get(sid, 0):
                raise ProtoError("replay")
            _check_finite(MsgType.SAFE_CMD, m)
            for j in range(self.n):
                if abs(m.tau_safe[j]) > self.tau_max[j]:
                    raise ProtoError("tau_limit", f"joint {j}")
        except ProtoError as e:
            self.rejects[e.reason] += 1
            raise
        if m.hdr.epoch > self.max_epoch and self.current_session not in (None, m.hdr.session_id):
            self.takeovers += 1
        self.max_epoch = max(self.max_epoch, m.hdr.epoch)
        self.current_session = m.hdr.session_id
        self.last_seq[m.hdr.session_id] = m.hdr.seq
        self.last_ok_ns = now_ns
        return m

    def fresh(self, now_ns: int) -> bool:
        return self.last_ok_ns is not None and now_ns - self.last_ok_ns <= self.FRESH_NS


class ReplayGuard:
    """Per (session_id, seq) replay check used for ESTOP_LATCH (any source; peer pinning does not apply)."""

    def __init__(self, max_sessions: int = 64):
        self.last: dict[int, int] = {}
        self.max_sessions = max_sessions

    def check(self, session_id: int, seq: int) -> None:
        if session_id == 0 or seq <= self.last.get(session_id, 0):
            raise ProtoError("replay", f"session {session_id:x} seq {seq}")
        if session_id not in self.last and len(self.last) >= self.max_sessions:
            self.last.pop(next(iter(self.last)))      # bounded memory; oldest session forgotten first
        self.last[session_id] = seq


def new_session_id() -> int:
    """Random, never 0 (§3.3)."""
    while True:
        s = int.from_bytes(os.urandom(8), "little")
        if s:
            return s


# ------------------------------------------------------------------ §3.10 golden vectors (rebuilt through the API)
def vector_keys() -> dict[str, bytes]:
    """§3.10 vector keys: key i = bytes((32*i + j) & 0xff), i = 1 plant .. 6 policy_u. Test keys, never deployed."""
    return {n: bytes((32 * i + j) & 0xFF for j in range(32)) for i, n in enumerate(KEY_NAMES, start=1)}


def golden_vectors() -> dict[str, tuple[bytes, bytes]]:
    """name -> (key, frame) for the seven §3.10 vectors, built with the dataclass API (not with Appendix A's
    hand-written struct strings), so a byte-exact match checks the layouts, padding and sealing end to end.
    Names match shared/vectors/v2_vectors.json: PLANT_STATE, SAFE_CMD, ESTOP_LATCH, OBS, POLICY_REPLY,
    POLICY_RECORD_P, POLICY_RECORD_U."""
    k = vector_keys()
    q = (.1, -.2, .3, -.4, .5, -.6, .7)
    dq = (.01, .02, .03, .04, .05, .06, .07)
    tau = (1.5, -2.5, 3.5, -4.5, .5, -.25, .125)
    s_id, ps_id = 0x0123456789ABCDEF, 0x1111222233334444

    def rec(magic, key, t):
        r = PolicyRecord(n_joints=7, policy_session=ps_id, policy_seq=7, plant_session=s_id, obs_seq=40,
                         t_obs_plant_ns=996_000_000, tau_ai=t, rflags=RF_VALID, model_hash32=0xDEADBEEF,
                         infer_us=250, ood_score=0.5, rec_magic=magic)
        return seal_record(key, pack_policy_record(r))

    rp = rec(REC_MAGIC_P, k["policy"], tau)
    ru = rec(REC_MAGIC_U, k["policy_u"], tuple(2 * x for x in tau))
    g3 = RobotId.GEN3
    ps = PlantState(hdr=Header(MsgType.PLANT_STATE, 7, g3, s_id, 42, flags=0, epoch=1), t_plant_ns=1_000_000_000,
                    plant_step=1000, q=q, dq=dq, tau_applied=tau, ft_force_b=(0, 0, -8), skin_normal_b=(0, 0, 1),
                    sensor_ok=KNOWN_SENSOR_OK,
                    spheres=[HSphere((0.5, -0.25, 0.3), 0.12, (-0.5, 0, 0), 1, SphereKind.STAFF)],
                    policy_record=rp)
    sc = SafeCmd(hdr=Header(MsgType.SAFE_CMD, 7, g3, 0xA5A5A5A5A5A5A5A5, 99, epoch=1), ack_plant_seq=42,
                 t_plant_ns_echo=1_000_000_000, policy_seq_applied=7, tick=123456, tau_safe=[x / 2 for x in tau],
                 tau_ai_seen=tau, h_joint=[0.25] * 7, speed_scale=1.0, h_min_staff_m=0.37, h_min_head_m=0.62,
                 force_limit_n=20.0, task_residual=0.0, reasons=REASON_MASK["CLAMP_JOINT_POS"],
                 clamp=[CLAMP_UPPER] + [0] * 6, state=State.CBF_CLAMPED, role=Role.PRIMARY, stop_cat=StopCat.NONE,
                 out_flags=0, controller_pid=4242)
    es = EstopLatch(hdr=Header(MsgType.ESTOP_LATCH, 7, g3, 0x0BADC0DE, 1), action=EstopAction.LATCH,
                    reason=EstopReason.DASHBOARD, t_wall_ns=1_700_000_000_000_000_000)
    ob = Obs(hdr=Header(MsgType.OBS, 7, g3, s_id, 42), t_plant_ns=1_000_000_000, plant_step=1000,
             obs=[i / 100 for i in range(40)], obs_dim=40, qnx_state=State.NOMINAL)
    pr = PolicyReply(hdr=Header(MsgType.POLICY_REPLY, 7, g3, ps_id, 7), policy_record=rp)
    return {"PLANT_STATE": (k["plant"], pack_sealed(ps, k["plant"])),
            "SAFE_CMD": (k["cmd"], pack_sealed(sc, k["cmd"])),
            "ESTOP_LATCH": (k["estop"], pack_sealed(es, k["estop"])),
            "OBS": (k["obs"], pack_sealed(ob, k["obs"])),
            "POLICY_REPLY": (k["policy_u"], pack_sealed(pr, k["policy_u"])),
            "POLICY_RECORD_P": (k["policy"], rp),
            "POLICY_RECORD_U": (k["policy_u"], ru)}


__all__ = [n for n in dir() if not n.startswith("_") and n not in ("annotations",)]
