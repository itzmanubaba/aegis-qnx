"""GPU selection and placement evidence for the EGL renderer.

The contract (§0.2, §5.11) puts native rendering on GPU 1. MuJoCo's EGL backend honours MUJOCO_EGL_DEVICE_ID
(measured: 3D2-02). EGL contexts are *graphics* clients, so they do not appear in
``nvidia-smi --query-compute-apps`` (measured on this host, 2026-12-15: empty list while an EGL render ran on
GPU 1); ``nvidia-smi -q -d PIDS`` lists them with Type G. We record both queries and assert on the PIDS one.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import subprocess

DEFAULT_RENDER_GPU = 1


class GpuPlacementError(RuntimeError):
    pass


def configure(device: int | None = None) -> int:
    """Select EGL + the render GPU. Must be called before ``import mujoco``. Returns the device index."""
    if device is None:
        device = int(os.environ.get("AEGIS_GPU_RENDER", DEFAULT_RENDER_GPU))
    already = os.environ.get("MUJOCO_EGL_DEVICE_ID")
    if "mujoco" in sys.modules and (os.environ.get("MUJOCO_GL") != "egl" or already != str(device)):
        raise GpuPlacementError("mujoco was imported before render.native.gpu.configure(); "
                                "MUJOCO_GL/MUJOCO_EGL_DEVICE_ID would be ignored")
    os.environ["MUJOCO_GL"] = "egl"
    os.environ["MUJOCO_EGL_DEVICE_ID"] = str(device)
    os.environ["PYOPENGL_PLATFORM"] = "egl"
    return device


def _smi(args: list[str]) -> str:
    exe = shutil.which("nvidia-smi")
    if exe is None:
        raise GpuPlacementError("nvidia-smi not found")
    return subprocess.run([exe, *args], capture_output=True, text=True, timeout=20, check=True).stdout


def gpu_table() -> list[dict]:
    rows = []
    for line in _smi(["--query-gpu=index,pci.bus_id,uuid,name", "--format=csv,noheader"]).strip().splitlines():
        idx, bus, uuid, name = [x.strip() for x in line.split(",")]
        rows.append({"index": int(idx), "bus_id": _norm_bus(bus), "uuid": uuid, "name": name})
    return rows


def _norm_bus(bus: str) -> str:
    # "00000000:82:00.0" -> "82:00.0"
    return bus.strip().lower()[-7:]


def pids_by_gpu() -> dict[str, list[dict]]:
    """Parse ``nvidia-smi -q -d PIDS``: {bus_id: [{"pid", "type", "mem_mib"}]}."""
    out = _smi(["-q", "-d", "PIDS"])
    res: dict[str, list[dict]] = {}
    cur = None
    proc: dict | None = None
    for line in out.splitlines():
        m = re.match(r"^GPU ([0-9A-Fa-f:.]+)\s*$", line.strip())
        if m:
            cur = _norm_bus(m.group(1))
            res[cur] = []
            continue
        s = line.strip()
        if s.startswith("Process ID") and cur is not None:
            proc = {"pid": int(s.split(":")[1]), "type": None, "mem_mib": None}
            res[cur].append(proc)
        elif s.startswith("Type") and proc is not None:
            proc["type"] = s.split(":")[1].strip()
        elif s.startswith("Used GPU Memory") and proc is not None:
            v = s.split(":")[1].strip().split()[0]
            proc["mem_mib"] = int(v) if v.isdigit() else None
    return res


def placement(pid: int | None = None) -> dict:
    """Where does process ``pid`` (default: self) hold GPU contexts? Evidence dict for the sidecar."""
    pid = os.getpid() if pid is None else pid
    table = gpu_table()
    by_bus = {g["bus_id"]: g for g in table}
    pids = pids_by_gpu()
    found = []
    for bus, procs in pids.items():
        for p in procs:
            if p["pid"] == pid:
                g = by_bus.get(bus, {})
                found.append({"index": g.get("index"), "bus_id": bus, "uuid": g.get("uuid"), "type": p["type"],
                              "mem_mib": p["mem_mib"]})
    try:
        compute = _smi(["--query-compute-apps=pid,gpu_uuid,used_memory", "--format=csv,noheader"]).strip()
    except (subprocess.SubprocessError, GpuPlacementError) as exc:  # recorded, not fatal
        compute = f"error: {exc}"
    own_compute = [ln for ln in compute.splitlines() if ln.split(",")[0].strip() == str(pid)]
    return {"pid": pid, "gpus": table, "found": found, "indices": sorted({f["index"] for f in found}),
            "query_compute_apps_own_rows": own_compute,
            "query_compute_apps_note": "EGL contexts are graphics (Type G) clients; --query-compute-apps does not "
                                       "list them (measured). Placement is asserted from `nvidia-smi -q -d PIDS`.",
            "requested_egl_device": os.environ.get("MUJOCO_EGL_DEVICE_ID"),
            "mujoco_gl": os.environ.get("MUJOCO_GL")}


def assert_on(expected: int, evidence: dict) -> None:
    if evidence["indices"] != [expected]:
        raise GpuPlacementError(f"render process {evidence['pid']} holds contexts on GPU(s) {evidence['indices']}, "
                                f"expected exactly [{expected}]")


def gl_strings(renderer) -> dict:
    """GL_VENDOR/RENDERER/VERSION of a mujoco.Renderer's EGL context (both P100s report the same string)."""
    from OpenGL import GL  # PyOpenGL ships with mujoco
    renderer._gl_context.make_current()
    return {k: GL.glGetString(v).decode() for k, v in
            (("vendor", GL.GL_VENDOR), ("renderer", GL.GL_RENDERER), ("version", GL.GL_VERSION))}
