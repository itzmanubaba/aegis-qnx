"""
Binary UDP protocol mirror of shared/protocol.h (both packets: packed, little-endian, 56 bytes).
Cross-checked against the C header by host_sim/tests/test_protocol_sync.py.
"""
from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass

AEGIS_MAGIC = 0xAE615800
AEGIS_VERSION = 1
CTRL_PORT = 5555

FLAG_POLICY_VALID = 0x0001
FLAG_FAULT_INJECTED = 0x0002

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
