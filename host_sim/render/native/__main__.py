"""python -m render.native {live,replay,still,selftest,bench,capture-v1}  (contract §5.11)."""
from __future__ import annotations

import argparse
import json
import sys


def _common(p, run_required=True):
    p.add_argument("--run-dir", required=run_required, help="run directory (plantlog/) or a frames .jsonl")
    p.add_argument("--model-source", choices=["auto", "world", "planar2_v1"], default="auto")
    p.add_argument("--quality", choices=["high", "medium", "low"], default="high")
    p.add_argument("--gpu", type=int, default=None, help="EGL device (default $AEGIS_GPU_RENDER or 1)")
    p.add_argument("--allow-gpu-mismatch", action="store_true",
                   help="record placement but do not fail when it is not the requested GPU")


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m render.native", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    lv = sub.add_parser("live", help="render pose frames from $RUN/sub/render_native.sock to snapshot JPEGs")
    _common(lv)
    lv.add_argument("--cameras", default="cam_hero")
    lv.add_argument("--fps", type=float, default=15.0)
    lv.add_argument("--size", default="1280x720")
    lv.add_argument("--twins", choices=["split", "P", "U", "ghost"], default="P")
    lv.add_argument("--duration", type=float, default=0.0, help="seconds (0 = until SIGINT)")
    lv.add_argument("--stale-s", type=float, default=0.5)
    lv.add_argument("--max-drain", type=int, default=512, help="max datagrams read per cycle")
    lv.add_argument("--jpeg-quality", type=int, default=88)
    lv.add_argument("--joints", type=int, default=2, help="joint count if the run manifest has none")
    rp = sub.add_parser("replay", help="render a recorded run to an H.264 MP4 (+ OUT.json sidecar)")
    _common(rp)
    rp.add_argument("--t0", type=float, default=None)
    rp.add_argument("--t1", type=float, default=None)
    rp.add_argument("--speed", type=float, default=1.0)
    rp.add_argument("--camera", default="cam_hero")
    rp.add_argument("--twins", choices=["split", "P", "U", "ghost"], default="split")
    rp.add_argument("--out", required=True)
    rp.add_argument("--label", default=None, help='default "REPLAY of run <run_id> · <speed>x"')
    rp.add_argument("--fps", type=float, default=60.0)
    rp.add_argument("--size", default="1920x1080")
    rp.add_argument("--interp", choices=["hold", "linear"], default="linear")
    rp.add_argument("--crf", type=int, default=18)
    rp.add_argument("--progress", action="store_true")
    st = sub.add_parser("still", help="render one instant of a recorded run to PNG (+ OUT.json)")
    _common(st)
    st.add_argument("--t", type=float, required=True)
    st.add_argument("--camera", default="cam_hero")
    st.add_argument("--twins", choices=["split", "P", "U", "ghost"], default="split")
    st.add_argument("--out", required=True)
    st.add_argument("--size", default="1920x1080")
    st.add_argument("--no-overlay", action="store_true")
    sub.add_parser("selftest", help="orientation self-test + GPU placement on the EGL device").add_argument(
        "--gpu", type=int, default=None)
    bn = sub.add_parser("bench", help="render fps of any MJCF with the quality settings")
    bn.add_argument("--mjcf", required=True)
    bn.add_argument("--camera", default=None)
    bn.add_argument("--size", default="1920x1080")
    bn.add_argument("--quality", choices=["high", "medium", "low"], default="high")
    bn.add_argument("--frames", type=int, default=120)
    bn.add_argument("--out", default=None)
    bn.add_argument("--gpu", type=int, default=None)
    cp = sub.add_parser("capture-v1", help="record a real v1 (planar2) run into a contract-shaped run dir")
    cp.add_argument("--target", choices=["mock", "qnx", "none"], default="mock")
    cp.add_argument("--scenario", default="full")
    cp.add_argument("--out", required=True)
    cp.add_argument("--hz", type=float, default=100.0)
    cp.add_argument("--port", type=int, default=None)
    cp.add_argument("--drive-timeout-ms", type=float, default=50.0)
    return ap


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    a = parser().parse_args(argv)
    if a.cmd == "capture-v1":       # CPU only; no GPU needed
        from .capture_v1 import capture
        return capture(a, ["python", "-m", "render.native", *argv])
    from . import gpu
    dev = gpu.configure(a.gpu)
    a.gpu = dev
    cmdline = ["python", "-m", "render.native", *argv]
    if a.cmd == "selftest":
        import mujoco
        from .core import orientation_selftest
        res = orientation_selftest()
        with mujoco.Renderer(mujoco.MjModel.from_xml_string("<mujoco/>"), 64, 64) as r:
            r.render()
            res["gpu_placement"] = gpu.placement()
            res["gpu_placement"]["gl"] = gpu.gl_strings(r)
        res["gpu_ok"] = res["gpu_placement"]["indices"] == [dev]
        print(json.dumps(res, indent=1))
        return 0 if res["ok"] and res["gpu_ok"] else 1
    from . import commands
    return {"replay": commands.replay, "still": commands.still, "live": commands.live,
            "bench": commands.bench}[a.cmd](a, cmdline)


if __name__ == "__main__":
    sys.exit(main())
