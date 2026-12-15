#!/usr/bin/env python3
"""Record a real AEGIS-QNX scenario run and render it natively with MuJoCo (offscreen EGL).

    # 1. run the scenario against the live QNX guest and record both arms at 60 Hz (sim time)
    source scripts/qnx_env.sh
    host_sim/.venv/bin/python host_sim/render_native.py record --target qnx --scenario full \\
        --port "$QNX_HOST_UDP_PORT" --drive-timeout-ms "$AEGIS_DRIVE_TIMEOUT_MS" --out <dir>
    # 2. render the recorded trajectory (GPU 1 via EGL) to an H.264 MP4
    MUJOCO_GL=egl MUJOCO_EGL_DEVICE_ID=1 host_sim/.venv/bin/python host_sim/render_native.py render --run <dir>

`record` is plant_bridge.run() unchanged (same scenario timeline, same invariants), plus a sampler
that copies PlantBridge.snapshot() every 1/60 s of sim time into trajectory.jsonl. `render` replays
those joint angles into a two-arm MuJoCo scene (left: unprotected AI policy arm with hard stops,
right: QNX-protected arm) and burns in the recorded QNX state/role per frame. The video is a REPLAY
of a recorded run, labelled as such in every frame; nothing in it is synthesised.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import aegis_params as P  # noqa: E402
import plant_bridge  # noqa: E402
from bridge import PlantBridge  # noqa: E402

FPS = 60


# ----------------------------------------------------------------------------- record
def record(args) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    frames: list[dict] = []
    holder: dict = {}

    class RecordingBridge(PlantBridge):
        def start(self) -> None:  # noqa: D401
            super().start()
            holder["stop"] = threading.Event()

            def sample() -> None:
                next_t = 0.0
                while not holder["stop"].is_set():
                    s = self.snapshot()
                    if s["t"] >= next_t:
                        frames.append({k: s[k] for k in ("t", "state", "role", "link_ok", "rogue", "freeze",
                                                         "margin_pct", "tau_ai")}
                                      | {"qnx_q": s["qnx"]["q"], "qnx_tau": s["qnx"]["tau"],
                                         "qnx_violated": s["qnx"]["violated"],
                                         "raw_q": s["raw"]["q"], "raw_violated": s["raw"]["violated"],
                                         "fallback_ticks": s["metrics"]["drive_fallback_ticks"]})
                        next_t = s["t"] + 1.0 / FPS
                    time.sleep(0.002)
            holder["thread"] = threading.Thread(target=sample, daemon=True)
            holder["thread"].start()

        def stop(self) -> None:
            if "stop" in holder:
                holder["stop"].set()
            super().stop()

    plant_bridge.PlantBridge = RecordingBridge
    ns = argparse.Namespace(host="127.0.0.1", port=args.port, target=args.target, start_mock=args.start_mock,
                            keep_mock=False, holdover_ms=3000, scenario=args.scenario, fault="none",
                            backend="mujoco", duration=0.0, drive_timeout_ms=args.drive_timeout_ms,
                            print_every=1.0)
    result = plant_bridge.run(ns)
    checks = plant_bridge.check(result, args.scenario, True)
    result["checks"] = [{"name": n, "pass": ok, "detail": d} for n, ok, d in checks]
    result["recorded_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    (out / "result.json").write_text(json.dumps(result, indent=1, default=str) + "\n")
    with open(out / "trajectory.jsonl", "w") as f:
        for fr in frames:
            f.write(json.dumps(fr, separators=(",", ":")) + "\n")
    n_ok = sum(1 for c in result["checks"] if c["pass"])
    print(f"[render_native] recorded {len(frames)} frames; invariants {n_ok}/{len(result['checks'])} -> {out}")
    return 0 if n_ok == len(result["checks"]) else 1


# ----------------------------------------------------------------------------- render
L1, L2 = 0.30, 0.60
ARM_DX = 0.75   # the two arms sit at x = -ARM_DX and x = +ARM_DX


def _limit_markers(prefix: str, x0: float) -> str:
    """Thin red wedges at the joint-0 hard limits (joint angle measured from hanging down)."""
    out = []
    for i, a in enumerate((P.Q_MIN[0], P.Q_MAX[0])):
        # direction of link 1 at angle a about +y: hanging-down vector (0,0,-1) rotated by a about y
        dx, dz = -math.sin(a), -math.cos(a)
        r0, r1 = 0.08, 0.22
        out.append(f'<geom name="{prefix}lim{i}" type="capsule" fromto="{x0 + dx * r0:.4f} -0.05 {dz * r0:.4f} '
                   f'{x0 + dx * r1:.4f} -0.05 {dz * r1:.4f}" size="0.012" rgba="0.85 0.18 0.18 1" '
                   f'contype="0" conaffinity="0"/>')
    return "\n".join(out)


def _arm(prefix: str, x0: float, rgba: str) -> str:
    return f"""
    <body name="{prefix}base" pos="{x0} 0 0">
      <geom type="cylinder" size="0.07 0.04" euler="90 0 0" rgba="0.25 0.27 0.30 1" contype="0" conaffinity="0"/>
      <body name="{prefix}l1">
        <joint name="{prefix}j0" type="hinge" axis="0 1 0"/>
        <geom name="{prefix}g1" type="capsule" fromto="0 0 0 0 0 -{L1}" size="0.035" rgba="{rgba}"
              contype="0" conaffinity="0"/>
        <body name="{prefix}l2" pos="0 0 -{L1}">
          <joint name="{prefix}j1" type="hinge" axis="0 1 0"/>
          <geom type="sphere" size="0.045" rgba="0.2 0.22 0.25 1" contype="0" conaffinity="0"/>
          <geom name="{prefix}g2" type="capsule" fromto="0 0 0 0 0 -{L2}" size="0.028" rgba="{rgba}"
                contype="0" conaffinity="0"/>
          <geom name="{prefix}ee" type="sphere" pos="0 0 -{L2}" size="0.04" rgba="0.95 0.95 0.95 1"
                contype="0" conaffinity="0"/>
        </body>
      </body>
    </body>"""


SCENE = """
<mujoco model="aegis_replay">
  <visual>
    <global offwidth="{w}" offheight="{h}"/>
    <quality shadowsize="4096"/>
    <headlight ambient="0.25 0.25 0.28" diffuse="0.5 0.5 0.5" specular="0.1 0.1 0.1"/>
  </visual>
  <asset>
    <texture name="grid" type="2d" builtin="checker" rgb1="0.11 0.12 0.14" rgb2="0.14 0.15 0.17"
             width="512" height="512"/>
    <material name="grid" texture="grid" texrepeat="8 8" reflectance="0.15"/>
    <texture name="sky" type="skybox" builtin="gradient" rgb1="0.10 0.11 0.13" rgb2="0.02 0.02 0.03"
             width="256" height="256"/>
  </asset>
  <worldbody>
    <light pos="0 -2 2.5" dir="0 1 -1" diffuse="0.8 0.8 0.8" castshadow="true"/>
    <light pos="0 2 2.5" dir="0 -1 -1" diffuse="0.3 0.3 0.35" castshadow="false"/>
    <geom type="plane" size="4 4 0.1" pos="0 0 -1.05" material="grid" contype="0" conaffinity="0"/>
    <geom type="box" size="1.55 0.04 0.03" pos="0 0.05 0.06" rgba="0.2 0.21 0.24 1" contype="0" conaffinity="0"/>
    {raw}
    {prot}
    {raw_lim}
    {prot_lim}
  </worldbody>
