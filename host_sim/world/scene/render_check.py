"""Scene acceptance run (contract §9 'scene'): compose, measure, render on GPU 1 (native EGL), write evidence.

    cd host_sim && MUJOCO_GL=egl MUJOCO_EGL_DEVICE_ID=1 ../host_sim/.venv/bin/python -m world.scene.render_check \
        [--out world/scene/evidence] [--all-cameras]

Writes ``<out>/<run_id>/`` with manifest.json (aegis.evidence.v2), stats.json and the stills (JPEG q=92).
Exit code 0 = every check PASS, 1 = at least one FAIL (the manifest records which).
SIMULATED ENVIRONMENT: the stills are MuJoCo renders of a modelled ICU bay, not photographs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import secrets
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import mujoco
import numpy as np

from . import EMPTY_CAMERAS, SCENE_CAMERAS, SCENE_VARIANTS, build_scene
from . import checks as C
from . import layout as L
from . import texgen

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]


def _git(*a) -> str:
    try:
        return subprocess.run(["git", *a], cwd=REPO, capture_output=True, text=True, check=True).stdout.strip()
    except Exception:
        return ""


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _finite(x):
    """JSON-safe: no NaN/Inf (contract §7.1)."""
    if isinstance(x, dict):
        return {k: _finite(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_finite(v) for v in x]
    if isinstance(x, (float, np.floating)):
        return float(x) if np.isfinite(x) else None
    if isinstance(x, np.integer):
        return int(x)
    return x


def non_background_fraction(img: np.ndarray, bg: np.ndarray, thr: int = 12) -> float:
    """Fraction of pixels that differ (max channel |diff| > thr) from a render of the same camera with every scene
    geom hidden (i.e. the skybox/clear colour alone)."""
    diff = np.abs(img.astype(np.int16) - bg.astype(np.int16)).max(axis=2)
    return float((diff > thr).mean())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(HERE / "evidence"))
    ap.add_argument("--all-cameras", action="store_true", help="also save every icu_bay camera still")
    ap.add_argument("--no-robot", action="store_true")
    a = ap.parse_args(argv)

    sha = _git("rev-parse", "--short=7", "HEAD") or "nogit00"
    dirty = "-dirty" if _git("status", "--porcelain", "--", "host_sim/world/scene") else ""
    now = datetime.now(timezone.utc)
    run_id = f"{now:%Y%m%dT%H%M%SZ}_{sha}{dirty}_{secrets.token_hex(2)}"
    out = Path(a.out) / run_id
    out.mkdir(parents=True, exist_ok=True)
    t_start = time.time()

    checks: dict[str, dict] = {}

    def check(name, ok, **info):
        checks[name] = {"result": "PASS" if ok else "FAIL", **info}

    # ---- textures are the committed, reproducible ones
    tex_diff = texgen.check()
    check("textures_reproducible", not tex_diff, mismatched=tex_diff, n=len(texgen.TEXTURES))

    # ---- both variants compile, names prefixed, statics only
    stats: dict = {"variants": {}}
    for v in SCENE_VARIANTS:
        s = mujoco.MjSpec()
        t0 = time.perf_counter()
        build_scene(s, v)
        m = s.compile()
        dt = time.perf_counter() - t0
        d = mujoco.MjData(m)
        mujoco.mj_forward(m, d)
        names = []
        for objtype, n in ((mujoco.mjtObj.mjOBJ_BODY, m.nbody), (mujoco.mjtObj.mjOBJ_GEOM, m.ngeom),
                           (mujoco.mjtObj.mjOBJ_LIGHT, m.nlight), (mujoco.mjtObj.mjOBJ_MATERIAL, m.nmat),
                           (mujoco.mjtObj.mjOBJ_TEXTURE, m.ntex), (mujoco.mjtObj.mjOBJ_MESH, m.nmesh)):
            names += [mujoco.mj_id2name(m, objtype, i) for i in range(n)]
        bad = [x for x in names if x and not x.startswith("scene_") and x != "world"]
        cams = [m.cam(i).name for i in range(m.ncam)]
        want_cams = list(SCENE_CAMERAS) if v == "icu_bay" else list(EMPTY_CAMERAS)
        site_err = C.site_errors(m, d, v)
        stats["variants"][v] = {
            "build_compile_s": dt, "nbody": m.nbody, "ngeom": m.ngeom, "nlight": m.nlight, "ncam": m.ncam,
            "nmat": m.nmat, "ntex": m.ntex, "nmesh": m.nmesh, "nq": m.nq, "nmocap": m.nmocap,
            "offscreen": [m.vis.global_.offwidth, m.vis.global_.offheight], "cameras": cams, "site_errors": site_err,
            "lights": [m.light(i).name for i in range(m.nlight)],
            "shadow_lights": [m.light(i).name for i in range(m.nlight) if m.light_castshadow[i]],
        }
        check(f"{v}_compiles_static", m.nq == 0 and m.nmocap == 0, nq=m.nq, nmocap=m.nmocap)
        check(f"{v}_names_prefixed", not bad, unprefixed=bad[:20])
        check(f"{v}_cameras", cams == want_cams, got=cams, want=want_cams)
        check(f"{v}_offscreen_1920x1080", (m.vis.global_.offwidth, m.vis.global_.offheight) == (1920, 1080))
        rm = site_err["robot_mount"]
        check(f"{v}_robot_mount_exact", rm["pos_err_m"] <= 0.005 and rm["quat_err"] <= 1e-6, **rm)
        others = {k: e for k, e in site_err.items() if k != "robot_mount"}
        check(f"{v}_sites_within_0.10m", all(e["pos_err_m"] <= 0.10 for e in others.values()))
        if v == "icu_bay":
            check("icu_bay_min_3_lights_with_shadow", m.nlight >= 3 and any(m.light_castshadow),
                  nlight=m.nlight)
            masses = {b: float(m.body_mass[m.body(b).id]) for b in L.MASSES_KG if b in [m.body(i).name
                                                                                       for i in range(m.nbody)]}
            missing = [b for b in L.MASSES_KG if b not in masses]
            wrong = {b: (masses[b], L.MASSES_KG[b]) for b in masses if abs(masses[b] - L.MASSES_KG[b]) > 1e-6}
            check("icu_bay_real_masses", not missing and not wrong, missing=missing, mismatched=wrong,
                  total_kg=sum(masses.values()))
            refl = [m.mat(i).name for i in range(m.nmat) if m.mat_reflectance[i] > 0]
            check("icu_bay_reflective_materials", len(refl) >= 3, reflective=refl)
            texd = [m.mat(i).name for i in range(m.nmat) if (m.mat_texid[i] >= 0).any()]
            check("icu_bay_textured_materials", len(texd) >= 8, textured=texd)
            for need in ("scene_monitor_screen", "scene_us_screen"):
                check(f"icu_bay_material_{need}", need in [m.mat(i).name for i in range(m.nmat)])
            rs = C.reach_sphere_distances(m, d)
            check("icu_bay_free_objects_outside_reach_sphere", all(x > L.REACH_KEEPOUT_R for x in rs.values()),
                  min_distance_m=rs, radius_m=L.REACH_KEEPOUT_R)

    # ---- robot test double: home pose + scan path
    robot_src = None
    m = d = None
    if not a.no_robot:
        try:
            m, d, robot_src = C.compose("icu_bay", robot=True)
        except C.RobotUnavailable as e:
            check("robot_attach", False, error=str(e))
        else:
            check("robot_attach", True, source=robot_src)
            hc = C.scene_contacts(m, d)
            clr = C.min_clearance(m, d, C.robot_collision_geoms(m), C._near_scene_geoms(m, d))
            check("robot_home_no_scene_contact", not hc, contacts=hc, min_clearance_m=clr[0], pair=clr[1:])
            pr = C.scan_path_check(m, d)
            ik_ok = all(w["ik_err_contact_m"] < 2e-3 for w in pr.windows.values())
            check("robot_scan_path_no_scene_contact", pr.contacts == 0 and pr.min_clearance_m > 0,
                  samples=pr.samples, contacts=pr.contacts, min_clearance_m=pr.min_clearance_m,
                  closest_pair=pr.closest_pair, windows=pr.windows, ik_converged=ik_ok,
                  note="TEST DOUBLE robot (Menagerie gen3) + ASSUMED window centres; robot-vs-scene only")
            stats["mj_step_s"] = {"icu_bay+gen3": C.step_cost(m, d)}
            m2, d2, _ = C.compose("empty", robot=True)
            stats["mj_step_s"]["empty+gen3"] = C.step_cost(m2, d2)
            m, d, _ = C.compose("icu_bay", robot=True)
    if m is None:
        m, d, _ = C.compose("icu_bay", robot=False)

    # ---- native EGL render on GPU 1
    from PIL import Image

    gl = os.environ.get("MUJOCO_GL", "")
    dev = os.environ.get("MUJOCO_EGL_DEVICE_ID", "")
    W, H = 1920, 1080
    r = mujoco.Renderer(m, H, W)
    renders = {}
    cams = list(SCENE_CAMERAS) if a.all_cameras else ["cam_hero"]
    hide = mujoco.MjvOption()
    hide.geomgroup[:] = 0  # every geom group off -> clear colour / skybox only
    for cam in cams:
        t0 = time.perf_counter()
        r.update_scene(d, cam)
        img = r.render()
        dt = time.perf_counter() - t0
        r.update_scene(d, cam, scene_option=hide)
        bg = r.render()
        frac = non_background_fraction(img, bg)
        fn = out / f"{cam}.jpg"
        Image.fromarray(img).save(fn, quality=92)
        renders[cam] = {"file": fn.name, "non_background_fraction": frac, "render_s": dt,
                        "mean_luma": float(img.mean())}
    check("cam_hero_native_egl_gt_30pct", gl == "egl" and renders["cam_hero"]["non_background_fraction"] > 0.30,
          MUJOCO_GL=gl, MUJOCO_EGL_DEVICE_ID=dev, **renders["cam_hero"])
    stats["renders"] = renders
    stats["robot_source"] = robot_src
    try:
        smi = subprocess.run(["nvidia-smi", "--query-gpu=index,name", "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=10).stdout.strip().splitlines()
    except Exception:
        smi = []
    stats["gpus"] = smi

    (out / "stats.json").write_text(json.dumps(_finite({"checks": checks, **stats}), indent=2, allow_nan=False))
    result = "PASS" if all(c["result"] == "PASS" for c in checks.values()) else "FAIL"
    outputs = [{"path": p.name, "sha256": _sha256(p), "bytes": p.stat().st_size} for p in sorted(out.iterdir())]
    manifest = {
        "schema": "aegis.evidence.v2",
        "run_id": run_id,
        "stream": "scene",
        "git_sha": _git("rev-parse", "HEAD"),
        "git_dirty": bool(dirty),
        "cmdline": " ".join([os.path.basename(sys.executable), "-m", "world.scene.render_check", *(argv or sys.argv[1:])]),
        "env": {"MUJOCO_GL": gl, "MUJOCO_EGL_DEVICE_ID": dev},
        "host": {"hostname_sha8": hashlib.sha256(socket.gethostname().encode()).hexdigest()[:8],
                 "python": platform.python_version(), "mujoco": mujoco.__version__},
        "started_utc": now.isoformat(timespec="seconds"),
        "wall_s": round(time.time() - t_start, 3),
        "simulated": True,
        "label": "SIMULATED ICU bay (MuJoCo render). Not a photograph. Not certified. Not a medical device.",
        "outputs": outputs,
        "checks": {k: v["result"] for k, v in checks.items()},
        "result": result,
    }
    (out / "manifest.json").write_text(json.dumps(_finite(manifest), indent=2, allow_nan=False))
    for k, v in checks.items():
        print(f"{v['result']:4s}  {k}")
    print(f"{result}  -> {out}")
    return 0 if result == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
