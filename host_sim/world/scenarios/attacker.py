"""
Spoofed-packet attacker for the `spoof_packets` / `network_flood` faults (contract §1.5). Runs as its own
process with its own UDP socket, so every datagram comes from a source address that is not the pinned plant
peer. It plays a compromised host process: for `replay`, `seq_max` and `unprot_record` it receives k1 and
recent genuine frames from plantd over stdin (never argv), so the frames are MAC-valid and the target's
deeper rules (peer pinning, replay, wrong-twin) are what reject them. `wrong_key` seals with a random key.

    python -m world.scenarios.attacker --target 127.0.0.1:5555 --kind wrong_key --count 100   (stdin: JSON)
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time

from . import wire as W


def build(kind: str, info: dict, i: int) -> bytes:
    n, rid, session = info["n"], info["robot_id"], info["session"]
    frames = [bytes.fromhex(f) for f in info.get("frames") or []]
    if kind == "replay":
        if not frames:
            raise SystemExit("replay needs captured frames")
        return frames[i % len(frames)]
    if kind == "flood":
        return os.urandom(64 + (i % 7) * 100)
    key = bytes.fromhex(info["key_hex"]) if info.get("key_hex") else os.urandom(32)
    if kind == "wrong_key":
        key = os.urandom(32)
    seq = 2 ** 64 - 1 - i if kind == "seq_max" else 10 + i
    rec = None
    flags = 0
    if kind == "unprot_record" and info.get("u_record"):
        rec = bytes.fromhex(info["u_record"])
        flags = W.PS_HAS_POLICY_RECORD
    return W.pack_plant_state(key, n_joints=n, robot_id=rid, flags=flags, epoch=0, session_id=session, seq=seq,
                              t_plant_ns=0, plant_step=0, q=[0.0] * n, dq=[0.0] * n, tau_applied=[0.0] * n,
                              ft_force_b=[0, 0, 0], ft_torque_b=[0, 0, 0], skin_normal_b=[0, 0, 0], sensor_ok=7,
                              spheres=[], record=rec)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", required=True)
    ap.add_argument("--kind", required=True, choices=("wrong_key", "replay", "seq_max", "unprot_record", "flood"))
    ap.add_argument("--count", type=int, required=True)
    ap.add_argument("--pps", type=int, default=2000)
    a = ap.parse_args(argv)
    info = json.loads(sys.stdin.read() or "{}")
    host, port = a.target.rsplit(":", 1)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    period = 1.0 / max(1, a.pps)
    t = time.perf_counter()
    sent = 0
    for i in range(a.count):
        try:
            s.sendto(build(a.kind, info, i), (host, int(port)))
            sent += 1
        except OSError:
            pass
        t += period
        d = t - time.perf_counter()
        if d > 0:
            time.sleep(d)
    print(json.dumps({"kind": a.kind, "sent": sent}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
