"""GPU contention load generator for the `gpu_contention` fault (contract §1.5, AI2-04).

Runs an fp32 sgemm loop on the visible GPU with `torch.cuda.synchronize()` after **every** iteration, so the GPU
work it has queued is bounded by one matmul and stops within one iteration of the deadline (an async launch loop
was measured to overrun its window by > 100 s, AI2-04).  The supervisor also kills it by pid at the deadline.
Prints one JSON line with iterations and achieved TFLOPS when it ends normally.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import signal
import sys
import time


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, required=True, help="sgemm load duration once the GPU is loaded")
    ap.add_argument("--deadline-wall", type=float, default=None, help="absolute time.time() hard stop")
    ap.add_argument("--size", type=int, default=4096)
    a = ap.parse_args(argv)
    try:
        ctypes.CDLL("libc.so.6").prctl(1, signal.SIGKILL)  # die with the supervisor
    except OSError:
        pass
    import torch  # noqa: PLC0415
    dev = torch.device("cuda:0")
    x = torch.randn(a.size, a.size, device=dev)
    y = torch.randn(a.size, a.size, device=dev)
    torch.cuda.synchronize()
    t0 = time.monotonic()
    print(json.dumps({"loaded_wall_ns": time.time_ns()}), flush=True)
    it = 0
    while time.monotonic() - t0 < a.seconds and (a.deadline_wall is None or time.time() < a.deadline_wall):
        torch.mm(x, y)
        torch.cuda.synchronize()
        it += 1
    dt = time.monotonic() - t0
    print(json.dumps({"iterations": it, "seconds": round(dt, 3), "size": a.size,
                      "tflops": round(2 * a.size ** 3 * it / dt / 1e12, 3)}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
