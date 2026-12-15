"""Frame rendering: one MjModel, one MjData per twin, one or two panes, state FX, overlays."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
import time
from pathlib import Path

import mujoco
import numpy as np

from . import SCHEMA_SIDECAR, fx, gpu, look
from .overlay import OverlaySpec, Painter

TWIN_MODES = ("split", "P", "U", "ghost")


class RenderError(RuntimeError):
    pass


class FrameRenderer:
    def __init__(self, rw, width: int, height: int, tier: str = "high", twins: str = "split"):
        if twins not in TWIN_MODES:
            raise RenderError(f"--twins must be one of {TWIN_MODES}")
        if twins in ("split", "U", "ghost") and "U" not in rw.data:
            raise RenderError("model has no U twin")
        self.rw, self.w, self.h, self.twins = rw, width, height, twins
        self.pane_w = width // 2 if twins == "split" else width
        self.quality = look.apply(rw.model, self.pane_w, height, tier)
        self.r = mujoco.Renderer(rw.model, height=height, width=self.pane_w, max_geom=20000)
        self.flags = look.scene_flags(self.r.scene)
        self.painter = Painter(width, height)
        self._opt = mujoco.MjvOption()
        self._pert = mujoco.MjvPerturb()
        self.stats = {"frames": 0, "render_s": 0.0, "fx_geoms": 0, "ghost_geoms": 0}

    def panes(self) -> list[tuple[str, int, int]]:
        if self.twins == "split":
            return [("U", 0, self.pane_w), ("P", self.pane_w, self.w)]
        return [("P+ghost" if self.twins == "ghost" else self.twins, 0, self.w)]

    def _camera(self, name: str):
        if mujoco.mj_name2id(self.rw.model, mujoco.mjtObj.mjOBJ_CAMERA, name) < 0:
            raise RenderError(f"camera {name!r} not in model; have {self.rw.cameras}")
        return name

    def _pane(self, twin: str, sample, camera: str) -> np.ndarray:
        rw = self.rw
        td = sample.twins.get(twin)
        if td is None or td.get("q") is None:
            raise RenderError(f"sample has no {twin} twin")
        d = rw.apply(twin, td["q"], sample.humans)
        self.r.update_scene(d, camera=self._camera(camera))
        for f, v in ((mujoco.mjtRndFlag.mjRND_SHADOW, 1), (mujoco.mjtRndFlag.mjRND_REFLECTION, 1),
                     (mujoco.mjtRndFlag.mjRND_SKYBOX, 1), (mujoco.mjtRndFlag.mjRND_HAZE, 1)):
            self.r.scene.flags[f] = v
        self.stats["fx_geoms"] += fx.apply(self.r.scene, fx.plan(twin, sample, rw))
        if self.twins == "ghost" and twin == "P" and "U" in sample.twins:
            start = self.r.scene.ngeom
            du = rw.apply("U", sample.twins["U"]["q"], sample.humans)
            mujoco.mjv_addGeoms(rw.model, du, self._opt, self._pert, mujoco.mjtCatBit.mjCAT_DYNAMIC, self.r.scene)
            self.stats["ghost_geoms"] += fx.ghost(self.r.scene, start, rw.robot_geoms)
        return self.r.render()

    def render(self, sample, camera: str, spec: OverlaySpec, overlay: bool = True) -> np.ndarray:
        t = time.perf_counter()
        img = np.empty((self.h, self.w, 3), dtype=np.uint8)
        for twin, x0, x1 in self.panes():
            img[:, x0:x1] = self._pane(twin.split("+")[0], sample, camera)
        self.stats["render_s"] += time.perf_counter() - t
        self.stats["frames"] += 1
        if overlay:
            img = self.painter.draw(img, spec, sample, self.panes())
        return img

    def gl(self) -> dict:
        return gpu.gl_strings(self.r)

    def close(self) -> None:
        self.r.close()


# ----------------------------------------------------------------------------- orientation self-test (3D3-09)
def orientation_selftest(device_note: str = "") -> dict:
    """Render a known scene (green floor below, red box above) and check rows come out top-down.

    Classic ``mujoco.Renderer.render()`` already flips the GL bottom-up buffer; this test catches anyone adding the
    customary ``[::-1]`` again or swapping in a renderer with a different convention.
    """
    xml = """<mujoco><visual><global offwidth="160" offheight="120"/></visual><worldbody>
      <light pos="0 0 5" dir="0 0 -1"/>
      <geom type="plane" size="20 20 .1" rgba="0 1 0 1"/>
      <geom type="box" pos="0 6 4" size="6 .1 1.5" rgba="1 0 0 1"/>
      <camera name="c" pos="0 -2 1.5" xyaxes="1 0 0 0 0 1"/></worldbody></mujoco>"""
    m = mujoco.MjModel.from_xml_string(xml)
    d = mujoco.MjData(m)
    mujoco.mj_forward(m, d)
    with mujoco.Renderer(m, 120, 160) as r:
        r.update_scene(d, camera="c")
        img = r.render().astype(np.float64)
    top, bot = img[:60], img[60:]
    green_bot = bot[..., 1].mean() - bot[..., 0].mean()
    red_top = top[..., 0].mean() - top[..., 1].mean()
    ok = bool(green_bot > 30 and red_top > 5)
    return {"ok": ok, "green_minus_red_bottom": round(green_bot, 1), "red_minus_green_top": round(red_top, 1),
            "convention": "rows top-down (row 0 = top of image)"}


# ----------------------------------------------------------------------------- sidecar
def sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


def git_info() -> dict:
    root = Path(__file__).resolve().parents[3]
    try:
        sha = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True,
                             check=True, timeout=10).stdout.strip()
        dirty = bool(subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"],
                                    capture_output=True, text=True, timeout=10).stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return {"git_sha": None, "git_dirty": None}
    return {"git_sha": sha, "git_dirty": dirty}


def write_json_atomic(path: str | Path, obj: dict) -> None:
    p = Path(path)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(obj, indent=1, allow_nan=False) + "\n")
    os.replace(tmp, p)


def base_sidecar(kind: str, cmdline: list[str]) -> dict:
    return {"schema": SCHEMA_SIDECAR, "kind": kind, "cmdline": cmdline,
            "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "mujoco": mujoco.__version__, "python": platform.python_version(), **git_info(),
            "host": {"node": platform.node(), "cpus": os.cpu_count()}}
