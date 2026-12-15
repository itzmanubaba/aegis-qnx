"""Wire protocol v2 pieces brain-serve needs (contract §3.2, §3.3, §3.5, §3.8).

Contract-exact packer/unpacker for OBS (plantd -> policyd, k5), the 112-byte policy record (k2 protected /
k6 unprotected) and POLICY_REPLY (policyd -> plantd, k6 outer).  proto-py owns the general Python mirror
(`host_sim/aegis_proto.py`); this module exists because brain-serve must sign records before that mirror is
merged.  It is checked byte for byte against the contract's golden vectors (§3.10, Appendix A) in
`tests/test_brain_serve_wire.py`.  The integrator may replace it with proto-py's mirror after merge
(see docs/mega/requests/brain-serve.md).
"""
from __future__ import annotations

import hashlib
import hmac
import os
import stat
import struct
from dataclasses import dataclass, field
from pathlib import Path

MAGIC = 0xAE615802
VERSION = 2
MT_PLANT_STATE, MT_SAFE_CMD, MT_ESTOP_LATCH, MT_OBS, MT_POLICY_REPLY = 1, 2, 3, 4, 5
REC_MAGIC_P = 0xAE615850   # protected twin record, signed k2
REC_MAGIC_U = 0xAE615855   # unprotected twin record, signed k6
ROBOT_IDS = {"planar2": 1, "gen3": 2}
MAX_JOINTS = 8
OBS_SLOTS = 48
MAC_LEN = 16

HDR_FMT = "<IBBBBIIQQ"                       # 32 B common header
HDR_SIZE = struct.calcsize(HDR_FMT)
REC_FMT = "<IBBHQQQQQII8ffI"                 # 96 B record body + 16 B mac
REC_BODY = struct.calcsize(REC_FMT)
REC_SIZE = REC_BODY + MAC_LEN
OBS_BODY_FMT = "<QQHBB48f"
OBS_SIZE = HDR_SIZE + struct.calcsize(OBS_BODY_FMT) + MAC_LEN
REPLY_SIZE = HDR_SIZE + REC_SIZE + MAC_LEN
assert HDR_SIZE == 32 and REC_SIZE == 112 and OBS_SIZE == 260 and REPLY_SIZE == 160

# OBS header flags
OBS_FLAG_TWIN_U = 0x1
# record rflags (§3.5)
RF_VALID, RF_WARMING, RF_OOD, RF_SCRIPTED, RF_FAULT = 0x1, 0x2, 0x4, 0x8, 0x10
RFLAG_NAMES = {RF_VALID: "VALID", RF_WARMING: "WARMING", RF_OOD: "OOD", RF_SCRIPTED: "SCRIPTED",
               RF_FAULT: "FAULT_INJECTION_ACTIVE"}

KEY_NAMES = ("plant", "policy", "cmd", "estop", "obs", "policy_u")
KEY_FILES = {"plant": "plant.key", "policy": "policy.key", "cmd": "cmd.key", "estop": "estop.key",
             "obs": "obs.key", "policy_u": "policy_u.key"}


class WireError(ValueError):
    """A frame failed a receive rule.  `cause` is a short counter name."""

    def __init__(self, cause: str, msg: str = ""):
        super().__init__(f"{cause}: {msg}" if msg else cause)
        self.cause = cause


