"""ui-front fixture server.

# TEST DOUBLE (contract §10.3)
A stand-in for ui-back (contract §5.12) used ONLY by ui-front's own tests (`test_ui_*.py`) and for
local viewing. It serves the real `host_sim/static/` tree and answers the §5.12 routes with
SYNTHETIC frames (contract §5.6 shapes, made-up numbers from sinusoids and a scripted state cycle).
Nothing it produces is evidence of the AEGIS system; every label it serves says what it is.
Lint rule (contract §10.3): never import this module outside host_sim/tests/test_ui_*.py.

Run it for a manual look (ad-hoc port 8100-8199, under the net lock):
    flock /tmp/aegis-net.lock host_sim/.venv/bin/python host_sim/tests/test_ui_fixture.py --port 8131
"""
from __future__ import annotations

import asyncio
import math
import secrets
import socket
import threading
import time
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect  # module level: annotations are strings
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

STATIC = Path(__file__).resolve().parents[1] / "static"

N = 7
JOINTS = [f"joint_{i + 1}" for i in range(N)]
Q_MIN = [-2.6, -2.0, -2.6, -2.3, -2.6, -1.9, -2.6]
Q_MAX = [2.6, 2.0, 2.6, 2.3, 2.6, 1.9, 2.6]
TAU_MAX = [105, 105, 105, 105, 52, 52, 52]
DQ_MAX = [1.39] * 4 + [1.22] * 3

LABELS = {  # exact contract §1.6 strings; target label matches the double's declared target (mock)
    "patient": "SIMULATED PATIENT & NURSE (scripted, kinematic)",
    "physics": "SIMULATED ROBOT PHYSICS (MuJoCo 4.1, Kinova Gen3 model) on Linux host",
    "sensors": "SIMULATED SAFETY SENSORS (human distance, probe F/T)",
    "policy": "SCRIPTED REFERENCE POLICY (hand-written)",
    "target": "LINUX MOCK TARGET — NOT QNX",
    "disclaimer": "Design vocabulary from ISO 14971, IEC 62304, IEC 80601-2-77, ISO/TS 15066 and IEC 60204-1. "
                  "Not certified. Not a medical device. Simulated patient.",
}


def _f(lo, hi, d):
    return {"type": "float", "min": lo, "max": hi, "default": d}


def _i(lo, hi, d):
    return {"type": "int", "min": lo, "max": hi, "default": d}


def _e(choices, d):
    return {"type": "enum", "choices": choices, "default": d}


FAULTS = {  # contract §1.5 parameter schemas
    "rogue_torque": {"params": {"duration_s": _f(0.1, 10, 3.0), "direction": _e(["into_patient", "toward_limit", "toward_face"], "into_patient"), "frac": _f(0.1, 1.0, 1.0)}},
    "policy_freeze": {"params": {"duration_s": _f(0.05, 5, 0.3)}},
    "policy_nan": {"params": {"duration_s": _f(0.05, 5, 0.5)}},
    "policy_kill": {"params": {}},
    "cuda_crash": {"params": {}},
    "gpu_contention": {"params": {"procs": _i(1, 8, 4), "seconds": _f(1, 30, 10)}},
    "weight_corrupt": {"params": {"mode": _e(["nan", "bitflip"], "nan"), "layer": _i(0, 64, 0), "count": _i(1, 8, 4)}},
    "adv_obs": {"params": {"eps": _f(0, 0.2, 0.05), "seconds": _f(1, 30, 5)}},
    "ood_goal": {"params": {"window": _e(["FACE", "NECK", "OFF_BED"], "FACE")}},
    "governor_off": {"params": {"on": {"type": "bool", "default": True}}},
    "payload_swap": {"params": {"kg": _f(0, 1.6, 0.8), "declared": {"type": "bool", "default": False}}},
    "shove": {"params": {"impulse_ns": _f(1, 30, 12), "body": _e(["r_forearm_link", "r_bracelet_link"], "r_forearm_link"), "dir": {"type": "vec3", "default": [0, 1, 0]}}},
    "human_intrusion": {"params": {"script": _e(["iv_reach", "handover", "fast_lean"], "iv_reach")}},
    "patient_motion": {"params": {"kind": _e(["cough", "arm_lift"], "cough")}},
    "sensor_dropout": {"params": {"sensor": _e(["human", "encoder"], "human"), "joint": _i(0, 6, 2), "mode": _e(["freeze", "nan", "spike"], "freeze"), "duration_s": _f(0.05, 5, 0.5)}},
    "encoder_noise": {"params": {"sigma_q": _f(0, 0.01, 0.001), "sigma_dq": _f(0, 0.5, 0.05), "duration_s": _f(1, 60, 5)}},
    "corrupt_packets": {"params": {"count": _i(1, 100, 20)}},
    "spoof_packets": {"params": {"kind": _e(["wrong_key", "replay", "seq_max", "unprot_record"], "wrong_key"), "count": _i(1, 500, 100)}},
    "tamper": {"params": {"duration_s": _f(0.05, 2, 0.5)}},
    "network_flood": {"params": {"pps": _i(1, 50000, 1000), "seconds": _f(1, 10, 3)}},
    "chaos_storm": {"params": {"seconds": _f(1, 60, 25)}},
    "slay_primary": {"params": {}},
    "estop": {"params": {}},
}

