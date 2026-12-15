"""replay / still / live / bench implementations (imported after gpu.configure())."""
from __future__ import annotations

import json
import math
import os
import signal
import socket
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

from . import LIVE_SOCK_NAME, gpu, models
from .core import (FrameRenderer, RenderError, base_sidecar, orientation_selftest, sha256, write_json_atomic)
from .encode import Mp4Writer, ffmpeg_version, ffprobe
from .overlay import OverlaySpec
from .plantlog import REASON_BITS, Sample, Track, load_run


def _labels(manifest: dict, run_dir: str | Path | None = None) -> list[str]:
    """§1.6 footer labels, de-duplicated. Integrator: plantd's manifest always carries the SCRIPTED policy label
    (it does not know which brain answers); when the run dir has brain-serve's stats for a non-scripted model, the
    policy label shown is brain-serve's own (e.g. "NEURAL POLICY (...) on cuda:0"), so a neural run is never
    footnoted as scripted."""
    lab = manifest.get("labels")
    if isinstance(lab, dict):
        vals = [str(v) for v in lab.values() if v]
    elif isinstance(lab, list):
        vals = [str(v) for v in lab if v]
    else:
        return ["labels: none recorded in this run's manifest"]
    if run_dir is not None:
        bs = Path(run_dir) / "brain_stats.json"
        try:
            st = json.loads(bs.read_text()) if bs.is_file() else {}
        except (OSError, ValueError):
            st = {}
        bl = st.get("label")
        if isinstance(bl, str) and bl and st.get("model") not in (None, "expert") and not st.get("scripted", False):
            vals = [v for v in vals if not v.startswith("SCRIPTED REFERENCE POLICY")] + [bl]
    out = []
    for v in vals:
        if v not in out:
            out.append(v)
    return out


def _event_ticks(track: Track) -> list[tuple[float, str]]:
    keep = {"role_change", "state_change", "estop_latch", "fault_start", "contact_start", "policy_crash",
            "brain_switch", "hard_stop_hit", "limit_violation"}
    return [(float(e["sim_t"]), e["kind"]) for e in track.events
            if e.get("kind") in keep and isinstance(e.get("sim_t"), (int, float))]


def _size(s: str) -> tuple[int, int]:
    try:
        w, h = (int(x) for x in s.lower().split("x"))
    except ValueError as exc:
        raise SystemExit(f"--size must be WxH, got {s!r}") from exc
    if w < 64 or h < 64 or w > 3840 or h > 2160 or w % 2 or h % 2:
        raise SystemExit("--size: even width/height in 64..3840 x 64..2160")
    return w, h


def _placement_checked(fr: FrameRenderer, expected: int, allow_mismatch: bool) -> dict:
    ev = gpu.placement()
    ev["gl"] = fr.gl()
    ev["expected_index"] = expected
    ev["asserted"] = not allow_mismatch
    if not allow_mismatch:
        gpu.assert_on(expected, ev)
    return ev


def _prepare(args) -> tuple[Track, object, dict]:
    track = load_run(args.run_dir)
    rw = models.build(args.model_source, track.manifest, track.n_joints)
    print(f"[render.native] run {track.run_id}: {len(track.t)} samples, t=[{track.t0:.3f}, {track.t1:.3f}] s, "
          f"{track.n_joints} joints, model source {rw.source} ({rw.source_note})", flush=True)
    st = orientation_selftest()
    if not st["ok"]:
        raise RenderError(f"orientation self-test failed: {st}")
    return track, rw, st