def mac(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()[:MAC_LEN]


def fingerprint(key: bytes) -> str:
    return hashlib.sha256(key).hexdigest()[:8]


def seal(key: bytes, body: bytes) -> bytes:
    return body + mac(key, body)


def check_mac(key: bytes, frame: bytes) -> bool:
    return hmac.compare_digest(mac(key, frame[:-MAC_LEN]), frame[-MAC_LEN:])


# ---------------------------------------------------------------- keys
def load_keys(key_dir: str | os.PathLike, names) -> dict[str, bytes]:
    """Load the named keys from `key_dir`, enforcing contract §3.2 hygiene (32 bytes, not group/world readable).

    Never prints key material.  Raises RuntimeError naming the file on any problem (no silent fallback)."""
    d = Path(key_dir)
    out = {}
    for n in names:
        if n not in KEY_FILES:
            raise RuntimeError(f"unknown key name {n!r}")
        p = d / KEY_FILES[n]
        try:
            st = p.stat()
        except FileNotFoundError:
            raise RuntimeError(f"key file missing: {p}") from None
        if stat.S_IMODE(st.st_mode) & 0o077:
            raise RuntimeError(f"key file {p} is group/world accessible (mode {oct(stat.S_IMODE(st.st_mode))})")
        b = p.read_bytes()
        if len(b) != 32:
            raise RuntimeError(f"key file {p} is {len(b)} bytes, expected 32")
        out[n] = b
    return out


# ---------------------------------------------------------------- header
@dataclass
class Header:
    msg_type: int
    n_joints: int
    robot_id: int
    flags: int
    epoch: int
    session_id: int
    seq: int
    magic: int = MAGIC
    version: int = VERSION

    def pack(self) -> bytes:
        return struct.pack(HDR_FMT, self.magic, self.version, self.msg_type, self.n_joints, self.robot_id,
                           self.flags, self.epoch, self.session_id, self.seq)

    @classmethod
    def unpack(cls, b: bytes) -> "Header":
        m, v, t, n, r, fl, ep, sid, seq = struct.unpack_from(HDR_FMT, b, 0)
        return cls(t, n, r, fl, ep, sid, seq, m, v)


# ---------------------------------------------------------------- OBS
@dataclass
class Obs:
    hdr: Header
    t_plant_ns: int
    plant_step: int
    obs_dim: int
    qnx_state: int
    obs: list[float]           # obs_dim values

    @property
    def twin(self) -> str:
        return "U" if self.hdr.flags & OBS_FLAG_TWIN_U else "P"


def pack_obs(key_obs: bytes, *, n_joints: int, robot_id: int, session_id: int, seq: int, twin: str,
             t_plant_ns: int, plant_step: int, obs, qnx_state: int = 0) -> bytes:
    obs = [float(x) for x in obs]
    if len(obs) > OBS_SLOTS:
        raise ValueError(f"obs has {len(obs)} values > {OBS_SLOTS}")
    flags = OBS_FLAG_TWIN_U if twin == "U" else 0
    hdr = Header(MT_OBS, n_joints, robot_id, flags, 0, session_id, seq).pack()
    body = struct.pack(OBS_BODY_FMT, t_plant_ns, plant_step, len(obs), qnx_state & 0xFF, 0,
                       *(obs + [0.0] * (OBS_SLOTS - len(obs))))
    return seal(key_obs, hdr + body)


def unpack_obs(key_obs: bytes, frame: bytes) -> Obs:
    if len(frame) != OBS_SIZE:
        raise WireError("len", f"{len(frame)} != {OBS_SIZE}")
    h = Header.unpack(frame)
    if h.magic != MAGIC:
        raise WireError("magic")
    if h.version != VERSION:
        raise WireError("version")
    if h.msg_type != MT_OBS:
        raise WireError("msg_type")
    if not 1 <= h.n_joints <= MAX_JOINTS:
        raise WireError("njoints")
    if h.flags & ~OBS_FLAG_TWIN_U:
        raise WireError("flags")
    if not check_mac(key_obs, frame):
        raise WireError("mac")
    t, step, dim, qs, res, *vals = struct.unpack_from(OBS_BODY_FMT, frame, HDR_SIZE)
    if dim > OBS_SLOTS or res != 0 or any(v != 0.0 for v in vals[dim:]):
        raise WireError("padding")
    if h.session_id == 0 or h.seq == 0:
        raise WireError("session")
    return Obs(h, t, step, dim, qs, list(vals[:dim]))


# ---------------------------------------------------------------- policy record
@dataclass
class Record:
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
    version: int = VERSION
    mac: bytes = b""
    raw: bytes = field(default=b"", repr=False)

    @property
    def twin(self) -> str:
        return "U" if self.rec_magic == REC_MAGIC_U else "P"

    def flag_names(self) -> list[str]:
        return [nm for bit, nm in RFLAG_NAMES.items() if self.rflags & bit]


def pack_record(key: bytes, *, twin: str, n_joints: int, rflags: int, policy_session: int, policy_seq: int,
                plant_session: int, obs_seq: int, t_obs_plant_ns: int, model_hash32: int, infer_us: int,
                tau_ai, ood_score: float) -> bytes:
    tau = [float(x) for x in tau_ai]
    if len(tau) > MAX_JOINTS:
        raise ValueError("too many joints")
    tau = tau + [0.0] * (MAX_JOINTS - len(tau))
    body = struct.pack(REC_FMT, REC_MAGIC_U if twin == "U" else REC_MAGIC_P, VERSION, n_joints, rflags & 0xFFFF,
                       policy_session, policy_seq, plant_session, obs_seq, t_obs_plant_ns,
                       model_hash32 & 0xFFFFFFFF, min(int(infer_us), 0xFFFFFFFF), *tau, float(ood_score), 0)
    return seal(key, body)


def unpack_record(rec: bytes, key: bytes | None = None) -> Record:
    """Parse a 112-byte record.  If `key` is given the inner MAC is verified (k2 for P, k6 for U)."""
    if len(rec) != REC_SIZE:
        raise WireError("len")
    (m, v, n, rf, ps, pseq, pls, oseq, tobs, mh, ius, *rest) = struct.unpack_from(REC_FMT, rec, 0)
    tau, ood, res = list(rest[:8]), rest[8], rest[9]
    if m not in (REC_MAGIC_P, REC_MAGIC_U):
        raise WireError("magic")
    if v != VERSION:
        raise WireError("version")
    if key is not None and not check_mac(key, rec):
        raise WireError("policy_mac")
    return Record(m, n, rf, ps, pseq, pls, oseq, tobs, mh, ius, tau[:n], ood, v, rec[-MAC_LEN:], rec)


def pack_reply(key_u: bytes, *, record: bytes, n_joints: int, robot_id: int, policy_session: int,
               policy_seq: int) -> bytes:
    hdr = Header(MT_POLICY_REPLY, n_joints, robot_id, 0, 0, policy_session, policy_seq).pack()
    return seal(key_u, hdr + record)


def unpack_reply(key_u: bytes, frame: bytes) -> tuple[Header, bytes]:
    """Verify the outer k6 MAC and header; return (header, embedded 112-byte record)."""
    if len(frame) != REPLY_SIZE:
        raise WireError("len")
    h = Header.unpack(frame)
    if h.magic != MAGIC:
        raise WireError("magic")
    if h.version != VERSION:
        raise WireError("version")
    if h.msg_type != MT_POLICY_REPLY:
        raise WireError("msg_type")
    if h.flags != 0:
        raise WireError("flags")
    if not check_mac(key_u, frame):
        raise WireError("mac")
    return h, frame[HDR_SIZE:HDR_SIZE + REC_SIZE]


def model_hash32(sha256_hex: str) -> int:
    """First 4 bytes of the model file sha256 as a little-endian u32 (§3.5)."""
    return struct.unpack("<I", bytes.fromhex(sha256_hex)[:4])[0]