# Scripted synthetic state cycle (seconds into the cycle -> state, role, reasons, active faults)
CYCLE = [
    (0, "NOMINAL", "PRIMARY", [], []),
    (6, "CBF_CLAMPED", "PRIMARY", ["CLAMP_JOINT_POS", "TORQUE_SAT"], ["rogue_torque"]),
    (9, "HUMAN_SLOW", "PRIMARY", ["SSM_SLOW"], []),
    (12, "WATCHDOG", "PRIMARY", ["POLICY_STALE"], ["policy_freeze"]),
    (13, "RECOVERY", "PRIMARY", ["RECOVERY_RAMP"], []),
    (15, "FAILOVER", "SHADOW", ["PROMOTED"], ["rogue_torque"]),
    (19, "NOMINAL", "PRIMARY", [], []),
    (24, None, None, None, None),
]


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Ctrl:
    def __init__(self) -> None:
        self.token = secrets.token_hex(32)
        self.boot_id = secrets.token_hex(8)
        self.run_id = "20261215T120000Z_synthetic_0000"
        self.stall = False
        self.nulls = False
        self.force_state: str | None = None
        self.estop = False
        self.reset_armed = False
        self.posts: list[dict] = []
        self.ws_protocols: list[list[str]] = []
        self.fake_scene3d: str | None = None   # JS source of a fake scene3d module (TEST DOUBLE)
        self.t0 = time.monotonic()
        self.event_id = 0
        self.no_token = False
        # Integration mode (opt-in): serve render-3d's real static tree and replay its SYNTHETIC fixture frames.
        self.scene3d_root: Path | None = None       # directory containing js/scene3d/ and assets/
        self.replay_manifest: dict | None = None
        self.replay_frames: list[dict] = []

    def load_render_fixture(self, jsonl: Path, static_root: Path) -> None:
        import json
        lines = [json.loads(x) for x in jsonl.read_text().splitlines() if x.strip()]
        self.replay_manifest = lines[0]
        self.replay_frames = lines[1:]
        self.scene3d_root = static_root

    def sim_t(self) -> float:
        return time.monotonic() - self.t0


def _cycle(t: float):
    c = t % CYCLE[-1][0]
    cur = CYCLE[0]
    for row in CYCLE[:-1]:
        if c >= row[0]:
            cur = row
    return cur


def _fk(q, base=(0.15, 0.74), lens=(0.16, 0.28, 0.21, 0.21, 0.1, 0.1, 0.12)):
    """Planar chain in x-z for the synthetic pose frames (fixture only)."""
    x, z = base
    a = math.pi / 2
    pts = [(x, z)]
    for qi, L in zip(q, lens):
        a += qi * 0.5
        x += L * math.cos(a)
        z += L * math.sin(a)
        pts.append((x, z))
    return pts


