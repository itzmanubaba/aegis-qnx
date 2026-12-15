#!/usr/bin/env python3
"""Contract Appendix A golden-vector generator, verbatim maths (stdlib only).

Writes the seven §3.10 frames as libFuzzer seed files for the v2 harnesses and prints
`name len tag sha256` (must match CONTRACT §3.10). Usage: gen_v2_vectors.py <out_dir>
Seed file format for fuzz_v2_open: 1 byte msg_type selector, then the frame.
"""
import hashlib
import hmac
import struct
import sys
from pathlib import Path

HDR = "<IBBBBIIQQ"; MAGIC = 0xAE615802; MP = 0xAE615850; MU = 0xAE615855


def mac(k, b): return hmac.new(k, b, hashlib.sha256).digest()[:16]
def K(i): return bytes((i * 32 + j) & 0xff for j in range(32))


k = {n: K(i) for i, n in enumerate(["plant", "policy", "cmd", "estop", "obs", "policy_u"], start=1)}
q = [.1, -.2, .3, -.4, .5, -.6, .7, 0]; dq = [.01, .02, .03, .04, .05, .06, .07, 0]
tau = [1.5, -2.5, 3.5, -4.5, .5, -.25, .125, 0]
S = 0x0123456789ABCDEF; PS = 0x1111222233334444
REC = "<IBBHQQQQQII8ffI"


def rec(magic, key, t):
    b = struct.pack(REC, magic, 2, 7, 0x0001, PS, 7, S, 40, 996_000_000, 0xDEADBEEF, 250, *t, 0.5, 0)
    return b + mac(key, b)


rp = rec(MP, k["policy"], tau); ru = rec(MU, k["policy_u"], [2 * x for x in tau])
sph = struct.pack("<3ff3fHBB", 0.5, -0.25, 0.3, 0.12, -0.5, 0, 0, 1, 1, 0) + bytes(32 * 15)
body = struct.pack("<QQ8f8f8f3f3f3fIII", 1_000_000_000, 1000, *q, *dq, *tau, 0, 0, -8, 0, 0, 0, 0, 0, 1, 7, 1, 0)
ps = struct.pack(HDR, MAGIC, 2, 1, 7, 2, 0, 1, S, 42) + body + sph + rp; ps += mac(k["plant"], ps)
sc = struct.pack(HDR, MAGIC, 2, 2, 7, 2, 0, 1, 0xA5A5A5A5A5A5A5A5, 99)
sc += struct.pack("<QQQQ8f8f8ffffffI8BBBBBI", 42, 1_000_000_000, 7, 123456, *[x / 2 for x in tau], *tau,
                  *([0.25] * 7 + [0]), 1.0, 0.37, 0.62, 20.0, 0.0, 0b1, 1, 0, 0, 0, 0, 0, 0, 0, 2, 1, 0, 0, 4242)
sc += mac(k["cmd"], sc)
es = struct.pack(HDR, MAGIC, 2, 3, 7, 2, 0, 0, 0x0BADC0DE, 1) + struct.pack("<IIQ", 1, 2, 1_700_000_000_000_000_000)
es += mac(k["estop"], es)
obs = struct.pack(HDR, MAGIC, 2, 4, 7, 2, 0, 0, S, 42) + struct.pack("<QQHBB", 1_000_000_000, 1000, 40, 1, 0) \
      + struct.pack("<48f", *[i / 100 for i in range(40)], *([0] * 8))
obs += mac(k["obs"], obs)
pr = struct.pack(HDR, MAGIC, 2, 5, 7, 2, 0, 0, PS, 7) + rp; pr += mac(k["policy_u"], pr)

FRAMES = [("PLANT_STATE", 1, ps), ("SAFE_CMD", 2, sc), ("ESTOP_LATCH", 3, es), ("OBS", 4, obs),
          ("POLICY_REPLY", 5, pr), ("POLICY_RECORD_P", 0, rp), ("POLICY_RECORD_U", 0, ru)]

if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if out:
        out.mkdir(parents=True, exist_ok=True)
    for n, t, b in FRAMES:
        print(n, len(b), b[-16:].hex(), hashlib.sha256(b).hexdigest())
        if out and t:
            (out / f"golden_{n}.bin").write_bytes(bytes([t]) + b)
    if out:
        # extra seeds: the plant frame with HAS_POLICY_RECORD set and re-sealed (see requests/fuzz.md F-V2-01)
        ps2 = bytearray(ps[:-16]); ps2[8] = 1; ps2 = bytes(ps2); ps2 += mac(k["plant"], ps2)
        (out / "golden_PLANT_STATE_hasrec.bin").write_bytes(bytes([1]) + ps2)