</mujoco>
"""

STATE_RGB = {"NOMINAL": (22, 163, 74), "CBF_CLAMPED": (245, 179, 1), "WATCHDOG": (240, 128, 60),
             "FAILOVER": (240, 128, 60), "ESTOP": (220, 50, 50), "INIT": (120, 120, 120), "NO LINK": (120, 120, 120)}


def render(args) -> int:
    os.environ.setdefault("MUJOCO_GL", "egl")
    import mujoco
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    import imageio_ffmpeg

    run = Path(args.run)
    result = json.loads((run / "result.json").read_text())
    recorded = [json.loads(line) for line in (run / "trajectory.jsonl").read_text().splitlines() if line]
    # Real-time replay: video frame k shows the latest recorded sample at or before sim time k/FPS
    # (the sampler occasionally skips a 1/60 s slot; those slots repeat the previous sample).
    frames, i = [], 0
    for k in range(int(recorded[-1]["t"] * FPS) + 1):
        while i + 1 < len(recorded) and recorded[i + 1]["t"] <= k / FPS + 1e-9:
            i += 1
        frames.append(recorded[i])
    w, h = args.width, args.height
    xml = SCENE.format(w=w, h=h, raw=_arm("r_", -ARM_DX, "0.85 0.85 0.88 1"),
                       prot=_arm("p_", ARM_DX, "0.85 0.85 0.88 1"),
                       raw_lim=_limit_markers("r_", -ARM_DX), prot_lim=_limit_markers("p_", ARM_DX))
    model = mujoco.MjModel.from_xml_string(xml)
    data = mujoco.MjData(model)
    renderer = mujoco.Renderer(model, height=h, width=w)
    cam = mujoco.MjvCamera()
    cam.lookat[:] = (0.0, 0.0, 0.14)   # full reach (z in [-0.9, 0.9]) fits between header and footer
    cam.distance, cam.azimuth, cam.elevation = 3.25, 90.0, -3.0

    gid = {n: mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, n) for n in ("r_g1", "r_g2", "p_g1", "p_g2")}
    jadr = {n: model.jnt_qposadr[mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_JOINT, n)]
            for n in ("r_j0", "r_j1", "p_j0", "p_j1")}

    def font(sz: int, bold: bool = False):
        for p in (f"/usr/share/fonts/truetype/dejavu/DejaVuSans{'-Bold' if bold else ''}.ttf",):
            if Path(p).exists():
                return ImageFont.truetype(p, sz)
        return ImageFont.load_default()

    f_big, f_mid, f_small = font(int(h * 0.040), True), font(int(h * 0.027), True), font(int(h * 0.022))
    out_mp4 = run / "aegis_native_replay.mp4"
    writer = imageio_ffmpeg.write_frames(str(out_mp4), (w, h), fps=FPS, codec="libx264", quality=None,
                                         bitrate=None, pix_fmt_out="yuv420p",
                                         output_params=["-crf", "23", "-preset", "medium", "-movflags", "+faststart"])
    writer.send(None)
    t0 = time.monotonic()
    for fr in frames:
        data.qpos[jadr["r_j0"]], data.qpos[jadr["r_j1"]] = fr["raw_q"]
        data.qpos[jadr["p_j0"]], data.qpos[jadr["p_j1"]] = fr["qnx_q"]
        mujoco.mj_forward(model, data)
        red, white, amber = (0.92, 0.22, 0.22, 1), (0.85, 0.85, 0.88, 1), (0.98, 0.72, 0.05, 1)
        rv = fr["raw_violated"]
        model.geom_rgba[gid["r_g1"]] = model.geom_rgba[gid["r_g2"]] = red if rv else white
        clamped = fr["state"] == "CBF_CLAMPED"
        model.geom_rgba[gid["p_g1"]] = model.geom_rgba[gid["p_g2"]] = (
            red if fr["qnx_violated"] else amber if clamped else white)
        renderer.update_scene(data, camera=cam)
        img = Image.fromarray(renderer.render())
        d = ImageDraw.Draw(img, "RGBA")
        # header
        d.rectangle([0, 0, w, int(h * 0.085)], fill=(0, 0, 0, 170))
        d.text((int(w * 0.02), int(h * 0.018)), "AEGIS-QNX", font=f_big, fill=(240, 240, 240))
        d.text((int(w * 0.17), int(h * 0.028)),
               f"native MuJoCo REPLAY of a recorded live run on {result['target']}  |  t = {fr['t']:5.2f} s",
               font=f_small, fill=(200, 200, 205))
        # arm captions
        d.text((int(w * 0.10), int(h * 0.11)), "UNPROTECTED AI POLICY ARM", font=f_mid, fill=(230, 230, 230))
        d.text((int(w * 0.60), int(h * 0.11)), "AEGIS-QNX PROTECTED ARM", font=f_mid, fill=(230, 230, 230))
        if rv:
            d.rectangle([int(w * 0.10), int(h * 0.16), int(w * 0.40), int(h * 0.205)], fill=(220, 50, 50, 230))
            d.text((int(w * 0.115), int(h * 0.165)), "JOINT LIMIT VIOLATION", font=f_mid, fill=(255, 255, 255))
        col = STATE_RGB.get(fr["state"], (120, 120, 120))
        d.rectangle([int(w * 0.60), int(h * 0.16), int(w * 0.93), int(h * 0.205)], fill=col + (230,))
        d.text((int(w * 0.615), int(h * 0.165)), f"{fr['state']}  |  {fr['role']}", font=f_mid,
               fill=(15, 15, 15) if fr["state"] == "CBF_CLAMPED" else (255, 255, 255))
        # footer: what is happening (from the recorded frame only)
        tags = [x for x, on in (("rogue AI torque", fr["rogue"]), ("AI inference freeze", fr["freeze"])) if on]
        foot = (f"AI request tau = ({fr['tau_ai'][0]:+6.1f}, {fr['tau_ai'][1]:+6.1f}) Nm   "
                f"QNX applied tau = ({fr['qnx_tau'][0]:+6.1f}, {fr['qnx_tau'][1]:+6.1f}) Nm   "
                f"CBF margin = {fr['margin_pct'][0]:.0f}% / {fr['margin_pct'][1]:.0f}%"
                + (f"   FAULT: {', '.join(tags)}" if tags else ""))
        d.rectangle([0, int(h * 0.93), w, h], fill=(0, 0, 0, 170))
        d.text((int(w * 0.02), int(h * 0.945)), foot, font=f_small, fill=(220, 220, 225))
        writer.send(np.ascontiguousarray(np.asarray(img)[:, :, :3]))
    writer.close()
    renderer.close()
    meta = {"source_run": str(run), "frames": len(frames), "recorded_samples": len(recorded), "fps": FPS,
            "size": [w, h],
            "raw_violation_samples": sum(int(f["raw_violated"]) for f in recorded),
            "qnx_violation_samples": sum(int(f["qnx_violated"]) for f in recorded),
            "render_wall_s": round(time.monotonic() - t0, 1),
            "egl_device": os.environ.get("MUJOCO_EGL_DEVICE_ID", "default"), "mujoco": mujoco.__version__}
    (run / "render_meta.json").write_text(json.dumps(meta, indent=1) + "\n")
    print(f"[render_native] {out_mp4} ({len(frames)} frames, {meta['render_wall_s']} s)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("--target", choices=["qnx", "mock"], default="qnx")
    r.add_argument("--start-mock", action="store_true")
    r.add_argument("--scenario", choices=sorted(plant_bridge.SCENARIOS), default="full")
    r.add_argument("--port", type=int, default=None)
    r.add_argument("--drive-timeout-ms", type=float, default=50.0)
    r.add_argument("--out", required=True)
    v = sub.add_parser("render")
    v.add_argument("--run", required=True)
    v.add_argument("--width", type=int, default=1280)
    v.add_argument("--height", type=int, default=720)
    a = ap.parse_args()
    return record(a) if a.cmd == "record" else render(a)


if __name__ == "__main__":
    sys.exit(main())