# ----------------------------------------------------------------------------- replay
def replay(args, argv) -> int:
    t_wall = time.monotonic()
    if args.label is not None and not args.label.startswith("REPLAY"):
        raise SystemExit("--label for a replay must start with 'REPLAY' (§0.6: never present a replay as live)")
    track, rw, selftest = _prepare(args)
    w, h = _size(args.size)
    t0 = track.t0 if args.t0 is None else max(track.t0, args.t0)
    t1 = track.t1 if args.t1 is None else min(track.t1, args.t1)
    if not (t1 > t0) or not math.isfinite(args.speed) or not (0.01 <= args.speed <= 16):
        raise SystemExit("need t1 > t0 inside the log and 0.01 <= --speed <= 16")
    label = args.label or f"REPLAY of run {track.run_id} · {args.speed:g}x"
    if not label.startswith("REPLAY"):
        raise SystemExit("--label for a replay must start with 'REPLAY' (§0.6: never present a replay as live)")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fr = FrameRenderer(rw, w, h, args.quality, args.twins)
    interp_note = ("poses: linear interpolation between logged samples (states held)" if args.interp == "linear"
                   else "poses: latest logged sample held")
    spec = OverlaySpec(mode_label=label, labels=_labels(track.manifest, getattr(args, 'run_dir', None)), source_note=rw.source_note,
                       interp_note=interp_note, t_window=(t0, t1), segments=track.state_segments(),
                       fault_windows=track.fault_windows, event_ticks=_event_ticks(track), camera=args.camera)
    n = max(1, int(math.floor((t1 - t0) / args.speed * args.fps + 1e-9)) + 1)
    writer = Mp4Writer(out, w, h, args.fps, crf=args.crf)
    placement = None
    states_shown: dict[str, int] = {}
    try:
        for k in range(n):
            t = t0 + k * args.speed / args.fps
            s = track.sample(min(t, t1), args.interp)
            states_shown[s.state] = states_shown.get(s.state, 0) + 1
            writer.write(fr.render(s, args.camera, spec))
            if placement is None:
                placement = _placement_checked(fr, args.gpu, args.allow_gpu_mismatch)
                print(f"[render.native] GPU placement: indices {placement['indices']} "
                      f"({placement['gl']['renderer']}), expected {args.gpu}", flush=True)
            if args.progress and k % max(1, n // 10) == 0:
                print(f"[render.native] frame {k}/{n} t={t:.3f}", flush=True)
        writer.close()
    except BaseException:
        writer.abort()
        raise
    finally:
        fr.close()
    probe = ffprobe(out)
    wall = time.monotonic() - t_wall
    side = base_sidecar("replay", argv)
    side.update({
        "run_id": track.run_id, "source_kind": track.source_kind, "inputs": track.inputs,
        "model_source": rw.source, "model_note": rw.source_note, "camera": args.camera, "twins": args.twins,
        "size": [w, h], "fps": args.fps, "speed": args.speed, "t0": t0, "t1": t1, "interp": args.interp,
        "label": label, "labels_burned": spec.labels, "quality": fr.quality, "scene_flags": fr.flags,
        "frames_written": n, "states_shown_frames": states_shown,
        "render_stats": {k: (round(v, 3) if isinstance(v, float) else v) for k, v in fr.stats.items()},
        "render_fps_measured": round(fr.stats["frames"] / max(fr.stats["render_s"], 1e-9), 1),
        "wall_s": round(wall, 2), "orientation_selftest": selftest, "gpu_placement": placement,
        "ffmpeg": ffmpeg_version(), "ffprobe": probe,
        "expected_duration_s": round(n / args.fps, 3),
        "output": {"path": str(out), "sha256": sha256(out), "bytes": out.stat().st_size},
        "ended_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    })
    side_path = out.with_suffix(".json")
    write_json_atomic(side_path, side)
    print(f"[render.native] wrote {out} ({probe['frames']} frames, {probe['duration_s']:.2f} s, "
          f"{probe['codec']}/{probe['pix_fmt']} {probe['fps']:g} fps) + {side_path.name}; "
          f"render {side['render_fps_measured']} fps, wall {side['wall_s']} s", flush=True)
    if probe["frames"] != n:
        print(f"[render.native] ERROR: ffprobe counted {probe['frames']} frames, wrote {n}", file=sys.stderr)
        return 1
    return 0


# ----------------------------------------------------------------------------- still
def still(args, argv) -> int:
    track, rw, selftest = _prepare(args)
    w, h = _size(args.size)
    if not (track.t0 <= args.t <= track.t1):
        raise SystemExit(f"--t {args.t} outside the log [{track.t0}, {track.t1}]")
    fr = FrameRenderer(rw, w, h, args.quality, args.twins)
    spec = OverlaySpec(mode_label=f"REPLAY of run {track.run_id} · still", labels=_labels(track.manifest, getattr(args, 'run_dir', None)),
                       source_note=rw.source_note, interp_note="pose: latest logged sample held",
                       t_window=(track.t0, track.t1), segments=track.state_segments(),
                       fault_windows=track.fault_windows, event_ticks=_event_ticks(track), camera=args.camera)
    s = track.sample(args.t, "hold")
    img = fr.render(s, args.camera, spec, overlay=not args.no_overlay)
    placement = _placement_checked(fr, args.gpu, args.allow_gpu_mismatch)
    fr.close()
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.name}.tmp{out.suffix}")
    Image.fromarray(img).save(tmp)
    os.replace(tmp, out)
    side = base_sidecar("still", argv)
    side.update({"run_id": track.run_id, "inputs": track.inputs, "model_source": rw.source, "t": args.t,
                 "sample_t": float(track.t[s.index]), "state": s.state, "role": s.role, "camera": args.camera,
                 "twins": args.twins, "size": [w, h], "quality": fr.quality, "scene_flags": fr.flags,
                 "orientation_selftest": selftest, "gpu_placement": placement,
                 "output": {"path": str(out), "sha256": sha256(out), "bytes": out.stat().st_size}})
    write_json_atomic(out.with_suffix(".json"), side)
    print(f"[render.native] wrote {out} (t={args.t}, state {s.state}, GPU {placement['indices']})", flush=True)
    return 0


# ----------------------------------------------------------------------------- live
def _sample_from_frames(pose: dict, telem: dict | None) -> Sample:
    twins = {tw: {"q": np.asarray(v["q"], dtype=np.float64),
                  **({"probe_force_n": v["probe_force_n"]} if isinstance(v.get("probe_force_n"), (int, float))
                     else {})}
             for tw, v in (pose.get("twins") or {}).items() if v.get("q") is not None}
    q = (telem or {}).get("qnx") or {}   # pose-frame q is what is drawn; telem only adds QNX state
    humans = {k: np.asarray(v, dtype=np.float64) for k, v in (pose.get("humans") or {}).items()}
    return Sample(t=float(pose["sim_t"]), twins=twins, state=q.get("state") or "UNKNOWN",
                  role=q.get("role") or "UNKNOWN", reasons=[r for r in (q.get("reasons") or []) if r in REASON_BITS],
                  clamp=[bool(c) for c in q["clamp"]] if isinstance(q.get("clamp"), list) else None,
                  epoch=q.get("epoch"), humans=humans, faults=list((telem or {}).get("faults_active") or []),
                  index=int(pose.get("seq") or 0))


def _write_jpeg_atomic(path: Path, img: np.ndarray, quality: int) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    Image.fromarray(img).save(tmp, format="JPEG", quality=quality)
    os.replace(tmp, path)


def live(args, argv) -> int:
    run = Path(args.run_dir)
    if not run.is_dir():
        raise SystemExit(f"--run-dir {run} is not a directory")
    manifest_p = run / "manifest.json"
    manifest = json.loads(manifest_p.read_text()) if manifest_p.exists() else {}
    n_j = len((manifest.get("robot") or {}).get("joint_names") or []) or args.joints
    rw = models.build(args.model_source, manifest, n_j)
    w, h = _size(args.size)
    cams = [c for c in args.cameras.split(",") if c]
    selftest = orientation_selftest()
    if not selftest["ok"]:
        raise RenderError(f"orientation self-test failed: {selftest}")
    fr = FrameRenderer(rw, w, h, args.quality, args.twins)
    for c in cams:
        fr._camera(c)
    sub = run / "sub"
    sub.mkdir(mode=0o700, exist_ok=True)
    out_dir = run / "render"
    out_dir.mkdir(mode=0o700, exist_ok=True)
    sock_path = sub / LIVE_SOCK_NAME
    if sock_path.exists():
        sock_path.unlink()
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    sock.bind(str(sock_path))
    sock.setblocking(False)
    status_path = out_dir / "live_status.json"
    side = base_sidecar("live", argv)
    side.update({"run_dir": str(run), "model_source": rw.source, "model_note": rw.source_note, "cameras": cams,
                 "size": [w, h], "fps_target": args.fps, "quality": fr.quality, "scene_flags": fr.flags,
                 "socket": str(sock_path), "orientation_selftest": selftest, "gpu_placement": None})
    label = "LIVE · native MuJoCo render"
    spec = OverlaySpec(mode_label=label, labels=_labels(manifest), source_note=rw.source_note)
    pose = telem = None
    last_rx = None
    t_start = time.monotonic()
    period = 1.0 / args.fps
    next_t = t_start
    written = 0
    rx = {"datagrams": 0, "pose": 0, "telem": 0, "bad": 0, "max_per_cycle": 0}
    print(f"[render.native] live: listening on {sock_path}; cameras {cams} -> {out_dir}", flush=True)

    def _term(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, _term)
    try:
        while True:
            now = time.monotonic()
            if args.duration and now - t_start >= args.duration:
                break
            got = 0
            for _ in range(args.max_drain):           # bounded drain: never an unbounded recv loop
                try:
                    data = sock.recv(1 << 20)
                except BlockingIOError:
                    break
                got += 1
                try:
                    f = json.loads(data)
                except ValueError:
                    rx["bad"] += 1
                    continue
                if f.get("schema") == "aegis.pose.v1":
                    pose, last_rx = f, now
                    rx["pose"] += 1
                elif f.get("schema") == "aegis.telem.v2":
                    telem = f
                    rx["telem"] += 1
            rx["datagrams"] += got
            rx["max_per_cycle"] = max(rx["max_per_cycle"], got)
            if pose is not None:
                s = _sample_from_frames(pose, telem)
                age = now - last_rx
                spec.mode_label = label if age <= args.stale_s else f"STALE · no pose frame for {age:.1f} s"
                for c in cams:
                    spec.camera = c
                    img = fr.render(s, c, spec)
                    _write_jpeg_atomic(out_dir / f"snapshot_{c}.jpg", img, args.jpeg_quality)
                    written += 1
                if side["gpu_placement"] is None:
                    side["gpu_placement"] = _placement_checked(fr, args.gpu, args.allow_gpu_mismatch)
                    print(f"[render.native] GPU placement: indices {side['gpu_placement']['indices']}", flush=True)
            st = {"schema": "aegis.render.live.v1", "wall_ns": time.time_ns(), "snapshots_written": written,
                  "last_pose_seq": pose.get("seq") if pose else None,
                  "last_pose_sim_t": pose.get("sim_t") if pose else None,
                  "pose_age_s": round(now - last_rx, 3) if last_rx else None, "rx": dict(rx),
                  "render_fps_measured": round(fr.stats["frames"] / max(fr.stats["render_s"], 1e-9), 1),
                  "gpu_indices": side["gpu_placement"]["indices"] if side["gpu_placement"] else None}
            write_json_atomic(status_path, st)
            next_t += period
            delay = next_t - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            else:
                next_t = time.monotonic()
    except KeyboardInterrupt:
        pass
    finally:
        sock.close()
        if sock_path.exists():
            sock_path.unlink()
        fr.close()
        side.update({"snapshots_written": written, "rx": rx,
                     "ended_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
        write_json_atomic(out_dir / "live.json", side)
    print(f"[render.native] live: {written} snapshots, rx {rx}", flush=True)
    return 0


# ----------------------------------------------------------------------------- bench (any MJCF, e.g. Menagerie)
def bench(args, argv) -> int:
    import mujoco
    from . import look
    m = mujoco.MjModel.from_xml_path(str(Path(args.mjcf).resolve()))
    d = mujoco.MjData(m)
    mujoco.mj_forward(m, d)
    w, h = _size(args.size)
    q = look.apply(m, w, h, args.quality)
    r = mujoco.Renderer(m, h, w, max_geom=20000)
    flags = look.scene_flags(r.scene)
    cam = args.camera if args.camera else -1
    r.update_scene(d, camera=cam)
    r.render()
    ts = []
    for _ in range(args.frames):
        t = time.perf_counter()
        r.update_scene(d, camera=cam)
        look.scene_flags(r.scene)
        img = r.render()
        ts.append(time.perf_counter() - t)
    ev = gpu.placement()
    ev["gl"] = gpu.gl_strings(r)
    r.close()
    ts = np.array(ts) * 1e3
    res = {"mjcf": str(args.mjcf), "size": [w, h], "quality": q, "scene_flags": flags, "frames": args.frames,
           "ms_mean": round(float(ts.mean()), 2), "ms_p99": round(float(np.percentile(ts, 99)), 2),
           "fps_mean": round(1000.0 / float(ts.mean()), 1), "nonblack_frac": round(float((img.max(-1) > 8).mean()), 3),
           "gpu_placement": ev}
    print(json.dumps({k: v for k, v in res.items() if k != "gpu_placement"} | {"gpu": ev["indices"]}))
    if args.out:
        Image.fromarray(img).save(args.out)
        write_json_atomic(Path(args.out).with_suffix(".json"), base_sidecar("bench", argv) | res)
    return 0
