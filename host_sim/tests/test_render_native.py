"""render-native tests (contract §5.11, §9 render-native acceptance).

CPU tests (always run): plantlog reader, interpolation, fault windows, overlay, H.264 writer + ffprobe.
GPU tests (``-m gpu``): run ``python -m render.native`` in a subprocess (MUJOCO_GL must be set before mujoco is
imported, and other tests in this session import mujoco), against the committed fixture
``host_sim/render/fixtures/v1_mock_full`` — a real v1 run recorded against the Linux mock target (not QNX).
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

HOST_SIM = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HOST_SIM))

from render.native import plantlog as PL  # noqa: E402
from render.native.encode import Mp4Writer, ffprobe  # noqa: E402
from render.native.overlay import OverlaySpec, Painter  # noqa: E402

FIXTURE = HOST_SIM / "render" / "fixtures" / "v1_mock_full"
PY = sys.executable


def _cli(*args, timeout=600, env=None):
    e = dict(os.environ, PYTHONPATH=str(HOST_SIM))
    e.pop("MUJOCO_GL", None)
    e.pop("MUJOCO_EGL_DEVICE_ID", None)
    e.update(env or {})
    return subprocess.run([PY, "-m", "render.native", *args], cwd=HOST_SIM, env=e, capture_output=True,
                          text=True, timeout=timeout)


# ----------------------------------------------------------------------------- CPU
def test_fixture_is_a_real_v1_capture():
    man = json.loads((FIXTURE / "manifest.json").read_text())
    assert man["capture"]["tool"] == "render.native capture-v1"
    assert man["labels"]["target"] == "LINUX MOCK TARGET — NOT QNX"
    res = json.loads((FIXTURE / "result.json").read_text())
    assert all(c["pass"] for c in res["checks"]), res["checks"]


def test_load_run_fixture():
    tr = PL.load_run(FIXTURE)
    assert tr.n_joints == 2 and set(tr.twins) == {"P", "U"}
    assert np.all(np.diff(tr.t) > 0)
    assert len(tr.t) == len(tr.state) == len(tr.role) > 1000
    assert {"NOMINAL", "CBF_CLAMPED", "FAILOVER", "ESTOP", "WATCHDOG"} <= set(tr.state)
    assert "SHADOW" in tr.role
    assert tr.twins["U"]["violated"].any() and not tr.twins["P"]["violated"].any()
    names = {w[0] for w in tr.fault_windows}
    assert {"rogue_torque", "policy_freeze"} <= names
    assert all(a < b for _, a, b in tr.fault_windows)
    assert tr.run_id == json.loads((FIXTURE / "manifest.json").read_text())["run_id"]
    assert all(len(i["sha256"]) == 64 for i in tr.inputs)


def test_sample_hold_and_linear():
    tr = PL.load_run(FIXTURE)
    i = 500
    ta, tb = tr.t[i], tr.t[i + 1]
    qa, qb = tr.twins["P"]["q"][i], tr.twins["P"]["q"][i + 1]
    tm = 0.5 * (ta + tb)
    s_hold = tr.sample(tm, "hold")
    s_lin = tr.sample(tm, "linear")
    assert np.allclose(s_hold.twins["P"]["q"], qa)
    assert np.allclose(s_lin.twins["P"]["q"], 0.5 * (qa + qb))
    assert s_lin.state == tr.state[i] and s_lin.index == i
    # outside the log: clamped to the ends, never extrapolated
    assert np.allclose(tr.sample(tr.t0 - 5).twins["P"]["q"], tr.twins["P"]["q"][0])
    assert np.allclose(tr.sample(tr.t1 + 5, "linear").twins["P"]["q"], tr.twins["P"]["q"][-1])
    with pytest.raises(ValueError):
        tr.sample(tm, "cubic")


def test_faults_at_and_segments():
    tr = PL.load_run(FIXTURE)
    name, a, b = next(w for w in tr.fault_windows if w[0] == "rogue_torque")
    assert "rogue_torque" in tr.sample(0.5 * (a + b)).faults
    assert "rogue_torque" not in tr.sample(a - 0.05).faults
    segs = tr.state_segments()
    assert segs[0][0] == tr.t0 and segs[-1][1] == tr.t1
    assert all(segs[k][2] != segs[k + 1][2] for k in range(len(segs) - 1))


def _write_chunk(d: Path, **arrays):
    (d / "plantlog").mkdir(parents=True, exist_ok=True)
    np.savez(d / "plantlog" / "plantlog_00000.npz", **arrays)


def test_missing_and_nonfinite_rejected(tmp_path):
    _write_chunk(tmp_path / "a", t=np.array([0.0, 0.01]))
    with pytest.raises(PL.PlantlogError, match="P_q"):
        PL.load_run(tmp_path / "a")
    _write_chunk(tmp_path / "b", t=np.array([0.0, 0.01]), P_q=np.array([[0.0, np.nan], [0.0, 0.0]]))
    with pytest.raises(PL.PlantlogError, match="non-finite"):
        PL.load_run(tmp_path / "b")
    _write_chunk(tmp_path / "c", t=np.array([0.0, 0.0]), P_q=np.zeros((2, 2)))
    with pytest.raises(PL.PlantlogError, match="increasing"):
        PL.load_run(tmp_path / "c")


def test_v2_codes_and_reason_bits(tmp_path):
    _write_chunk(tmp_path, t=np.array([0.0, 0.01, 0.02]), P_q=np.zeros((3, 7)),
                 qnx_state=np.array([1, 2, 9], dtype=np.uint8), qnx_role=np.array([1, 1, 2], dtype=np.uint8),
                 qnx_reasons=np.array([0, 1 | 4, 1 << 8], dtype=np.uint32))
    tr = PL.load_run(tmp_path)
    assert tr.state == ["NOMINAL", "CBF_CLAMPED", "PROTECTIVE_STOP"] and tr.role[-1] == "SHADOW"
    assert tr.sample(0.01).reasons == ["CLAMP_JOINT_POS", "TORQUE_SAT"]
    assert tr.sample(0.02).reasons == ["SSM_STOP"]


def test_frames_jsonl_loader(tmp_path):
    # SYNTHETIC frames (test code only, contract §10.3) exercising the §5.6 frame format
    lines = [{"schema": "aegis.world.manifest.v1", "run_id": "synthetic_test", "robot": {"name": "planar2"}}]
    for k in range(5):
        t = 0.1 * k
        lines.append({"schema": "aegis.pose.v1", "run_id": "synthetic_test", "seq": k, "sim_t": t, "wall_ns": 0,
                      "twins": {"P": {"q": [t, -t], "bodies": {}, "probe_force_n": 1.0, "contacts": []},
                                "U": {"q": [2 * t, 0.0], "bodies": {}, "probe_force_n": 2.0, "contacts": []}},
                      "humans": {"nurse_pelvis": [t, 0, 1, 1, 0, 0, 0]}})
        lines.append({"schema": "aegis.telem.v2", "seq": k, "sim_t": t, "wall_ns": 0,
                      "qnx": {"state": "CBF_CLAMPED" if k >= 3 else "NOMINAL", "role": "PRIMARY",
                              "reasons": ["CLAMP_JOINT_POS"] if k >= 3 else []}})
    lines.append({"schema": "aegis.event.v1", "id": 1, "sim_t": 0.15, "kind": "fault_start", "source": "plant",
                  "severity": "warn", "twin": None, "detail": {"name": "shove"}})
    p = tmp_path / "f.jsonl"
    p.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    tr = PL.load_run(p)
    assert tr.run_id == "synthetic_test" and tr.source_kind == "frames_jsonl"
    s = tr.sample(0.35, "linear")
    assert np.allclose(s.twins["P"]["q"], [0.35, -0.35])
    assert s.state == "CBF_CLAMPED" and s.reasons == ["CLAMP_JOINT_POS"]
    assert s.faults == ["shove"]
    assert np.allclose(s.humans["nurse_pelvis"][:3], [0.35, 0, 1])


def test_overlay_draws_labels_without_mutating_input():
    tr = PL.load_run(FIXTURE)
    name, a, b = next(w for w in tr.fault_windows if w[0] == "rogue_torque")
    s = tr.sample(0.5 * (a + b))
    img = np.full((360, 640, 3), 90, dtype=np.uint8)
    spec = OverlaySpec(mode_label="REPLAY of run x · 0.25x", labels=["LINUX MOCK TARGET — NOT QNX"],
                       source_note="geometry: test", t_window=(tr.t0, tr.t1), segments=tr.state_segments(),
                       fault_windows=tr.fault_windows)
    out = Painter(640, 360).draw(img, spec, s, [("U", 0, 320), ("P", 320, 640)])
    assert out.shape == img.shape and out.dtype == np.uint8
    assert (img == 90).all()
    assert (out != 90).any(axis=2).mean() > 0.05


def test_mp4_writer_and_ffprobe(tmp_path):
    out = tmp_path / "x.mp4"
    w = Mp4Writer(out, 320, 240, 30)
    for k in range(45):
        f = np.zeros((240, 320, 3), dtype=np.uint8)
        f[:, : 7 * k % 320] = 200
        w.write(f)
    w.close()
    pr = ffprobe(out)
    assert pr["codec"] == "h264" and pr["pix_fmt"] == "yuv420p"
    assert pr["frames"] == 45 and abs(pr["fps"] - 30) < 1e-6 and abs(pr["duration_s"] - 1.5) < 0.05
    assert not (tmp_path / "x.mp4.part.mp4").exists()
    with pytest.raises(Exception):
        Mp4Writer(tmp_path / "odd.mp4", 321, 240, 30)


def test_replay_label_must_say_replay():
    r = _cli("replay", "--run-dir", str(FIXTURE), "--out", "/dev/null", "--label", "LIVE take")
    assert r.returncode != 0 and "REPLAY" in (r.stderr + r.stdout)


# ----------------------------------------------------------------------------- GPU (EGL on GPU 1)
@pytest.mark.gpu
def test_selftest_orientation_and_gpu1():
    r = _cli("selftest", "--gpu", "1")
    assert r.returncode == 0, r.stdout + r.stderr
    j = json.loads(r.stdout)
    assert j["ok"] and j["gpu_ok"] and j["gpu_placement"]["indices"] == [1]
    assert "P100" in j["gpu_placement"]["gl"]["renderer"]


@pytest.mark.gpu
def test_replay_fixture_to_mp4(tmp_path):
    out = tmp_path / "rep.mp4"
    r = _cli("replay", "--run-dir", str(FIXTURE), "--t0", "2.0", "--t1", "4.0", "--speed", "0.5", "--fps", "30",
             "--size", "640x360", "--camera", "cam_hero", "--twins", "split", "--out", str(out))
    assert r.returncode == 0, r.stdout + r.stderr
    side = json.loads(out.with_suffix(".json").read_text())
    pr = side["ffprobe"]
    n = side["frames_written"]
    assert n == 121                                   # (4.0 - 2.0) / 0.5 * 30 + 1
    assert pr["frames"] == n and abs(pr["fps"] - 30) < 1e-6 and pr["codec"] == "h264"
    assert abs(pr["duration_s"] - n / 30) < 0.1
    assert side["gpu_placement"]["indices"] == [1] and side["gpu_placement"]["asserted"]
    assert side["label"].startswith("REPLAY of run ") and side["label"].endswith("· 0.5x")
    assert side["orientation_selftest"]["ok"]
    assert side["model_source"] == "planar2_v1"
    assert side["output"]["sha256"] and side["output"]["bytes"] == out.stat().st_size
    assert "CBF_CLAMPED" in side["states_shown_frames"]
    assert side["quality"]["msaa_samples"] == 8 and side["scene_flags"]["shadow"]


def _png(path):
    from PIL import Image
    return np.asarray(Image.open(path).convert("RGB")).astype(int)


@pytest.mark.gpu
def test_state_fx_colours(tmp_path):
    tr = PL.load_run(FIXTURE)
    # first sample where P is CBF_CLAMPED and U is beyond its limit (recorded flags)
    k = next(i for i in range(len(tr.t)) if tr.state[i] == "CBF_CLAMPED" and tr.twins["U"]["violated"][i])
    t = float(tr.t[k])
    outs = {}
    for twins in ("P", "U"):
        o = tmp_path / f"{twins}.png"
        r = _cli("still", "--run-dir", str(FIXTURE), "--t", f"{t:.6f}", "--twins", twins, "--camera", "cam_side",
                 "--size", "640x480", "--no-overlay", "--out", str(o))
        assert r.returncode == 0, r.stdout + r.stderr
        outs[twins] = _png(o)
    p, u = outs["P"], outs["U"]
    amber = (p[..., 0] > 200) & (p[..., 1] > 110) & (p[..., 1] < 200) & (p[..., 2] < 90)
    red_u = (u[..., 0] > 170) & (u[..., 1] < 90) & (u[..., 2] < 90)
    assert amber.sum() > 300, amber.sum()
    assert red_u.sum() > 300, red_u.sum()
    side = json.loads((tmp_path / "P.json").read_text())
    assert side["state"] == "CBF_CLAMPED" and side["gpu_placement"]["indices"] == [1]


@pytest.mark.gpu
def test_live_snapshots_atomic(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    shutil.copy(FIXTURE / "manifest.json", run / "manifest.json")
    p = subprocess.Popen([PY, "-m", "render.native", "live", "--run-dir", str(run), "--cameras", "cam_hero,cam_side",
                          "--fps", "20", "--size", "640x360", "--duration", "12"],
                         cwd=HOST_SIM, env=dict(os.environ, PYTHONPATH=str(HOST_SIM)), stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, start_new_session=True)
    try:
        sock_path = run / "sub" / "render_native.sock"
        t_end = time.monotonic() + 30
        while not sock_path.exists():
            assert p.poll() is None, p.stdout.read()
            assert time.monotonic() < t_end
            time.sleep(0.05)
        tr = PL.load_run(FIXTURE)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        snap = run / "render" / "snapshot_cam_hero.jpg"
        from PIL import Image
        reads = 0
        mtimes = set()
        for k in range(0, 300, 3):       # real recorded q, sent as aegis.pose.v1 frames at ~100 Hz
            pose = {"schema": "aegis.pose.v1", "run_id": tr.run_id, "seq": k, "sim_t": float(tr.t[k]), "wall_ns": 0,
                    "twins": {tw: {"q": tr.twins[tw]["q"][k].tolist(), "bodies": {}, "probe_force_n": None,
                                   "contacts": []} for tw in ("P", "U")}, "humans": {}}
            telem = {"schema": "aegis.telem.v2", "seq": k, "sim_t": float(tr.t[k]), "wall_ns": 0,
                     "qnx": {"state": tr.state[k], "role": tr.role[k], "reasons": []}, "faults_active": []}
            s.sendto(json.dumps(telem).encode(), str(sock_path))
            s.sendto(json.dumps(pose).encode(), str(sock_path))
            if snap.exists():
                with Image.open(snap) as im:     # must always be a complete JPEG (atomic rename)
                    im.load()
                    assert im.size == (640, 360)
                reads += 1
                mtimes.add(snap.stat().st_mtime_ns)
            time.sleep(0.03)
        assert reads > 10 and len(mtimes) > 5
        st = json.loads((run / "render" / "live_status.json").read_text())
        assert st["snapshots_written"] > 10 and st["gpu_indices"] == [1]
        assert st["rx"]["pose"] > 50 and st["rx"]["bad"] == 0
        assert (run / "render" / "snapshot_cam_side.jpg").exists()
        assert not list((run / "render").glob(".*tmp"))
        # stop sending: the overlay must go STALE, not keep presenting the last frame as live
        time.sleep(1.2)
        st2 = json.loads((run / "render" / "live_status.json").read_text())
        assert st2["pose_age_s"] > 0.5
    finally:
        os.killpg(p.pid, 15)
        p.wait(timeout=20)
    side = json.loads((run / "render" / "live.json").read_text())
    assert side["gpu_placement"]["indices"] == [1]
    assert not (run / "sub" / "render_native.sock").exists()
