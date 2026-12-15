#!/usr/bin/env python3
"""Send an authenticated ESTOP_LATCH (AEGIS wire protocol v2, contract §3.7) from the command line.

    python3 scripts/aegis_estop.py                       latch: QNX at $AEGIS_QNX_ADDR (127.0.0.1:5555)
    python3 scripts/aegis_estop.py --to 127.0.0.1:5555 --to unix:/run/dir/plant.ctl --repeat 3
    python3 scripts/aegis_estop.py --self-test           reproduce the §3.10 golden ESTOP_LATCH frame

The frame can only LATCH (action 1); there is no release over UDP. It is sealed with k4
(estop.key) from $AEGIS_KEY_DIR (default ~/.config/aegis-qnx/keys): the key file must be 32 bytes
and not group/world readable. The key is never printed and never taken from argv; only its
fingerprint (first 8 hex of sha256) is shown. Each process draws a fresh random session_id and
numbers its datagrams from seq 1, so repeats are distinct frames, not replays.

Standard library only (struct, hmac), so an operator can run it without the project venv.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import os
import secrets
import socket
import stat
import struct
import sys
import time
from pathlib import Path

MAGIC = 0xAE615802
VERSION = 2
MSG_ESTOP_LATCH = 3
HDR = "<IBBBBIIQQ"            # magic version msg_type n_joints robot_id flags epoch session seq
BODY = "<IIQ"                 # action reason t_wall_ns
FRAME_LEN = 64
ACTION_LATCH = 1
REASONS = {"operator": 1, "dashboard": 2, "plant_failsafe": 3, "test": 4}
ROBOTS = {"planar2": (1, 2), "gen3": (2, 7)}   # name -> (robot_id, n_joints)

# §3.10 golden vector: estop key = bytes((32*4 + j) & 0xff), session 0x0BADC0DE, seq 1, gen3,
# reason DASHBOARD, t_wall_ns 1.7e18.
GOLDEN_FRAME = ("025861ae020307020000000000000000dec0ad0b0000000001000000000000000100000002000000"
                "00002a36fe9c97179ba7b4ec7809f6e1ddf78bb26f297514")
GOLDEN_FP = "82d86408"


def seal(key: bytes, robot: str, session: int, seq: int, reason: int, t_wall_ns: int) -> bytes:
    if len(key) != 32:
        raise ValueError("key must be 32 bytes")
    if not (session and 0 < seq < 2**64):
        raise ValueError("session must be non-zero and seq in 1..2^64-1")
    robot_id, n = ROBOTS[robot]
    head = struct.pack(HDR, MAGIC, VERSION, MSG_ESTOP_LATCH, n, robot_id, 0, 0, session, seq)
    msg = head + struct.pack(BODY, ACTION_LATCH, reason, t_wall_ns)
    frame = msg + hmac.new(key, msg, hashlib.sha256).digest()[:16]
    assert len(frame) == FRAME_LEN
    return frame


def fingerprint(key: bytes) -> str:
    return hashlib.sha256(key).hexdigest()[:8]


def load_key(key_dir: Path, name: str = "estop") -> bytes:
    p = key_dir / f"{name}.key"
    try:
        st = p.stat()
    except FileNotFoundError:
        raise SystemExit(f"ERROR: {p} missing (create keys with: ./scripts/aegis_keys.sh gen)")
    if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise SystemExit(f"ERROR: {p} is group/world accessible (mode {stat.S_IMODE(st.st_mode):o}); chmod 600")
    key = p.read_bytes()
    if len(key) != 32:
        raise SystemExit(f"ERROR: {p} is {len(key)} bytes, expected 32")
    return key


def parse_target(spec: str) -> tuple[str, object]:
    if spec.startswith("unix:"):
        return "unix", spec[5:]
    host, sep, port = spec.rpartition(":")
    if not sep or not port.isdigit() or not 0 < int(port) < 65536:
        raise argparse.ArgumentTypeError(f"bad target {spec!r} (host:port or unix:/path)")
    return "udp", (host.strip("[]") or "127.0.0.1", int(port))


def self_test() -> int:
    key = bytes((32 * 4 + j) & 0xFF for j in range(32))
    frame = seal(key, "gen3", 0x0BADC0DE, 1, REASONS["dashboard"], 1_700_000_000_000_000_000)
    ok = frame.hex() == GOLDEN_FRAME and fingerprint(key) == GOLDEN_FP
    print(f"aegis_estop self-test: golden ESTOP_LATCH frame {'matches' if ok else 'DIFFERS'} (contract §3.10)")
    return 0 if ok else 1


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--key-dir", type=Path,
                    default=Path(os.environ.get("AEGIS_KEY_DIR", Path.home() / ".config/aegis-qnx/keys")))
    ap.add_argument("--to", action="append", type=parse_target, default=None,
                    help="host:port or unix:/path (repeatable); default $AEGIS_QNX_ADDR or 127.0.0.1:5555")
    ap.add_argument("--robot", choices=sorted(ROBOTS), default=os.environ.get("AEGIS_ROBOT", "gen3"))
    ap.add_argument("--reason", choices=sorted(REASONS), default="operator")
    ap.add_argument("--repeat", type=int, default=3, help="datagrams per target, 1..10 (UDP may drop one)")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    if not 1 <= a.repeat <= 10:
        ap.error("--repeat must be 1..10")
    targets = a.to or [parse_target(os.environ.get("AEGIS_QNX_ADDR", "127.0.0.1:5555"))]
    key = load_key(a.key_dir)
    session = secrets.randbits(64) or 1
    seq = 0
    t0 = time.monotonic_ns()
    for kind, addr in targets:
        fam = socket.AF_UNIX if kind == "unix" else socket.AF_INET
        with socket.socket(fam, socket.SOCK_DGRAM) as s:
            for _ in range(a.repeat):
                seq += 1
                s.sendto(seal(key, a.robot, session, seq, REASONS[a.reason], time.time_ns()), addr)
        print(f"[estop] LATCH x{a.repeat} -> {kind}:{addr} (key fp {fingerprint(key)}, session {session:016x})")
    print(f"[estop] sent in {(time.monotonic_ns() - t0) / 1e6:.2f} ms; latch is one-way: reset needs "
          "RESET then ENABLE on /dev/aegis/estop_reset")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