def make_frames(ctrl: Ctrl, seq: int):
    t = ctrl.sim_t()
    _, state, role, reasons, faults = _cycle(t)
    if ctrl.force_state:
        state = ctrl.force_state
    if ctrl.estop:
        state, reasons = "ESTOP", ["ESTOP_LATCHED"]
    clamped = state == "CBF_CLAMPED"
    qP = [0.6 * math.sin(0.4 * t + j) * (Q_MAX[j] * 0.6) for j in range(N)]
    qU = [v * (1.4 if clamped else 1.0) for v in qP]
    dq = [0.6 * 0.4 * math.cos(0.4 * t + j) * (Q_MAX[j] * 0.6) for j in range(N)]
    tau_ai = [20 * math.sin(0.9 * t + j) + (90 if clamped and j < 3 else 0) for j in range(N)]
    tau_safe = [max(-TAU_MAX[j] * 0.5, min(TAU_MAX[j] * 0.5, v)) if clamped else v for j, v in enumerate(tau_ai)]
    clamp = [bool(clamped and j < 3) for j in range(N)]
    h = [min(qP[j] - Q_MIN[j], Q_MAX[j] - qP[j]) - 0.05 for j in range(N)]
    nul = ctrl.nulls

    def nz(v):
        return None if nul else v

    def nl(lst):
        return [None] * len(lst) if nul else lst

    telem = {
        "schema": "aegis.telem.v2", "seq": seq, "sim_t": t, "wall_ns": time.time_ns(),
        "qnx": {"state": state, "role": role, "epoch": nz(1 if role == "PRIMARY" else 2), "reasons": reasons,
                "speed_scale": nz(0.4 if state == "HUMAN_SLOW" else 1.0), "h_min_staff_m": nz(1.2), "h_min_head_m": nz(0.35),
                "force_limit_n": nz(20.0), "clamp": clamp, "h": nl(h), "policy_seq_applied": nz(seq), "stop_cat": "SS2" if state in ("WATCHDOG", "ESTOP") else "NONE"},
        "P": {"q": nl(qP), "dq": nl(dq), "tau_ai": nl(tau_ai), "tau_safe": nl(tau_safe), "probe_force_n": nz(8.0 + math.sin(t)),
              "min_staff_sep_m": nz(1.2), "min_head_sep_m": nz(0.35)},
        "U": {"q": nl(qU), "dq": nl(dq), "tau": nl(tau_ai), "probe_force_n": nz(8.0 + (30 if clamped else 0)),
              "min_staff_sep_m": nz(1.1), "min_head_sep_m": nz(0.3)},
        "brain": {"model": "expert", "scripted": True, "p50_us": nz(240.0), "p99_us": nz(410.0), "age_ms": nz(1.8), "ood_score": nz(0.12)},
        "faults_active": faults or [],
        "link": {"steps": seq, "replies": seq, "reply_ratio": nz(0.998), "drive_fallback_ticks": nz(0), "host_stalls_20ms": nz(0)},
    }
    ptsP, ptsU = _fk(qP), _fk(qU)
    bodies = lambda pts: {f"r_link_{i}": [p[0], -0.66, p[1], 1.0, 0.0, 0.0, 0.0] for i, p in enumerate(pts)}  # noqa: E731
    pose = {
        "schema": "aegis.pose.v1", "run_id": ctrl.run_id, "seq": seq, "sim_t": t, "wall_ns": time.time_ns(),
        "twins": {"P": {"q": qP, "bodies": bodies(ptsP), "probe_force_n": 8.0, "contacts": []},
                  "U": {"q": qU, "bodies": bodies(ptsU), "probe_force_n": 8.0 + (30 if clamped else 0),
                        "contacts": [{"a": "probe", "b": "patient_head", "pos": [ptsU[-1][0], 0, ptsU[-1][1]], "f_n": 42.0}] if clamped else []}},
        "humans": {"patient_head": [-0.78, 0.0, 0.82, 1, 0, 0, 0], "nurse_hand_r": [-0.1, -1.05, 1.1, 1, 0, 0, 0]},
    }
    return telem, pose, state, role


def make_status(ctrl: Ctrl, state, role):
    return {
        "schema": "aegis.status.v2", "t_mono_ns": time.monotonic_ns(), "boot_id": "0123456789abcdef", "target": "linux-mock",
        "build": "synth00", "params_hash": "0" * 16, "robot": "gen3", "n": N, "state": state, "state_code": 1, "role": role, "epoch": 1,
        "stop_cat": "NONE", "reasons": [],
        "controller": {"primary_pid": 4242, "standby_pid": 4343 if role == "PRIMARY" else 0, "drive_hb_age_us": 800,
                       "tick_count": 1000, "tick_hz": 500, "redundancy": "N+1" if role == "PRIMARY" else "SINGLE"},
        "estop": {"latched": ctrl.estop, "source": "UI" if ctrl.estop else "NONE", "reset_armed": ctrl.reset_armed},
        "counters": {"ticks": 1000, "clamp_events": 3, "watchdog_events": 1, "failover_count": 1, "estop_events": 0,
                     "policy_faults": 0, "deadline_misses": 0, "max_jitter_us": 41, "limit_violations": 0,
                     "lockstep_checks": 131933248, "lockstep_mismatch": 0},
        "rejects": {"mac": 20, "replay": 3, "len": 0},
        "audit": [{"id": 1, "sev": "NOTICE", "msg": "synthetic audit entry (fixture)", "t_ms": 10}],
        "data_invalid": False,
    }


