#!/usr/bin/env python3
"""Generate the hand-made seed inputs for every harness (deterministic; stdlib only).

Seeds are *starting points* for libFuzzer, not test results. Usage: make_seeds.py <seeds_dir>
"""
import struct
import subprocess
import sys
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
V1_MAGIC, V1_VER = 0xAE615800, 1


def v1_plant(seq, q=(0.1, -0.2), dq=(0.0, 0.0), tau=(1.0, -1.0), flags=1):
    body = struct.pack("<IHHQQ2f2f2f", V1_MAGIC, V1_VER, flags, seq, 123 + seq, *q, *dq, *tau)
    return body + struct.pack("<II", zlib.crc32(body) & 0xffffffff, 0)


def rec(ctl, payload):
    return bytes([ctl]) + struct.pack("<H", len(payload)) + payload


def main(out: Path):
    out.mkdir(parents=True, exist_ok=True)

    def put(h, name, data):
        d = out / h
        d.mkdir(exist_ok=True)
        (d / name).write_bytes(data)

    # fuzz_v1_rx: role byte, then records (tick after each, 1 ms + n ms advance)
    put("fuzz_v1_rx", "nominal", b"\x00" + b"".join(rec(0x01, v1_plant(i)) for i in range(1, 8)))
    put("fuzz_v1_rx", "watchdog", b"\x00" + rec(0x01, v1_plant(1)) + rec(0x01 | (30 << 3), v1_plant(2, flags=0)))
    put("fuzz_v1_rx", "estop", b"\x01" + rec(0x05, v1_plant(1)) + rec(0x01, v1_plant(2)))
    put("fuzz_v1_rx", "near_limit", b"\x00" + b"".join(rec(0x01, v1_plant(i, q=(2.1, 1.9), dq=(3, 3), tau=(80, 60)))
                                                      for i in range(1, 5)))
    # fuzz_v1_devparse: node bit + payload
    for i, (node, w) in enumerate([(0, b"1\n"), (0, b"STOP"), (0, b"0\n"), (0, b"reset"), (1, b"RESPAWN\n"),
                                   (1, b"reset_counters"), (1, b"  RESPAWN  ")]):
        put("fuzz_v1_devparse", f"seed{i}", bytes([node]) + w)
    # fuzz_v1_status / fuzz_v1_cbf: structured readers, any bytes work; give plausible shapes
    put("fuzz_v1_status", "zeros", bytes(400))
    put("fuzz_v1_status", "ones", bytes([1]) * 400)
    put("fuzz_v1_cbf", "zeros", bytes(64))
    put("fuzz_v1_cbf", "limit", struct.pack("<BfBfBf", 0, 2.19, 0, 3.0, 1, 80.0) * 2 + bytes(16))
    # v2: golden frames (CONTRACT §3.10) from the Appendix A generator
    gold = out / "_golden"
    subprocess.run([sys.executable, str(HERE / "gen_v2_vectors.py"), str(gold)], check=True, capture_output=True)
    for f in sorted(gold.iterdir()):
        t = f.read_bytes()
        # fuzz_v2_open: sel = type-1 (so sel%5+1 == type) | fix header | reseal
        put("fuzz_v2_open", f.stem, bytes([(t[0] - 1) | 8 | 16]) + t[1:])
        put("fuzz_v2_open", f.stem + "_raw", bytes([t[0] - 1]) + t[1:])
        f.unlink()
    gold.rmdir()
    for i, (node, w) in enumerate([(0, b"1\n"), (0, b"LATCH"), (1, b"RESET\n"), (1, b"ENABLE"), (2, b"RESPAWN\n"),
                                   (2, b"MARK take_01\n"), (2, b"PAYLOAD 0.8\n"), (2, b"LOG_LEVEL 2"),
                                   (2, b"HANDBACK")]):
        put("fuzz_v2_devparse", f"seed{i}", bytes([node]) + w)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