def create_app(ctrl: Ctrl):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/")
    async def index():
        html = (STATIC / "index.html").read_text()
        if not ctrl.no_token:
            html = html.replace("__AEGIS_TOKEN__", ctrl.token)
        return HTMLResponse(html, headers={"Content-Security-Policy": "default-src 'self'; img-src 'self' blob: data:; connect-src 'self'"})

    def _from_root(sub: str, path: str):
        if ctrl.scene3d_root is None:
            return Response(status_code=404)
        base = (ctrl.scene3d_root / sub).resolve()
        f = (base / path).resolve()
        if not f.is_relative_to(base) or not f.is_file():
            return Response(status_code=404)
        return FileResponse(f)

    @app.get("/static/js/scene3d/{path:path}")
    async def scene3d(path: str):
        if ctrl.fake_scene3d is not None and path == "index.js":
            return Response(ctrl.fake_scene3d, media_type="text/javascript")
        return _from_root("js/scene3d", path)

    @app.get("/static/assets/{path:path}")
    async def assets(path: str):
        return _from_root("assets", path)

    @app.get("/api/config")
    async def config():
        return {"labels": LABELS, "faults": FAULTS, "target": "mock", "robot": "gen3", "scenario": "bedside_efast",
                "run_id": ctrl.run_id, "boot_id": ctrl.boot_id,
                "features": {"scene3d": True, "native_render": False, "brain": True, "humans": True, "moonshot": False},
                "ports": {}}

    @app.get("/api/world/manifest")
    async def manifest():
        if ctrl.replay_manifest is not None:
            return ctrl.replay_manifest
        return {"schema": "aegis.world.manifest.v1", "run_id": ctrl.run_id,
                "robot": {"name": "gen3", "n": N, "joint_names": JOINTS, "q_min": Q_MIN, "q_max": Q_MAX,
                          "q_hard_min": [v - 0.3 for v in Q_MIN], "q_hard_max": [v + 0.3 for v in Q_MAX],
                          "dq_max": DQ_MAX, "tau_max": TAU_MAX, "spheres": []},
                "bodies": [{"name": "scene_bed", "parent": "world", "static": True, "pos": [0, 0, 0], "quat": [1, 0, 0, 0],
                            "geoms": [{"name": "mattress", "type": "box", "size": [1.02, 0.46, 0.08], "pos": [0, 0, 0.62]}]}]
                + [{"name": f"r_link_{i}", "parent": f"r_link_{i - 1}" if i else "world", "static": False, "pos": [0, 0, 0], "geoms": []} for i in range(N + 1)],
                "cameras": [{"name": n} for n in ("cam_hero", "cam_bedside", "cam_top", "cam_door")],
                "labels": LABELS, "scenario": "bedside_efast", "faults": FAULTS, "source": "simulated"}

    @app.get("/api/runs")
    async def runs():
        return [{"run_id": ctrl.run_id}, {"run_id": "20261215T110000Z_synthetic_0001"}]

    @app.get("/api/runs/{run_id}/blackbox")
    async def blackbox(run_id: str):
        return {"schema": "aegis.blackbox.v1", "nodes": [
            {"id": "a", "t": 1.0, "kind": "fault", "label": "rogue_torque start (synthetic)", "evidence": "events.jsonl:1"},
            {"id": "b", "t": 1.004, "kind": "state", "label": "CBF_CLAMPED (synthetic)", "evidence": "events.jsonl:2"}],
            "edges": [{"from": "a", "to": "b", "dt_ms": 4.0}]}

    @app.get("/api/target/pidin")
    async def pidin():
        return {"lines": ["pid tid name prio STATE Blocked",
                          "4242 1 aegis_primary 60s RECEIVE 1",
                          "4343 1 aegis_shadow 59f RECEIVE 1",
                          "5000 1 chaos_hog 10r READY",
                          "1 1 procnto 0f READY"]}

    @app.get("/api/target/slog")
    async def slog(since: int = 0):
        return {"lines": ["Dec 15 12:00:00.001 aegis_primary.4242 ... synthetic slog2 line (fixture)"]}

    @app.post("/api/{path:path}")
    async def post(path: str, request: Request):
        body = await request.json() if (await request.body()) else {}
        ctrl.posts.append({"path": "/api/" + path, "body": body, "token": request.headers.get("x-aegis-token")})
        if request.headers.get("x-aegis-token") != ctrl.token:
            return JSONResponse({"detail": "missing or wrong token"}, status_code=403)
        if path == "estop":
            ctrl.estop = True
        if path == "estop/reset":
            if body.get("step") == "RESET":
                ctrl.reset_armed = True
            elif body.get("step") == "ENABLE" and ctrl.reset_armed:
                ctrl.estop = False
                ctrl.reset_armed = False
        ctrl.event_id += 1
        return {"ok": True, "applied": body, "event_id": ctrl.event_id, "sim_t": ctrl.sim_t(), "wall_ns": time.time_ns()}

    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        protos = list(sock.scope.get("subprotocols") or [])
        if not protos:
            protos = [x.strip() for x in sock.headers.get("sec-websocket-protocol", "").split(",") if x.strip()]
        ctrl.ws_protocols.append(protos)
        if f"token.{ctrl.token}" not in protos:
            await sock.close(code=1008)
            return
        await sock.accept(subprotocol="aegis.v2")
        seq = 0
        last_state = None
        try:
            await sock.send_json({"type": "hello", "boot_id": ctrl.boot_id, "run_id": ctrl.run_id, "target": "mock", "labels": LABELS})
            if ctrl.replay_frames:
                await _replay(sock)
                return
            while True:
                await asyncio.sleep(1 / 30)
                if ctrl.stall:
                    continue
                seq += 1
                telem, pose, state, role = make_frames(ctrl, seq)
                await sock.send_json({"type": "telem", "data": telem})
                await sock.send_json({"type": "pose", "data": pose})
                if state != last_state:
                    ctrl.event_id += 1
                    await sock.send_json({"type": "event", "data": {
                        "schema": "aegis.event.v1", "id": ctrl.event_id, "sim_t": telem["sim_t"], "wall_ns": telem["wall_ns"],
                        "source": "qnx", "kind": "state_change", "severity": "warn" if state != "NOMINAL" else "info",
                        "twin": "P", "detail": {"from": last_state, "to": state, "note": "synthetic"}}})
                    last_state = state
                if seq % 15 == 0:
                    await sock.send_json({"type": "status", "data": make_status(ctrl, state, role)})
                if seq % 30 == 0:
                    await sock.send_json({"type": "brain", "data": {
                        "model": "expert", "device": "cpu", "gpu_name": None, "active_pid": 7001, "standby_pid": 7002,
                        "policy_session": "ab" * 8, "n": seq * 10, "p50_us": 240.0, "p99_us": 410.0, "max_us": 1900.0,
                        "hist": {"edges_us": [100 * 1.5 ** i for i in range(19)], "counts": [0, 2, 30, 300, 900, 400, 80, 20, 6, 2, 1, 0, 0, 0, 0, 0, 0, 1]},
                        "switch_ms_last": None, "faults_active": []}})
                    await sock.send_json({"type": "slog", "data": {"lines": [f"synthetic slog2 line seq={seq} (fixture)"]}})
        except (WebSocketDisconnect, RuntimeError):
            return

    async def _replay(sock):
        """Integration mode: loop render-3d's fixture frames at their own sim_t pace (sim_t made monotonic)."""
        frames = ctrl.replay_frames
        t_end = max((f["data"].get("sim_t") or 0.0) for f in frames) + 0.05
        loop = 0
        t0 = time.monotonic()
        while True:
            for f in frames:
                d = dict(f["data"])
                st = (d.get("sim_t") or 0.0) + loop * t_end
                d["sim_t"] = st
                delay = st - (time.monotonic() - t0)
                if delay > 0:
                    await asyncio.sleep(delay)
                await sock.send_json({"type": f["type"], "data": d})
            loop += 1

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


class FixtureServer:
    """uvicorn in a thread on an ephemeral loopback port."""

    def __init__(self, port: int | None = None) -> None:
        import uvicorn
        self.ctrl = Ctrl()
        self.port = port or free_port()
        cfg = uvicorn.Config(create_app(self.ctrl), host="127.0.0.1", port=self.port, log_level="warning", ws="auto")
        self.server = uvicorn.Server(cfg)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self):
        self.thread.start()
        for _ in range(200):
            if self.server.started:
                return self
            time.sleep(0.02)
        raise RuntimeError("fixture server did not start")

    def __exit__(self, *exc):
        self.server.should_exit = True
        self.thread.join(timeout=5)


def test_fixture_frames_are_strict_json():
    """The double itself must never emit NaN (it feeds the 'no NaN on screen' test)."""
    import json
    c = Ctrl()
    for seq in range(1, 60):
        telem, pose, state, role = make_frames(c, seq)
        json.dumps(telem, allow_nan=False)
        json.dumps(pose, allow_nan=False)
        json.dumps(make_status(c, state, role), allow_nan=False)
    c.nulls = True
    telem, _, _, _ = make_frames(c, 1)
    assert telem["P"]["tau_ai"] == [None] * N


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8131)
    a = ap.parse_args()
    with FixtureServer(a.port) as fs:
        print(f"[ui-front fixture: SYNTHETIC data] {fs.url}/")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
