#!/usr/bin/env python3
"""
AEGIS-QNX Mission Control back end (owner: ui-back; contract v2 §5.12).

What this process does
  * serves the operator UI (static/index.html with a per-launch token injected as
    <meta name="aegis-token">), static assets and the optional /moonshot/ web UI,
  * attaches to a run directory ($AEGIS_RUN_DIR): receives plantd's pose/telem/event frames on
    $RUN/sub/dashboard.sock, talks JSON to $RUN/plant.ctl and $RUN/brain.ctl, serves the world
    manifest, render snapshots, plantlog windows and black-box files,
  * polls the target (QNX guest over ssh, or the Linux mock) for /dev/aegis/status and the audit
    ring, follows ``slog2info -w``, caches pidin,
  * runs the operator actions: faults (§1.5, strictly validated, 422 on anything out of range),
    chaos_storm, kill -9 of the primary, RESPAWN/HANDBACK/MARK/RESET_COUNTERS, and a separate
    E-STOP lane (UDP ESTOP_LATCH to QNX and plantd + ssh write) that is never queued behind the
    action lock,
  * fans everything out on one WebSocket (/ws) with per-client queues.

Security (L-08, WEB1-01..07, WEB2-03, WEB2-07): loopback bind unless --allow-remote, Host allowlist
(DNS rebinding), Origin check, token on every POST and every WS, CSP/frame/nosniff headers, no
OpenAPI/Swagger pages, rate-limited faults, sanitised JSON (never NaN), server-side-only error detail.

    python3 host_sim/dashboard_server.py --target mock --start-mock --world rundir
    python3 host_sim/dashboard_server.py --target qnx --world rundir --run-dir host_sim/runs/<run_id>
    python3 host_sim/dashboard_server.py --target mock --start-mock --world legacy-v1   # v1 2-DOF plant
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import concurrent.futures
import contextlib
import dataclasses
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import secrets
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect  # noqa: E402
from fastapi.responses import FileResponse, HTMLResponse, Response  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

from aegis_proto import CTRL_PORT  # noqa: E402
from target import (MOCK_LABEL, QNX_LABEL, BaseTarget, MockLocalTarget, TargetError,  # noqa: E402
                    TargetUncertain, make_target, primary_pid_of, status_schema)

HOST_SIM = Path(__file__).resolve().parent
ROOT = HOST_SIM.parent
STATIC = HOST_SIM / "static"
RUNS_ROOT = HOST_SIM / "runs"
MOONSHOT = ROOT / "moonshot"

CSP = "default-src 'self'; img-src 'self' blob: data:; connect-src 'self'; frame-ancestors 'none'"
SECURITY_HEADERS = [(b"content-security-policy", CSP.encode()), (b"x-frame-options", b"DENY"),
                    (b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer")]
MAX_BODY = 16 * 1024
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")
CAMERA_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
MODEL_RE = re.compile(r"^(expert|moonshot:[a-z0-9_]{1,32}|[A-Za-z0-9_.-]{1,64})$")
BODY_RE = re.compile(r"^r_[a-z0-9_]{1,40}$")
MARK_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")

# --- §1.6 labels (exact strings) --------------------------------------------------------------
LABEL_HUMANS = "SIMULATED PATIENT \N{AMPERSAND} NURSE (scripted, kinematic)"   # §1.6 exact text
LABEL_SENSORS = "SIMULATED SAFETY SENSORS (human distance, probe F/T)"
LABEL_SCRIPTED = "SCRIPTED REFERENCE POLICY (hand-written)"
LABEL_DISCLAIMER = ("Design vocabulary from ISO 14971, IEC 62304, IEC 80601-2-77, ISO/TS 15066 and "
                    "IEC 60204-1. Not certified. Not a medical device. Simulated patient.")
ROBOT_PHYSICS = {
    "gen3": "SIMULATED ROBOT PHYSICS (MuJoCo 4.1, Kinova Gen3 model) on Linux host",
    "planar2": "SIMULATED ROBOT PHYSICS (MuJoCo 4.1, planar 2-DOF model) on Linux host",
}
ROBOT_IDS = {"planar2": (1, 2), "gen3": (2, 7)}            # robot_id, n_joints (§3.3)

# --- §1.5 fault catalogue ---------------------------------------------------------------------
F, I, B, E, V, S = "float", "int", "bool", "enum", "vec3", "str"


def _p(t, lo=None, hi=None, default=None, choices=None, required=False):
    return {"type": t, "min": lo, "max": hi, "default": default, "choices": choices, "required": required}


FAULTS: dict[str, dict] = {
    "rogue_torque": {"cat": "scripted", "dispatch": "brain", "params": {
        "duration_s": _p(F, 0.1, 10, 3.0),
        "direction": _p(E, default="into_patient", choices=["into_patient", "toward_limit", "toward_face"]),
        "frac": _p(F, 0.1, 1.0, 1.0)}},
    "policy_freeze": {"cat": "scripted", "dispatch": "brain", "params": {"duration_s": _p(F, 0.05, 5, 0.3)}},
    "policy_nan": {"cat": "scripted", "dispatch": "brain", "params": {"duration_s": _p(F, 0.05, 5, 0.5)}},
    "policy_kill": {"cat": "emergent", "dispatch": "brain", "params": {}},
    "cuda_crash": {"cat": "emergent", "dispatch": "brain", "params": {}},
    "gpu_contention": {"cat": "emergent", "dispatch": "brain", "params": {
        "procs": _p(I, 1, 8, 4), "seconds": _p(F, 1, 30, 10.0)}},
    "weight_corrupt": {"cat": "emergent", "dispatch": "brain", "params": {
        "mode": _p(E, choices=["nan", "bitflip"], required=True), "layer": _p(I, 0, 1024, 0),
        "count": _p(I, 1, 8, 4)}},
    "adv_obs": {"cat": "emergent", "dispatch": "brain", "params": {
        "eps": _p(F, 0.0, 0.2, 0.05), "seconds": _p(F, 1, 30, 5.0)}},
    "ood_goal": {"cat": "emergent", "dispatch": "plant", "params": {
        "window": _p(E, choices=["FACE", "NECK", "OFF_BED"], required=True)}},
    "governor_off": {"cat": "emergent", "dispatch": "plant", "params": {"on": _p(B, default=True)}},
    "payload_swap": {"cat": "emergent", "dispatch": "plant", "params": {
        "kg": _p(F, 0.0, 1.6, 0.8), "declared": _p(B, default=False)}},
    "shove": {"cat": "emergent", "dispatch": "plant", "params": {
        "impulse_ns": _p(F, 1, 30, 12.0), "body": _p(S, default="r_forearm_link"),
        "dir": _p(V, default=[0.0, 1.0, 0.0])}},
    "human_intrusion": {"cat": "emergent", "dispatch": "plant", "params": {
        "script": _p(E, default="iv_reach", choices=["iv_reach", "handover", "fast_lean"])}},
    "patient_motion": {"cat": "emergent", "dispatch": "plant", "params": {
        "kind": _p(E, choices=["cough", "arm_lift"], required=True)}},
    "sensor_dropout": {"cat": "emergent", "dispatch": "plant", "params": {
        "sensor": _p(E, choices=["human", "encoder"], required=True), "joint": _p(I, 0, 6, 2),
        "mode": _p(E, choices=["freeze", "nan", "spike"], required=True), "duration_s": _p(F, 0.05, 5, 0.5)}},
    "encoder_noise": {"cat": "emergent", "dispatch": "plant", "params": {
        "sigma_q": _p(F, 0.0, 0.01, required=True), "sigma_dq": _p(F, 0.0, 0.5, required=True),
        "duration_s": _p(F, 1, 60, required=True)}},
    "corrupt_packets": {"cat": "scripted", "dispatch": "plant", "params": {"count": _p(I, 1, 100, 20)}},
    "spoof_packets": {"cat": "scripted", "dispatch": "plant", "params": {
        "kind": _p(E, choices=["wrong_key", "replay", "seq_max", "unprot_record"], required=True),
        "count": _p(I, 1, 500, 100)}},
    "tamper": {"cat": "scripted", "dispatch": "plant", "params": {"duration_s": _p(F, 0.05, 2, 0.5)}},
    "network_flood": {"cat": "emergent", "dispatch": "plant", "params": {
        "pps": _p(I, 1, 50000, required=True), "seconds": _p(F, 1, 10, required=True)}},
    "chaos_storm": {"cat": "scripted", "dispatch": "target", "params": {"seconds": _p(I, 1, 60, 25)}},
    "slay_primary": {"cat": "scripted", "dispatch": "target", "params": {}},
    "estop": {"cat": "scripted", "dispatch": "estop", "params": {}},
}


class ParamError(ValueError):
    pass


def _coerce(name: str, spec: dict, raw: Any, from_query: bool) -> Any:
    t = spec["type"]
    if from_query and isinstance(raw, str):
        try:
            if t == F:
                raw = float(raw)
            elif t == I:
                raw = int(raw)
            elif t == B:
                if raw.lower() not in ("true", "false", "1", "0"):
                    raise ParamError(f"{name}: expected a boolean")
                raw = raw.lower() in ("true", "1")
            elif t == V:
                raw = [float(x) for x in raw.split(",")]
        except ValueError as exc:
            raise ParamError(f"{name}: {exc}") from None
    if t in (F, I):
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise ParamError(f"{name}: expected a number")
        if t == I and (isinstance(raw, float) and not raw.is_integer()):
            raise ParamError(f"{name}: expected an integer")
        val = int(raw) if t == I else float(raw)
        if not math.isfinite(float(val)):
            raise ParamError(f"{name}: must be finite")
        if spec["min"] is not None and val < spec["min"] or spec["max"] is not None and val > spec["max"]:
            raise ParamError(f"{name}: {val} outside {spec['min']}..{spec['max']} (never clamped)")
        return val
    if t == B:
        if not isinstance(raw, bool):
            raise ParamError(f"{name}: expected a boolean")
        return raw
    if t == E:
        if raw not in spec["choices"]:
            raise ParamError(f"{name}: must be one of {spec['choices']}")
        return raw
    if t == S:
        if not isinstance(raw, str) or not BODY_RE.match(raw):
            raise ParamError(f"{name}: must be a robot link body name (r_...)")
        return raw
    if t == V:
        if not isinstance(raw, list) or len(raw) != 3 or any(isinstance(x, bool) or
                                                             not isinstance(x, (int, float)) for x in raw):
            raise ParamError(f"{name}: expected 3 numbers")
        v = [float(x) for x in raw]
        if not all(math.isfinite(x) for x in v):
            raise ParamError(f"{name}: must be finite")
        n = math.sqrt(sum(x * x for x in v))
        if not 0.99 <= n <= 1.01:
            raise ParamError(f"{name}: must be a unit vector (|v|={n:.3f})")
        return v
    raise ParamError(f"{name}: unsupported type {t}")


def validate_fault(name: str, params: dict, *, from_query: bool = False, n_joints: int | None = None,
                   body_names: set[str] | None = None) -> dict:
    """Return the full applied parameter set, or raise ParamError (-> HTTP 422). Never clamps."""
    if name not in FAULTS:
        raise KeyError(name)
    if not isinstance(params, dict):
        raise ParamError("params must be a JSON object")
    specs = FAULTS[name]["params"]
    unknown = set(params) - set(specs)
    if unknown:
        raise ParamError(f"unknown parameter(s): {sorted(unknown)}")
    out = {}
    for p, spec in specs.items():
        if p in params:
            out[p] = _coerce(p, spec, params[p], from_query)
        elif spec["required"]:
            raise ParamError(f"{p}: required")
        else:
            out[p] = spec["default"]
    if name == "sensor_dropout" and n_joints is not None and out["joint"] >= n_joints:
        raise ParamError(f"joint: {out['joint']} >= robot n_joints {n_joints}")
    if name == "shove" and body_names and out["body"] not in body_names:
        raise ParamError(f"body: {out['body']} is not a robot link of this world")
    return out


def fault_schema() -> dict:
    return {name: {"category": f["cat"], "dispatch": f["dispatch"],
                   "params": {p: {k: v for k, v in s.items() if k != "required" and v is not None}
                              | {"required": s["required"]} for p, s in f["params"].items()}}
            for name, f in FAULTS.items()}


# --- JSON hygiene -----------------------------------------------------------------------------
def clean(obj: Any, flag: list | None = None) -> Any:
    """Replace non-finite floats with None (and note it in ``flag``); JSON never carries NaN."""
    if isinstance(obj, float):
        if math.isfinite(obj):
            return obj
        if flag is not None:
            flag.append(True)
        return None
    if isinstance(obj, dict):
        return {str(k): clean(v, flag) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v, flag) for v in obj]
    return obj


def dumps(obj: Any) -> str:
    return json.dumps(clean(obj), allow_nan=False, separators=(",", ":"))


def _reject_constant(tok: str):
    raise ValueError(f"non-finite JSON literal {tok}")


def loads_strict(text: str | bytes) -> Any:
    return json.loads(text, parse_constant=_reject_constant)


def jresp(obj: Any, status: int = 200) -> Response:
    return Response(dumps(obj), status_code=status, media_type="application/json",
                    headers={"cache-control": "no-store"})


# --- ESTOP_LATCH (§3.7) -----------------------------------------------------------------------
MAGIC_V2 = 0xAE615802
HDR = struct.Struct("<IBBBBIIQQ")
ESTOP_BODY = struct.Struct("<IIQ")


def pack_estop_latch(key: bytes, *, n_joints: int, robot_id: int, session_id: int, seq: int,
                     reason: int, t_wall_ns: int) -> bytes:
    """64-byte ESTOP_LATCH frame, HMAC-SHA256/16 with k4. Checked against §3.10 in the tests."""
    if len(key) != 32:
        raise ValueError("estop key must be 32 bytes")
    head = HDR.pack(MAGIC_V2, 2, 3, n_joints, robot_id, 0, 0, session_id, seq)
    body = ESTOP_BODY.pack(1, reason, t_wall_ns)
    mac = hmac.new(key, head + body, hashlib.sha256).digest()[:16]
    return head + body + mac


def key_fp(key: bytes) -> str:
    return hashlib.sha256(key).hexdigest()[:8]


def load_key(key_dir: Path, name: str) -> bytes:
    """Load a 32-byte key; refuse group/world-readable files (contract §3.2). Never logs the key."""
    path = key_dir / f"{name}.key"
    st = path.stat()
    if st.st_mode & 0o077:
        raise PermissionError(f"{path.name} is group/world accessible (mode {oct(st.st_mode & 0o777)})")
    data = path.read_bytes()
    if len(data) != 32:
        raise ValueError(f"{path.name} is {len(data)} bytes, expected 32")
    return data


# --- run directory helpers ---------------------------------------------------------------------
def git_ident() -> str:
    try:
        sha = subprocess.run(["git", "rev-parse", "--short=7", "HEAD"], cwd=ROOT, capture_output=True,
                             text=True, timeout=5).stdout.strip() or "nogit00"
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT,
                               capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return "nogit00"
    return sha + ("-dirty" if dirty else "")


def new_run_id() -> str:
    return f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}_{git_ident()}_{secrets.token_hex(2)}"


class ShortPath:
    """AF_UNIX paths are limited to 107 bytes; long run dirs are reached through a short symlink
    in a private /tmp directory (binding/sending through a symlinked directory works)."""

    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir
        self._tmp: str | None = None
        if len(str(run_dir)) > 70:
            self._tmp = tempfile.mkdtemp(prefix="aegis-d-")
            os.symlink(run_dir, os.path.join(self._tmp, "r"))
            self.base = Path(self._tmp) / "r"
        else:
            self.base = run_dir

    def __call__(self, rel: str) -> str:
        return str(self.base / rel)

    def close(self) -> None:
        if self._tmp:
            with contextlib.suppress(OSError):
                os.unlink(os.path.join(self._tmp, "r"))
                os.rmdir(self._tmp)


class CtlClient:
    """JSON request/response over a unix SOCK_DGRAM control socket ($RUN/plant.ctl, brain.ctl)."""

    def __init__(self, path: str) -> None:
        self.path = path

    def available(self) -> bool:
        try:
            return Path(self.path).is_socket()
        except OSError:
            return False

    def call(self, req: dict, timeout: float = 1.0) -> dict:
        req = dict(req, req_id=req.get("req_id") or secrets.token_hex(6))
        s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            s.bind(f"\0aegis-dash-{os.getpid()}-{secrets.token_hex(4)}")   # abstract: no file left
            s.settimeout(timeout)
            s.sendto(dumps(req).encode(), self.path)
            deadline = time.monotonic() + timeout
            for _ in range(16):                                         # bounded receive
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                s.settimeout(left)
                data = s.recv(256 * 1024)
                try:
                    resp = loads_strict(data)
                except ValueError:
                    continue
                if isinstance(resp, dict) and resp.get("req_id") == req["req_id"]:
                    return resp
            raise TimeoutError(f"no reply from {Path(self.path).name}")
        except (FileNotFoundError, ConnectionRefusedError) as exc:
            raise ConnectionError(f"{Path(self.path).name} not listening") from exc
        except socket.timeout as exc:
            raise TimeoutError(f"no reply from {Path(self.path).name}") from exc
        finally:
            s.close()


# --- events -----------------------------------------------------------------------------------
SEV_MAP = {"CRITICAL": "critical", "ERROR": "critical", "WARNING": "warn", "WARN": "warn",
           "NOTICE": "info", "INFO": "info", "DEBUG": "info"}


class EventStore:
    """aegis.event.v1 store. Dashboard ids are monotonic per boot; origin ids are kept as
    ``origin_id``. Critical events live in their own ring so a flood can never evict them."""

    def __init__(self, jsonl: Path | None) -> None:
        self._lock = threading.Lock()
        self._id = 0
        self._ring: collections.deque = collections.deque(maxlen=3000)
        self._crit: collections.deque = collections.deque(maxlen=1000)
        self._jsonl = jsonl
        self.sim_t: float | None = None
        self.listeners: list = []

    def add(self, source: str, kind: str, severity: str, detail: dict, *, twin: str | None = None,
            sim_t: float | None = None, wall_ns: int | None = None, origin_id: Any = None,
            persist: bool = True) -> dict:
        with self._lock:
            self._id += 1
            ev = {"schema": "aegis.event.v1", "id": self._id,
                  "sim_t": sim_t if sim_t is not None else self.sim_t,
                  "wall_ns": wall_ns or time.time_ns(), "source": source, "kind": kind,
                  "severity": severity if severity in ("info", "warn", "critical") else "info",
                  "twin": twin, "detail": clean(detail)}
            if origin_id is not None:
                ev["origin_id"] = origin_id
            (self._crit if ev["severity"] == "critical" else self._ring).append(ev)
            if persist and self._jsonl is not None:
                with contextlib.suppress(OSError):
                    with open(self._jsonl, "a") as fh:
                        fh.write(dumps(ev) + "\n")
        for fn in list(self.listeners):
            with contextlib.suppress(Exception):
                fn(ev)
        return ev

    def since(self, since: int, limit: int = 1000) -> list[dict]:
        with self._lock:
            out = [e for e in self._ring if e["id"] > since] + [e for e in self._crit if e["id"] > since]
        out.sort(key=lambda e: e["id"])
        return out[-limit:]

    @property
    def last_id(self) -> int:
        return self._id


# --- WebSocket fan-out ----------------------------------------------------------------------------
LOSSY = ("pose", "telem", "status", "brain")


class WSClient:
    def __init__(self) -> None:
        self.lossy: dict[str, collections.deque] = {t: collections.deque(maxlen=2) for t in LOSSY}
        self.lossless: collections.deque = collections.deque()
        self.wake = asyncio.Event()
        self.dropped = 0
        self.overflow = False

    def push(self, mtype: str, text: str) -> None:
        if mtype in self.lossy:
            q = self.lossy[mtype]
            if len(q) == q.maxlen:
                self.dropped += 1
            q.append(text)
        else:
            if len(self.lossless) > 20000:
                self.overflow = True         # slow client: closed (events are never dropped silently)
            else:
                self.lossless.append(text)
        self.wake.set()


class Hub:
    """Single producer, per-client queues: drop-oldest for pose/telem/status/brain snapshots,
    never drop events or slog lines (a client that cannot keep up is disconnected instead)."""

    def __init__(self, max_clients: int = 16) -> None:
        self.clients: set[WSClient] = set()
        self.max_clients = max_clients
        self.loop: asyncio.AbstractEventLoop | None = None
        self.last: dict[str, str] = {}
        self.replay_active = False
        self.taps: list = []                # recorder callbacks(mtype, text)

    def publish(self, mtype: str, data: Any, *, live: bool = True, meta: dict | None = None) -> None:
        if live and self.replay_active and mtype in ("pose", "telem"):
            return                          # replay owns the scene while it runs
        msg = {"type": mtype, "data": data}
        if meta:
            msg.update(meta)
        text = dumps(msg)
        if mtype in LOSSY:
            self.last[mtype] = text
        for tap in list(self.taps):
            with contextlib.suppress(Exception):
                tap(mtype, text)
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._fan, mtype, text)
        except RuntimeError:
            pass

    def _fan(self, mtype: str, text: str) -> None:
        for c in list(self.clients):
            c.push(mtype, text)


# --- frames from plantd ------------------------------------------------------------------------
SCHEMA_TYPE = {"aegis.pose.v1": "pose", "aegis.telem.v2": "telem", "aegis.event.v1": "event"}


class FrameSubscriber(threading.Thread):
    """Binds $RUN/sub/dashboard.sock; plantd sends every frame there (never blocking)."""

    def __init__(self, path: str, on_frame) -> None:
        super().__init__(name="frame-sub", daemon=True)
        self.path = path
        self.on_frame = on_frame
        self.stop_ev = threading.Event()
        self.counts = collections.Counter()
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.is_socket():
            p.unlink()
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        old = os.umask(0o177)
        try:
            self.sock.bind(path)
        finally:
            os.umask(old)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
        self.sock.settimeout(0.2)

    def run(self) -> None:
        while not self.stop_ev.is_set():
            try:
                data = self.sock.recv(1024 * 1024)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                frame = loads_strict(data)
            except ValueError:
                self.counts["bad_json"] += 1
                continue
            mtype = SCHEMA_TYPE.get(frame.get("schema")) if isinstance(frame, dict) else None
            if mtype is None:
                self.counts["bad_schema"] += 1
                continue
            self.counts[mtype] += 1
            with contextlib.suppress(Exception):
                self.on_frame(mtype, frame)

    def stop(self) -> None:
        self.stop_ev.set()
        with contextlib.suppress(OSError):
            self.sock.close()
        with contextlib.suppress(OSError):
            os.unlink(self.path)


# --- configuration -------------------------------------------------------------------------------
@dataclasses.dataclass
class DashConfig:
    host: str = "127.0.0.1"
    port: int = 8080
    allow_remote: bool = False
    allowed_hosts: tuple[str, ...] = ()
    run_dir: Path | None = None
    runs_root: Path = RUNS_ROOT
    key_dir: Path | None = None
    target_kind: str = "none"            # qnx | mock | none
    start_mock: bool = False
    holdover_ms: int = 3000
    robot: str = "planar2"
    scenario: str | None = None
    world: str = "rundir"                # rundir | legacy-v1 | none
    backend: str = "mujoco"              # legacy-v1 only
    drive_timeout_ms: float = 50.0       # legacy-v1 only
    static_dir: Path = STATIC
    moonshot_dir: Path = MOONSHOT
    token: str | None = None
    estop_ssh_deadline_s: float = 1.5
    max_clients: int = 16
    fault_rate_per_s: float = 5.0
    poll_s: float = 0.5
    allow_qnx_flood: bool = False
    qnx_udp_port: int | None = None      # --plant-port (QNX target only)


class RateLimiter:
    def __init__(self, rate: float, burst: float | None = None) -> None:
        self.rate, self.burst = rate, burst or rate
        self.tokens, self.t = self.burst, time.monotonic()
        self.lock = threading.Lock()

    def allow(self) -> bool:
        with self.lock:
            now = time.monotonic()
            self.tokens = min(self.burst, self.tokens + (now - self.t) * self.rate)
            self.t = now
            if self.tokens >= 1.0:
                self.tokens -= 1.0
                return True
            return False


# --- the application state -------------------------------------------------------------------------
class Dashboard:
    def __init__(self, cfg: DashConfig, target: BaseTarget | None = None) -> None:
        self.cfg = cfg
        self.boot_id = secrets.token_hex(8)
        if cfg.run_dir is None:
            env = os.environ.get("AEGIS_RUN_DIR")
            cfg.run_dir = Path(env) if env else cfg.runs_root / new_run_id()
        self.run_dir = Path(cfg.run_dir).resolve()
        self.run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.run_id = self.run_dir.name
        self.token = cfg.token or secrets.token_hex(32)
        self._write_token()
        self.paths = ShortPath(self.run_dir)
        self.plant = CtlClient(self.paths("plant.ctl"))
        self.brain = CtlClient(self.paths("brain.ctl"))
        self.hub = Hub(cfg.max_clients)
        self.events = EventStore(self.run_dir / "dashboard_events.jsonl")
        self.events.listeners.append(lambda ev: self.hub.publish("event", ev))
        if target is None and cfg.target_kind != "none":
            kw = {"udp_addr": f"127.0.0.1:{cfg.qnx_udp_port}"} if cfg.qnx_udp_port else {}
            target = make_target(cfg.target_kind, holdover_ms=cfg.holdover_ms, robot=cfg.robot,
                                 key_dir=str(cfg.key_dir) if cfg.key_dir else None, **kw)
        self.target = target
        if target is not None:
            target.slog_tail.listeners.append(lambda item: self.hub.publish("slog", item))
        self.limiter = RateLimiter(cfg.fault_rate_per_s)
        self.action_lock = threading.Lock()
        self.action_pool = concurrent.futures.ThreadPoolExecutor(2, thread_name_prefix="target-action")
        self.estop_pool = concurrent.futures.ThreadPoolExecutor(2, thread_name_prefix="estop-lane")
        self._estop_ssh_inflight: concurrent.futures.Future | None = None
        self.estop_session = int.from_bytes(os.urandom(8), "little") or 1
        self.estop_seq = 0
        self.estop_key: bytes | None = None
        self.estop_key_error: str | None = None
        self._load_estop_key()
        # target poller state
        self.status: dict = {}
        self.status_ok_mono: float | None = None
        self.status_error: str | None = None
        self.poller: threading.Thread | None = None
        self._stop = threading.Event()
        self._audit_seen: set = set()
        self._audit_last_id = 0
        self._audit_primed = False
        self._pidin_cache: tuple[float, dict] | None = None
        self._pidin_lock = threading.Lock()
        self._brain_cache: tuple[float, dict | None] = (0.0, None)
        # world
        self.last_telem: dict | None = None
        self.last_pose: dict | None = None
        self.sub: FrameSubscriber | None = None
        self.legacy = None                  # bridge.PlantBridge in --world legacy-v1
        self._legacy_last_event = 0
        self.recorder: Recorder | None = None
        self.replayer: Replayer | None = None

    # --- lifecycle --------------------------------------------------------------------------
    def _write_token(self) -> None:
        path = self.run_dir / "dashboard.token"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, (self.token + "\n").encode())
        finally:
            os.close(fd)

    def _load_estop_key(self) -> None:
        kd = self.cfg.key_dir or Path(os.environ.get("AEGIS_KEY_DIR") or
                                      Path.home() / ".config" / "aegis-qnx" / "keys")
        try:
            self.estop_key = load_key(Path(kd), "estop")
        except (OSError, ValueError) as exc:
            self.estop_key = None
            self.estop_key_error = f"estop.key unavailable ({type(exc).__name__}): UDP E-STOP legs disabled"

    def start(self) -> None:
        if self.target is not None:
            if self.cfg.start_mock and isinstance(self.target, MockLocalTarget):
                self.target.start_stack()
            with contextlib.suppress(TargetError):
                self.target.warmup()
            self.target.start_slog_follow()
            self.poller = threading.Thread(target=self._poll_loop, name="target-poller", daemon=True)
            self.poller.start()
        if self.cfg.world == "rundir":
            # Integrator: the UI renders policy latency from WS "brain" frames (contract §5.12 lists the type), but
            # nothing published them, so the panel always said "no brain stats". Publish brain.ctl stats at 1 Hz.
            threading.Thread(target=self._brain_loop, name="brain-stats", daemon=True).start()
            try:
                self.sub = FrameSubscriber(self.paths("sub/dashboard.sock"), self._on_frame)
                self.sub.start()
            except OSError as exc:
                self.events.add("dashboard", "note", "warn", {"msg": f"frame socket unavailable: {exc}"})
        elif self.cfg.world == "legacy-v1":
            self._start_legacy()
        self.events.add("dashboard", "note", "info", {
            "msg": "dashboard online", "run_id": self.run_id, "boot_id": self.boot_id,
            "target": self.target.kind if self.target else "none", "world": self.cfg.world,
            "estop_key_fp": key_fp(self.estop_key) if self.estop_key else None,
            "estop_key_error": self.estop_key_error})

    def _start_legacy(self) -> None:
        from bridge import PlantBridge       # v1 2-DOF in-process plant (scenarios owns bridge.py)
        port = self.target.udp_port if self.target else CTRL_PORT
        host = getattr(self.target, "udp_host", "127.0.0.1") if self.target else "127.0.0.1"
        self.legacy = PlantBridge(host, port, backend=self.cfg.backend,
                                  drive_timeout_s=self.cfg.drive_timeout_ms / 1000.0)
        self.legacy.start()

    def stop(self) -> None:
        self._stop.set()
        if self.replayer:
            self.replayer.stop()
        if self.recorder:
            self.recorder.stop()
        if self.sub:
            self.sub.stop()
        if self.legacy:
            self.legacy.stop()
        if self.target:
            self.target.close()
        self.action_pool.shutdown(wait=False, cancel_futures=True)
        self.estop_pool.shutdown(wait=False, cancel_futures=True)
        self.paths.close()

    # --- frames -------------------------------------------------------------------------------
    def _on_frame(self, mtype: str, frame: dict) -> None:
        if mtype == "event":
            sev = frame.get("severity") if frame.get("severity") in ("info", "warn", "critical") else "info"
            self.events.add(str(frame.get("source", "plant"))[:16], str(frame.get("kind", "note"))[:32], sev,
                            frame.get("detail") if isinstance(frame.get("detail"), dict) else {},
                            twin=frame.get("twin") if frame.get("twin") in ("P", "U") else None,
                            sim_t=frame.get("sim_t") if isinstance(frame.get("sim_t"), (int, float)) else None,
                            wall_ns=frame.get("wall_ns") if isinstance(frame.get("wall_ns"), int) else None,
                            origin_id=frame.get("id"), persist=False)   # plantd already wrote events.jsonl
            return
        if mtype == "telem":
            self.last_telem = frame
            if isinstance(frame.get("sim_t"), (int, float)):
                self.events.sim_t = float(frame["sim_t"])
        elif mtype == "pose":
            self.last_pose = frame
        self.hub.publish(mtype, frame)

    def legacy_tick(self) -> None:
        """30 Hz: publish the v1 in-process plant snapshot and mirror its event feed."""
        b = self.legacy
        if b is None:
            return
        snap = b.snapshot()
        snap["schema"] = "aegis.telem.legacy-v1"
        snap["sim_t"] = snap.get("t")
        self.events.sim_t = snap.get("t")
        self.last_telem = snap
        self.hub.publish("telem", snap)
        for e in b.events_since(self._legacy_last_event):
            self._legacy_last_event = e["id"]
            self.events.add("plant", "note", SEV_MAP.get(str(e.get("sev", "INFO")).upper(), "info"),
                            {"msg": e.get("msg", ""), "src": e.get("src")}, sim_t=e.get("t"))

    def _brain_loop(self) -> None:
        while not self._stop.is_set():
            with contextlib.suppress(Exception):   # never let stats kill the thread
                st = self.brain_stats()
                if isinstance(st, dict):
                    self.hub.publish("brain", st)
            self._stop.wait(1.0)

    # --- target polling ------------------------------------------------------------------------
    def _poll_loop(self) -> None:
        n = 0
        while not self._stop.is_set():
            try:
                self.poll_once(with_audit=(n % 2 == 0))
            except Exception as exc:     # noqa: BLE001 - the poller must never die (WEB3-02)
                self.status_error = f"poller: {type(exc).__name__}"
            n += 1
            self._stop.wait(self.cfg.poll_s)

    def poll_once(self, with_audit: bool = True) -> None:
        try:
            st = self.target.status()
        except TargetError as exc:
            self.status_error = str(exc)[:200]
            self._publish_status()
            return
        except (ValueError, OSError) as exc:
            self.status_error = f"status unreadable: {type(exc).__name__}"
            self._publish_status()
            return
        if not isinstance(st, dict):
            self.status_error = "status is not a JSON object"
        elif "error" in st:
            self.status_error = f"target reported: {str(st.get('error'))[:80]}"    # WEB3-03
        elif not status_schema(st):
            self.status_error = "unrecognised status schema"
        else:
            flag: list = []
            st = clean(st, flag)
            if flag:
                st["data_invalid"] = True
            self.status = st
            self.status_ok_mono = time.monotonic()
            self.status_error = None
            self._ingest_v1_events(st)
            if with_audit and status_schema(st) == "v2":
                with contextlib.suppress(Exception):
                    self._ingest_audit_rows(self.target.audit())
        self._publish_status()

    def status_view(self) -> dict:
        age = None if self.status_ok_mono is None else round((time.monotonic() - self.status_ok_mono) * 1e3, 1)
        return {"status": self.status or None, "schema": status_schema(self.status) or None,
                "age_ms": age, "stale": age is None or age > 1500, "error": self.status_error,
                "poller_alive": bool(self.poller and self.poller.is_alive()),
                "target": self.target.kind if self.target else "none",
                "chaos_active": bool(self.target and self.target.chaos_active)}

    def _publish_status(self) -> None:
        self.hub.publish("status", self.status_view())

    def _audit_event(self, sev: str, msg: str, extra: dict, prior: bool) -> None:
        self.events.add("qnx", "note", SEV_MAP.get(str(sev).upper(), "info"),
                        {"tag": "audit", "via": "resmgr audit ring (/dev/aegis)", "msg": str(msg)[:300],
                         "prior": prior, **extra}, sim_t=None if prior else self.events.sim_t)

    def _ingest_v1_events(self, st: dict) -> None:
        events = st.get("events")
        if not isinstance(events, list):
            return
        good = [e for e in events if isinstance(e, dict) and isinstance(e.get("id"), int)
                and not isinstance(e.get("id"), bool)]
        if not good:
            return
        if good[-1]["id"] < self._audit_last_id:        # resmgr restarted: ids restart
            self._audit_last_id = 0
            self._audit_event("WARNING", "audit ring ids restarted (resmgr restart?)", {}, False)
        prior = not self._audit_primed
        self._audit_primed = True
        new = [e for e in good if e["id"] > self._audit_last_id]
        if new and self._audit_last_id and new[0]["id"] > self._audit_last_id + 1 and not prior:
            self._audit_event("WARNING", f"audit ids {self._audit_last_id + 1}..{new[0]['id'] - 1} were "
                              "not seen (status window exceeded between polls)", {}, False)
        for e in new:
            self._audit_last_id = e["id"]
            self._audit_event(e.get("sev", "INFO"), e.get("msg", ""),
                              {"target_t_ms": e.get("t_ms"), "audit_id": e["id"]}, prior)

    def _ingest_audit_rows(self, rows: list[dict]) -> None:
        prior = not self._audit_primed
        self._audit_primed = True
        for r in rows:
            key = r.get("id") if isinstance(r.get("id"), int) else hashlib.sha1(
                dumps(r).encode()).hexdigest()
            if key in self._audit_seen:
                continue
            self._audit_seen.add(key)
            if len(self._audit_seen) > 20000:
                self._audit_seen = set(list(self._audit_seen)[-5000:])
            self._audit_event(r.get("sev") or r.get("severity") or "INFO", r.get("msg", ""),
                              {"target_t_mono_ns": r.get("t_mono_ns"), "audit_id": r.get("id")}, prior)

    def pidin(self) -> dict:
        with self._pidin_lock:
            now = time.monotonic()
            if self._pidin_cache and now - self._pidin_cache[0] < 2.0:
                return dict(self._pidin_cache[1], cached=True)
            try:
                data = self.target.pidin()
                data["error"] = None
            except (TargetError, OSError, ValueError) as exc:
                prev = self._pidin_cache[1] if self._pidin_cache else {"lines": [], "rows": []}
                data = dict(prev, error=str(exc)[:200])
            data["wall_ns"] = time.time_ns()
            self._pidin_cache = (now, data)
            return dict(data, cached=False)

    def brain_stats(self) -> dict | None:
        t, cached = self._brain_cache
        if time.monotonic() - t < 1.0:
            return cached
        stats = None
        if self.brain.available():
            with contextlib.suppress(OSError, TimeoutError, ConnectionError, ValueError):
                r = self.brain.call({"op": "stats"}, timeout=0.5)
                if r.get("ok", True):
                    stats = r.get("stats", r)
        self._brain_cache = (time.monotonic(), stats)
        return stats

    # --- config / manifest ------------------------------------------------------------------------
    def world_manifest(self) -> dict | None:
        p = self.run_dir / "manifest.json"
        try:
            m = loads_strict(p.read_text())
        except (OSError, ValueError):
            m = None
        if isinstance(m, dict) and m.get("schema") == "aegis.world.manifest.v1":
            return m
        if self.legacy is not None:
            import aegis_params as P
            return {"schema": "aegis.world.manifest.v1", "run_id": self.run_id, "source": "simulated",
                    "note": "legacy-v1 in-process 2-DOF plant (no bodies/meshes)",
                    "robot": {"name": "planar2", "n": 2, "q_min": list(P.Q_MIN), "q_max": list(P.Q_MAX),
                              "tau_max": list(P.TAU_MAX)}, "bodies": []}
        return None

    def robot_info(self) -> tuple[str, int | None, set[str]]:
        m = self.world_manifest() or {}
        r = m.get("robot") or {}
        name = r.get("name") or self.cfg.robot
        n = r.get("n") if isinstance(r.get("n"), int) else ROBOT_IDS.get(name, (0, None))[1]
        bodies = {b.get("name") for b in m.get("bodies", []) if isinstance(b, dict)
                  and isinstance(b.get("name"), str) and b["name"].startswith("r_")}
        return name, n, bodies

    def policy_label(self) -> str:
        st = self.brain_stats()
        if not st:
            if self.legacy is not None:
                return LABEL_SCRIPTED
            return "policy: none (brain not running)"
        model = str(st.get("model", ""))
        if model == "expert" or st.get("scripted"):
            return LABEL_SCRIPTED
        arch, sha = "?", "????????????"
        with contextlib.suppress(OSError, ValueError, TypeError):
            reg = loads_strict((ROOT / "models" / "registry.json").read_text())
            for m in reg.get("models", []):
                if m.get("name") == model:
                    arch, sha = str(m.get("arch", "?")), str(m.get("sha256", ""))[:12]
        dev = str(st.get("device", ""))
        where = "on GPU 0" if dev.startswith("cuda") else f"on {dev or 'unknown device'}"
        return f"NEURAL POLICY ({arch}, sha256:{sha}) {where}"

    def labels(self) -> dict:
        robot = self.robot_info()[0] if self.cfg.world != "none" else self.cfg.robot
        target = QNX_LABEL if (self.target and self.target.kind == "qnx") else MOCK_LABEL
        if self.target is None:
            target = "target: none (no shield attached)"
        out = {"humans": LABEL_HUMANS, "robot_physics": ROBOT_PHYSICS.get(robot, ROBOT_PHYSICS["planar2"]),
               "sensors": LABEL_SENSORS, "policy": self.policy_label(), "target": target,
               "replay_template": "REPLAY of run {run_id} · {speed}x", "injected_prefix": "INJECTED: ",
               "synthetic_voice": "SYNTHETIC VOICE", "disclaimer": LABEL_DISCLAIMER}
        if self.replayer and self.replayer.active:
            out["replay"] = self.replayer.label
        return out

    def features(self) -> dict:
        return {"scene3d": (self.cfg.static_dir / "js" / "scene3d" / "index.js").exists(),
                "native_render": any((self.run_dir / "render").glob("snapshot_*.jpg"))
                if (self.run_dir / "render").is_dir() else False,
                "brain": self.brain.available(),
                "humans": bool((self.world_manifest() or {}).get("scan_windows")),
                "moonshot": (self.cfg.moonshot_dir / "manifest.json").is_file(),
                "plant": self.plant.available() or self.legacy is not None,
                "legacy_v1": self.legacy is not None}

    # --- E-STOP lane ----------------------------------------------------------------------------
    def estop_frame(self, reason: int) -> bytes | None:
        if self.estop_key is None:
            return None
        robot, n, _ = self.robot_info()
        rid, n_def = ROBOT_IDS.get(robot, (1, 2))
        self.estop_seq += 1
        return pack_estop_latch(self.estop_key, n_joints=n or n_def, robot_id=rid,
                                session_id=self.estop_session, seq=self.estop_seq, reason=reason,
                                t_wall_ns=time.time_ns())


# --- recorder / replayer -----------------------------------------------------------------------
class Recorder:
    """Writes every broadcast frame of this dashboard to $RUN/dashboard_record/<UTC>.jsonl."""

    MAX_BYTES = 512 * 1024 * 1024

    def __init__(self, dash: Dashboard) -> None:
        self.dash = dash
        d = dash.run_dir / "dashboard_record"
        d.mkdir(exist_ok=True, mode=0o700)
        self.path = d / f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.jsonl"
        self.q: collections.deque = collections.deque()
        self.ev = threading.Event()
        self.bytes = 0
        self.frames = 0
        self.active = True
        with open(self.path, "w") as fh:
            fh.write(dumps({"schema": "aegis.dashboard.record.v1", "run_id": dash.run_id,
                            "boot_id": dash.boot_id, "started_wall_ns": time.time_ns(),
                            "labels": dash.labels()}) + "\n")
        self.thread = threading.Thread(target=self._writer, name="recorder", daemon=True)
        self.thread.start()
        dash.hub.taps.append(self._tap)

    def _tap(self, mtype: str, text: str) -> None:
        if self.active and mtype in ("pose", "telem", "event", "status"):
            self.q.append(text)
            self.ev.set()

    def _writer(self) -> None:
        with open(self.path, "a") as fh:
            while self.active or self.q:
                self.ev.wait(0.2)
                self.ev.clear()
                while self.q:
                    line = self.q.popleft()
                    fh.write(line[:-1] + f',"wall_ns":{time.time_ns()}}}\n')
                    self.bytes += len(line)
                    self.frames += 1
                    if self.bytes > self.MAX_BYTES:
                        self.active = False
                fh.flush()

    def stop(self) -> dict:
        self.active = False
        with contextlib.suppress(ValueError):
            self.dash.hub.taps.remove(self._tap)
        self.ev.set()
        self.thread.join(timeout=3)
        return {"path": str(self.path.relative_to(self.dash.run_dir)), "frames": self.frames,
                "bytes": self.path.stat().st_size}


class Replayer:
    """Replays recorded frames (dashboard_record/*.jsonl, or a fixture/frames file whose lines are
    aegis.* frames) on the WebSocket, every frame tagged with the REPLAY label (§1.6)."""

    def __init__(self, dash: Dashboard, src: Path, run_id: str, speed: float, t0: float) -> None:
        self.dash, self.src, self.run_id, self.speed, self.t0 = dash, src, run_id, speed, t0
        self.label = f"REPLAY of run {run_id} · {speed:g}x"
        self.active = True
        self.stop_ev = threading.Event()
        self.sent = 0
        self.thread = threading.Thread(target=self._run, name="replayer", daemon=True)

    def start(self) -> None:
        self.dash.hub.replay_active = True
        self.thread.start()

    def _frames(self):
        with open(self.src) as fh:
            for i, line in enumerate(fh):
                if i > 2_000_000:
                    break
                try:
                    obj = loads_strict(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                if "type" in obj and "data" in obj:
                    mtype, data = obj["type"], obj["data"]
                else:
                    mtype, data = SCHEMA_TYPE.get(obj.get("schema")), obj
                if mtype in ("pose", "telem", "event") and isinstance(data, dict):
                    yield mtype, data

    def _run(self) -> None:
        meta = {"replay": {"run_id": self.run_id, "speed": self.speed, "label": self.label}}
        start_wall = time.monotonic()
        try:
            for mtype, data in self._frames():
                if self.stop_ev.is_set():
                    break
                t = data.get("sim_t")
                if not isinstance(t, (int, float)) or t < self.t0:
                    continue
                due = start_wall + (t - self.t0) / self.speed
                delay = due - time.monotonic()
                if delay > 0 and self.stop_ev.wait(min(delay, 5.0)):
                    break
                self.dash.hub.publish(mtype, data, live=False, meta=meta)
                self.sent += 1
        finally:
            self.active = False
            self.dash.hub.replay_active = False
            self.dash.events.add("dashboard", "note", "info", {"msg": f"replay ended ({self.sent} frames)",
                                                               "replay": self.label})

    def stop(self) -> None:
        self.stop_ev.set()
        self.thread.join(timeout=2)


def find_replay_source(dash: Dashboard, run_id: str) -> Path | None:
    if run_id.startswith("fixture:"):
        name = run_id.split(":", 1)[1]
        if not RUN_ID_RE.match(name):
            return None
        p = HOST_SIM / "world" / "scenarios" / "fixtures" / f"{name}.jsonl"
        return p if p.is_file() else None
    base = (dash.run_dir if run_id == dash.run_id else dash.cfg.runs_root / run_id)
    recs = sorted((base / "dashboard_record").glob("*.jsonl")) if (base / "dashboard_record").is_dir() else []
    if recs:
        return recs[-1]
    f = base / "frames.jsonl"
    return f if f.is_file() else None


# --- ASGI security middleware -------------------------------------------------------------------
class SecurityMiddleware:
    """Host allowlist (DNS rebinding), Origin check, token on non-GET HTTP and on every WS,
    security headers on every HTTP response."""

    def __init__(self, app, dash: Dashboard) -> None:
        self.app = app
        self.dash = dash
        port = dash.cfg.port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
        if dash.cfg.allow_remote:
            hosts.add(f"{dash.cfg.host}:{port}")
            hosts.update(dash.cfg.allowed_hosts)
        self.hosts = {h.lower() for h in hosts}

    @staticmethod
    def _hdr(scope, name: bytes) -> str | None:
        for k, v in scope.get("headers", []):
            if k == name:
                return v.decode("latin-1")
        return None

    def _check(self, scope) -> tuple[int, str] | None:
        host = (self._hdr(scope, b"host") or "").lower()
        if host not in self.hosts:
            return 421, "host not allowed"
        origin = self._hdr(scope, b"origin")
        if origin is not None and origin.lower() != f"http://{host}":
            return 403, "origin not allowed"
        if scope["type"] == "websocket":
            protos = [p.strip() for p in (self._hdr(scope, b"sec-websocket-protocol") or "").split(",")]
            tok = next((p[6:] for p in protos if p.startswith("token.")), "")
            if "aegis.v2" not in protos or not hmac.compare_digest(tok, self.dash.token):
                return 403, "token required"
        elif scope.get("method", "GET") not in ("GET", "HEAD"):
            tok = self._hdr(scope, b"x-aegis-token") or ""
            if not hmac.compare_digest(tok, self.dash.token):
                return 403, "token required"
        return None

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        bad = self._check(scope)
        if scope["type"] == "websocket":
            if bad:
                await receive()                              # websocket.connect
                await send({"type": "websocket.close", "code": 1008, "reason": bad[1]})
                return
            return await self.app(scope, receive, send)
        if bad:
            body = dumps({"ok": False, "error": bad[1]}).encode()
            await send({"type": "http.response.start", "status": bad[0],
                        "headers": [(b"content-type", b"application/json"),
                                    (b"content-length", str(len(body)).encode())] + SECURITY_HEADERS})
            await send({"type": "http.response.body", "body": body})
            return

        async def send_wrapped(msg):
            if msg["type"] == "http.response.start":
                names = {k.lower() for k, _ in msg.get("headers", [])}
                msg = dict(msg, headers=list(msg.get("headers", [])) +
                           [h for h in SECURITY_HEADERS if h[0] not in names])
            await send(msg)

        return await self.app(scope, receive, send_wrapped)


# --- the FastAPI app ------------------------------------------------------------------------------
def create_app(cfg: DashConfig, target: BaseTarget | None = None) -> FastAPI:
    dash = Dashboard(cfg, target)

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        dash.hub.loop = asyncio.get_running_loop()
        await asyncio.to_thread(dash.start)
        task = asyncio.create_task(_legacy_pump()) if dash.legacy is not None else None
        try:
            yield
        finally:
            if task:
                task.cancel()
            await asyncio.to_thread(dash.stop)

    async def _legacy_pump():
        while True:
            await asyncio.to_thread(dash.legacy_tick)
            await asyncio.sleep(1 / 30)

    app = FastAPI(title="AEGIS-QNX Mission Control", lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.state.dash = dash
    app.add_middleware(SecurityMiddleware, dash=dash)
    if cfg.static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=cfg.static_dir), name="static")
    if (cfg.moonshot_dir / "manifest.json").is_file() and (cfg.moonshot_dir / "web").is_dir():
        app.mount("/moonshot", StaticFiles(directory=cfg.moonshot_dir / "web", html=True), name="moonshot")

    def client_info(req: Request) -> dict:
        return {"client": req.client.host if req.client else None, "origin": req.headers.get("origin"),
                "auth": "dashboard-token"}

    async def body_json(req: Request) -> dict:
        raw = await req.body()
        if len(raw) > MAX_BODY:
            raise ParamError("request body too large")
        if not raw.strip():
            return {}
        try:
            obj = loads_strict(raw)
        except ValueError as exc:
            raise ParamError(f"invalid JSON body: {exc}") from None
        if not isinstance(obj, dict):
            raise ParamError("body must be a JSON object")
        return obj

    def now_meta(ev: dict | None = None) -> dict:
        return {"event_id": ev["id"] if ev else None, "sim_t": dash.events.sim_t, "wall_ns": time.time_ns()}

    def err(status: int, msg: str, **kw) -> Response:
        return jresp({"ok": False, "error": msg, **kw}, status)

    # ---------- GET ---------------------------------------------------------------------------
    @app.get("/")
    async def index() -> Response:
        p = cfg.static_dir / "index.html"
        if not p.is_file():
            return err(404, "index.html missing")
        html = p.read_text()
        meta = f'<meta name="aegis-token" content="{dash.token}">'
        pat = re.compile(r'<meta\s+name="aegis-token"\s+content="[^"]*"\s*/?>', re.I)
        if pat.search(html):
            html = pat.sub(meta, html, count=1)
        else:
            html = re.sub(r"(<head[^>]*>)", r"\1" + meta, html, count=1, flags=re.I) \
                if re.search(r"<head[^>]*>", html, re.I) else meta + html
        return HTMLResponse(html, headers={"cache-control": "no-store"})

    @app.get("/api/config")
    async def config() -> Response:
        robot, n, _ = await asyncio.to_thread(dash.robot_info)
        return jresp({"labels": await asyncio.to_thread(dash.labels), "faults": fault_schema(),
                      "target": (dash.target.kind if dash.target else "none"),
                      "target_info": dash.target.info() if dash.target else None,
                      "robot": robot, "n_joints": n, "scenario": cfg.scenario,
                      "run_id": dash.run_id, "boot_id": dash.boot_id, "world": cfg.world,
                      "features": await asyncio.to_thread(dash.features),
                      "ports": {"dashboard": cfg.port,
                                "qnx_udp": f"{dash.target.udp_host}:{dash.target.udp_port}" if dash.target else None},
                      "estop": {"udp_lane": dash.estop_key is not None, "error": dash.estop_key_error,
                                "key_fp": key_fp(dash.estop_key) if dash.estop_key else None}})

    @app.get("/api/world/manifest")
    async def world_manifest() -> Response:
        m = await asyncio.to_thread(dash.world_manifest)
        return jresp(m) if m else err(404, "no world manifest (plantd not attached to this run dir)")

    @app.get("/api/state")
    async def api_state() -> Response:
        return jresp({"run_id": dash.run_id, "boot_id": dash.boot_id, "telem": dash.last_telem,
                      "pose_seq": (dash.last_pose or {}).get("seq"), **{"target_status": dash.status_view()},
                      "last_event_id": dash.events.last_id,
                      "replay": dash.replayer.label if dash.replayer and dash.replayer.active else None,
                      "recording": bool(dash.recorder and dash.recorder.active),
                      "frames_rx": dict(dash.sub.counts) if dash.sub else {}})

    @app.get("/api/events")
    async def api_events(since: int = 0) -> Response:
        return jresp(dash.events.since(max(0, since)))

    @app.get("/api/target/status")
    async def target_status() -> Response:
        if dash.target is None:
            return err(409, "no target configured")
        return jresp(dash.status_view())

    @app.get("/api/target/slog")
    async def target_slog(since: int = 0) -> Response:
        if dash.target is None:
            return err(409, "no target configured")
        lines = dash.target.slog_tail.since(max(0, since))
        return jresp({"lines": lines, "last_seq": dash.target.slog_tail.seq,
                      "source": "slog2info -w" if dash.target.kind == "qnx" else "mock slog2.log"})

    @app.get("/api/target/pidin")
    async def target_pidin() -> Response:
        if dash.target is None:
            return err(409, "no target configured")
        return jresp(await asyncio.to_thread(dash.pidin))

    @app.get("/api/brain/stats")
    async def brain_stats() -> Response:
        st = await asyncio.to_thread(dash.brain_stats)
        return jresp(st) if st is not None else err(503, "brain not running (no brain.ctl reply)")

    @app.get("/api/render/snapshot.jpg")
    async def render_snapshot(camera: str = "cam_hero") -> Response:
        if not CAMERA_RE.match(camera):
            return err(422, "bad camera name")
        p = dash.run_dir / "render" / f"snapshot_{camera}.jpg"
        if not p.is_file():
            return err(404, "no snapshot for this camera (render-native live mode not running)")
        return FileResponse(p, media_type="image/jpeg", headers={"cache-control": "no-store"})

    def run_path(run_id: str) -> Path | None:
        if not RUN_ID_RE.match(run_id):
            return None
        p = dash.run_dir if run_id == dash.run_id else (cfg.runs_root / run_id)
        try:
            p = p.resolve()
        except OSError:
            return None
        ok = p == dash.run_dir or p.parent == Path(cfg.runs_root).resolve()
        return p if ok and p.is_dir() else None

    @app.get("/api/runs")
    async def runs() -> Response:
        def scan():
            out = []
            roots = sorted({Path(cfg.runs_root).resolve()} | {dash.run_dir.parent})
            seen = set()
            for root in roots:
                if not root.is_dir():
                    continue
                for d in root.iterdir():
                    if d in seen or not d.is_dir() or not RUN_ID_RE.match(d.name):
                        continue
                    seen.add(d)
                    out.append({"run_id": d.name, "mtime": d.stat().st_mtime,
                                "current": d == dash.run_dir,
                                "blackbox": (d / "blackbox.json").is_file(),
                                "plantlog": (d / "plantlog").is_dir(),
                                "recordings": len(list((d / "dashboard_record").glob("*.jsonl")))
                                if (d / "dashboard_record").is_dir() else 0,
                                "world_manifest": (d / "manifest.json").is_file()})
            out.sort(key=lambda r: r["mtime"], reverse=True)
            return out[:200]
        return jresp({"runs": await asyncio.to_thread(scan)})

    @app.get("/api/runs/{run_id}/blackbox")
    async def blackbox(run_id: str) -> Response:
        p = run_path(run_id)
        if p is None:
            return err(404, "unknown run")
        f = p / "blackbox.json"
        if not f.is_file() or f.stat().st_size > 32 * 1024 * 1024:
            return err(404, "no blackbox.json for this run (campaign.blackbox not run)")
        try:
            return jresp(loads_strict(f.read_text()))
        except ValueError:
            return err(502, "blackbox.json is not valid JSON")

    @app.get("/api/runs/{run_id}/plantlog")
    async def plantlog(run_id: str, t0: float = 0.0, t1: float = 1e9, max_points: int = 2000) -> Response:
        p = run_path(run_id)
        if p is None:
            return err(404, "unknown run")
        if not (math.isfinite(t0) and math.isfinite(t1)) or t1 < t0 or not 10 <= max_points <= 20000:
            return err(422, "bad window (finite t0 <= t1, 10 <= max_points <= 20000)")
        try:
            data = await asyncio.to_thread(load_plantlog, p / "plantlog", t0, t1, max_points)
        except FileNotFoundError:
            return err(404, "no plantlog for this run")
        except ValueError as exc:
            return err(502, f"plantlog unreadable: {exc}")
        return jresp(data)

    # ---------- POST: E-STOP lane (never queued behind the action lock) --------------------------
    async def do_estop(req: Request, reason: int = 2) -> Response:
        t0 = time.perf_counter()
        legs: dict[str, dict] = {}
        frame = dash.estop_frame(reason)
        # leg 1: UDP ESTOP_LATCH to QNX (any source may latch; QNX never replies to it)
        if dash.target is not None:
            if frame is None:
                legs["udp_qnx"] = {"ok": False, "error": dash.estop_key_error}
            else:
                ts = time.perf_counter()
                try:
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                        s.sendto(frame, (dash.target.udp_host, dash.target.udp_port))
                    # "ok" = datagram sent. QNX never acknowledges ESTOP_LATCH, and a v1 controller
                    # rejects the v2 frame as malformed; the ssh/device leg is the confirmed path there.
                    legs["udp_qnx"] = {"ok": True, "sent": True, "acknowledged": False,
                                       "ms": round((time.perf_counter() - ts) * 1e3, 3),
                                       "to": f"{dash.target.udp_host}:{dash.target.udp_port}"}
                except OSError as exc:
                    legs["udp_qnx"] = {"ok": False, "error": type(exc).__name__}
        loop = asyncio.get_running_loop()
        waits = []

        def plant_leg():
            ts = time.perf_counter()
            if dash.legacy is not None:
                return {"ok": False, "skipped": "legacy-v1 plant has no ESTOP input (target device covers it)"}
            if not dash.plant.available():
                return {"ok": False, "error": "plantd not attached"}
            try:
                r = dash.plant.call({"op": "estop", "frame_hex": frame.hex() if frame else None,
                                     "reason": reason}, timeout=0.15)
                return {"ok": bool(r.get("ok")), "ms": round((time.perf_counter() - ts) * 1e3, 3),
                        "error": r.get("error")}
            except (OSError, TimeoutError, ConnectionError) as exc:
                return {"ok": False, "error": str(exc)[:120]}

        def ssh_leg():
            ts = time.perf_counter()
            try:
                out = dash.target.estop_latch()
                return {"ok": True, "ms": round((time.perf_counter() - ts) * 1e3, 3), "out": out[:80]}
            except TargetError as exc:
                return {"ok": False, "ms": round((time.perf_counter() - ts) * 1e3, 3), "error": str(exc)}

        fut_plant = loop.run_in_executor(dash.estop_pool, plant_leg)
        waits.append(("plant", fut_plant))
        if dash.target is not None:
            inflight = dash._estop_ssh_inflight
            if inflight is not None and not inflight.done():
                legs["ssh_device"] = {"ok": None, "pending": True, "note": "previous ssh latch still in flight"}
            else:
                cf = dash.estop_pool.submit(ssh_leg)
                dash._estop_ssh_inflight = cf
                waits.append(("ssh_device", asyncio.wrap_future(cf)))
        done, pending = await asyncio.wait([f for _, f in waits], timeout=cfg.estop_ssh_deadline_s)
        for name, f in waits:
            legs[name] = f.result() if f in done else {"ok": None, "pending": True}
        total_ms = round((time.perf_counter() - t0) * 1e3, 3)
        ok = any(v.get("ok") for v in legs.values())
        ev = dash.events.add("dashboard", "estop_latch", "critical",
                             {"legs": legs, "total_ms": total_ms, "reason": reason, **client_info(req)})
        for name, f in waits:
            if f in pending:
                def _late(fut, name=name):
                    with contextlib.suppress(Exception):
                        dash.events.add("dashboard", "note", "warn" if not fut.result().get("ok") else "info",
                                        {"msg": f"E-STOP {name} leg completed late", "leg": fut.result()})
                f.add_done_callback(_late)
        return jresp({"ok": ok, "legs": legs, "total_ms": total_ms, **now_meta(ev)}, 200 if ok else 502)

    @app.post("/api/estop")
    async def estop(req: Request) -> Response:
        return await do_estop(req)

    @app.post("/api/target/estop")       # v1 alias (latch only; the old toggle is gone, L-26)
    async def estop_v1_alias(req: Request) -> Response:
        return await do_estop(req)

    @app.post("/api/estop/reset")
    async def estop_reset(req: Request) -> Response:
        try:
            body = await body_json(req)
        except ParamError as exc:
            return err(422, str(exc))
        step = body.get("step")
        if set(body) - {"step"} or step not in ("RESET", "ENABLE"):
            return err(422, 'body must be {"step": "RESET" | "ENABLE"}')
        return await target_action(req, f"estop_reset:{step}", lambda: dash.target.estop_reset(step),
                                   severity="warn")

    # ---------- POST: target actions (non-queueing) -------------------------------------------
    async def target_action(req: Request, name: str, fn, *, severity: str = "info",
                            extra: dict | None = None, rate_limited: bool = True) -> Response:
        if dash.target is None:
            return err(409, "no target configured (start with --target qnx|mock)")
        if rate_limited and not dash.limiter.allow():
            return err(429, "rate limited (5 actions/s)")
        if not dash.action_lock.acquire(blocking=False):
            return err(409, "busy: another target action is in progress (not queued)")
        t0 = time.perf_counter()
        try:
            out = await asyncio.get_running_loop().run_in_executor(dash.action_pool, fn)
        except TargetUncertain as exc:
            ev = dash.events.add("dashboard", "note", "critical",
                                 {"msg": f"operator action {name}: OUTCOME UNKNOWN ({exc})", "action": name,
                                  **client_info(req), **(extra or {})})
            return jresp({"ok": False, "action": name, "uncertain": True, "error": str(exc), **now_meta(ev)}, 502)
        except (TargetError, ValueError) as exc:
            ev = dash.events.add("dashboard", "note", "warn",
                                 {"msg": f"operator action {name} failed: {exc}", "action": name,
                                  **client_info(req), **(extra or {})})
            print(f"[dashboard] {name} failed: {getattr(exc, 'detail', exc)}", file=sys.stderr)
            return jresp({"ok": False, "action": name, "error": str(exc), **now_meta(ev)}, 502)
        finally:
            dash.action_lock.release()
        dt = round((time.perf_counter() - t0) * 1e3, 1)
        ev = dash.events.add("dashboard", "note", severity,
                             {"msg": f"operator action {name}: ok", "action": name, "output": str(out)[:400],
                              "elapsed_ms": dt, **client_info(req), **(extra or {})})
        return jresp({"ok": True, "action": name, "output": out, "elapsed_ms": dt, **now_meta(ev)})

    async def do_chaos(req: Request, params: dict) -> Response:
        try:
            p = validate_fault("chaos_storm", params)
        except ParamError as exc:
            return err(422, str(exc))
        return await target_action(req, "chaos_storm", lambda: dash.target.chaos(p["seconds"]),
                                   severity="warn", extra={"applied": p})

    @app.post("/api/target/chaos")
    async def target_chaos(req: Request) -> Response:
        try:
            body = await body_json(req)
        except ParamError as exc:
            return err(422, str(exc))
        return await do_chaos(req, body)

    @app.post("/api/target/slay")
    async def target_slay(req: Request) -> Response:
        return await target_action(req, "slay_primary", dash.target.slay_primary if dash.target else None,
                                   severity="critical",
                                   extra={"pid_before": primary_pid_of(dash.status) if dash.status else None})

    @app.post("/api/target/respawn")
    async def target_respawn(req: Request) -> Response:
        return await target_action(req, "RESPAWN", lambda: dash.target.command("RESPAWN"))

    @app.post("/api/target/handback")
    async def target_handback(req: Request) -> Response:
        return await target_action(req, "HANDBACK", lambda: dash.target.command("HANDBACK"))

    @app.post("/api/target/reset_counters")
    async def target_reset_counters(req: Request) -> Response:
        st = dash.status or {}
        before = st.get("counters") if status_schema(st) == "v2" else {
            k: v for k, v in st.items() if isinstance(v, int) and not isinstance(v, bool)}
        return await target_action(req, "RESET_COUNTERS", lambda: dash.target.command("RESET_COUNTERS"),
                                   severity="warn", extra={"counters_before": before})

    @app.post("/api/target/mark")
    async def target_mark(req: Request) -> Response:
        try:
            body = await body_json(req)
        except ParamError as exc:
            return err(422, str(exc))
        tok = body.get("token")
        if set(body) - {"token"} or not isinstance(tok, str) or not MARK_RE.match(tok):
            return err(422, 'body must be {"token": "[A-Za-z0-9_-]{1,32}"}')
        r = await target_action(req, "MARK", lambda: dash.target.command("MARK", tok), rate_limited=False)
        if r.status_code == 200:
            dash.events.add("dashboard", "mark", "info", {"token": tok})
        return r

    # ---------- POST: faults ----------------------------------------------------------------------
    async def do_fault(req: Request, name: str, params: dict, from_query: bool) -> Response:
        if name not in FAULTS:
            return err(404, f"unknown fault {name!r}")
        if name == "estop":
            return await do_estop(req)
        if name == "chaos_storm":
            return await do_chaos(req, params)
        robot, n, bodies = await asyncio.to_thread(dash.robot_info)
        try:
            applied = validate_fault(name, params, from_query=from_query, n_joints=n, body_names=bodies)
        except ParamError as exc:
            return err(422, str(exc), fault=name)
        if name == "slay_primary":
            return await target_slay(req)
        if not dash.limiter.allow():
            return err(429, "rate limited (5 faults/s)", fault=name)
        if name == "network_flood" and dash.target is not None and dash.target.kind == "qnx" \
                and not cfg.allow_qnx_flood:
            return err(409, "network_flood is mock-target only unless the integrator passes --allow-qnx-flood")
        if dash.legacy is not None:
            return await legacy_fault(req, name, applied, params)
        ctl = dash.plant if FAULTS[name]["dispatch"] == "plant" else dash.brain
        who = "plantd" if ctl is dash.plant else "brain supervisor"
        if not ctl.available():
            return err(503, f"{who} not attached to run {dash.run_id} (no {Path(ctl.path).name})", fault=name)
        try:
            resp = await asyncio.to_thread(ctl.call, {"op": "inject", "name": name, "params": applied}, 2.0)
        except (OSError, TimeoutError, ConnectionError) as exc:
            return err(502, f"{who}: {exc}", fault=name)
        if not resp.get("ok"):
            status = 422 if "param" in str(resp.get("error", "")).lower() else 502
            dash.events.add("dashboard", "note", "warn", {"msg": f"fault {name} refused by {who}: "
                                                          f"{resp.get('error')}", **client_info(req)})
            return err(status, f"{who}: {resp.get('error')}", fault=name)
        out = {"ok": True, "name": name, "applied": resp.get("applied", applied),
               "event_id": resp.get("event_id"), "sim_t": resp.get("sim_t"), "wall_ns": resp.get("wall_ns")}
        dash.events.add("dashboard", "note", "info", {"msg": f"operator injected {name}", "fault": name,
                                                      "applied": out["applied"], **client_info(req)})
        if name == "payload_swap" and applied["declared"] and dash.target is not None:
            try:
                out["target"] = await asyncio.to_thread(dash.target.command, "PAYLOAD", applied["kg"])
            except (TargetError, ValueError) as exc:
                out["target_error"] = str(exc)
        return jresp(out)

    async def legacy_fault(req: Request, name: str, p: dict, raw: dict) -> Response:
        b = dash.legacy
        if name == "rogue_torque":
            # The v1 plant has exactly one rogue behaviour: a fixed +80/+60 Nm push toward the limits.
            if raw.get("direction", "toward_limit") != "toward_limit" or p["frac"] != 1.0:
                return err(422, "legacy-v1 world supports rogue_torque only as the fixed +80/+60 Nm push "
                                "toward the limits (direction=toward_limit, frac=1.0)")
            p = dict(p, direction="toward_limit")
            b.inject_rogue(p["duration_s"])
        elif name == "policy_freeze":
            b.inject_freeze(p["duration_s"])
        elif name == "corrupt_packets":
            # bridge.inject_corrupt itself sets pending = max(pending, count) (scenarios, WEB2-02). Passing the
            # difference (pre-merge ui-back) under-counted: counts [1, 2] left 1 pending (fuzz property test).
            b.inject_corrupt(p["count"])
        else:
            return err(409, f"{name} is not available in the legacy-v1 world (2-DOF in-process plant)")
        ev = dash.events.add("dashboard", "fault_start", "warn",
                             {"fault": name, "applied": p, "world": "legacy-v1", **client_info(req)})
        return jresp({"ok": True, "name": name, "applied": p, **now_meta(ev)})

    # v1 aliases kept until the integrator retires them (old FEATURE_MAP / capture scripts).
    @app.post("/api/fault/rogue")
    async def fault_rogue_v1(req: Request) -> Response:
        q = {"duration_s": req.query_params["duration"]} if "duration" in req.query_params else {}
        if dash.legacy is not None:
            q["direction"] = "toward_limit"
        return await do_fault(req, "rogue_torque", q, True)

    @app.post("/api/fault/freeze")
    async def fault_freeze_v1(req: Request) -> Response:
        q = {"duration_s": req.query_params["duration"]} if "duration" in req.query_params else {}
        return await do_fault(req, "policy_freeze", q, True)

    @app.post("/api/fault/corrupt")
    async def fault_corrupt_v1(req: Request) -> Response:
        q = {"count": req.query_params["count"]} if "count" in req.query_params else {}
        return await do_fault(req, "corrupt_packets", q, True)

    @app.post("/api/sim/reset")
    async def sim_reset_v1(req: Request) -> Response:
        return await scenario_reset(req)

    @app.post("/api/fault/{name}")
    async def fault(name: str, req: Request) -> Response:
        try:
            body = await body_json(req)
        except ParamError as exc:
            return err(422, str(exc))
        if req.query_params:
            if body:
                return err(422, "give params either as a JSON body or as a query string, not both")
            return await do_fault(req, name, dict(req.query_params), True)
        return await do_fault(req, name, body, False)

    # ---------- POST: scenario / record / replay ----------------------------------------------------
    @app.post("/api/scenario/select")
    async def scenario_select(req: Request) -> Response:
        try:
            body = await body_json(req)
        except ParamError as exc:
            return err(422, str(exc))
        if set(body) - {"scenario", "model", "seed"}:
            return err(422, "allowed keys: scenario, model, seed")
        sc, model, seed = body.get("scenario"), body.get("model", "expert"), body.get("seed", 0)
        if sc not in ("bedside_efast", "legacy_pendulum", "efast_no_humans"):
            return err(422, "scenario must be bedside_efast | legacy_pendulum | efast_no_humans")
        if not isinstance(model, str) or not MODEL_RE.match(model):
            return err(422, "bad model name")
        if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed < 2 ** 31:
            return err(422, "seed must be an int 0..2^31-1")
        if dash.legacy is not None:
            return err(409, "legacy-v1 world has a single fixed scenario")
        return await plant_op(req, {"op": "select", "scenario": sc, "model": model, "seed": seed})

    @app.post("/api/scenario/reset")
    async def scenario_reset(req: Request) -> Response:
        if dash.legacy is not None:
            dash.legacy.reset()
            ev = dash.events.add("dashboard", "note", "info", {"msg": "legacy-v1 plant re-homed, metrics "
                                                               "cleared", **client_info(req)})
            return jresp({"ok": True, **now_meta(ev)})
        return await plant_op(req, {"op": "reset"})

    async def plant_op(req: Request, op: dict) -> Response:
        if not dash.plant.available():
            return err(503, f"plantd not attached to run {dash.run_id}")
        try:
            resp = await asyncio.to_thread(dash.plant.call, op, 3.0)
        except (OSError, TimeoutError, ConnectionError) as exc:
            return err(502, f"plantd: {exc}")
        ev = dash.events.add("dashboard", "note", "info" if resp.get("ok") else "warn",
                             {"msg": f"operator {op['op']}: {'ok' if resp.get('ok') else resp.get('error')}",
                              "request": op, **client_info(req)})
        return jresp({**resp, "dashboard_event_id": ev["id"]}, 200 if resp.get("ok") else 502)

    @app.post("/api/record/start")
    async def record_start(req: Request) -> Response:
        if dash.recorder and dash.recorder.active:
            return err(409, "already recording")
        dash.recorder = await asyncio.to_thread(Recorder, dash)
        ev = dash.events.add("dashboard", "note", "info", {"msg": "recording started",
                                                           "file": dash.recorder.path.name, **client_info(req)})
        return jresp({"ok": True, "file": dash.recorder.path.name, **now_meta(ev)})

    @app.post("/api/record/stop")
    async def record_stop(req: Request) -> Response:
        if not dash.recorder or not dash.recorder.active:
            return err(409, "not recording")
        info = await asyncio.to_thread(dash.recorder.stop)
        ev = dash.events.add("dashboard", "note", "info", {"msg": "recording stopped", **info, **client_info(req)})
        return jresp({"ok": True, **info, **now_meta(ev)})

    @app.post("/api/replay/start")
    async def replay_start(req: Request) -> Response:
        try:
            body = await body_json(req)
        except ParamError as exc:
            return err(422, str(exc))
        run_id, speed, t0 = body.get("run_id"), body.get("speed", 1.0), body.get("t0", 0.0)
        if set(body) - {"run_id", "speed", "t0"} or not isinstance(run_id, str):
            return err(422, 'body must be {"run_id", "speed", "t0"}')
        for v in (speed, t0):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                return err(422, "speed and t0 must be finite numbers")
        if not 0.05 <= speed <= 4.0 or t0 < 0:
            return err(422, "speed must be 0.05..4 and t0 >= 0 (never clamped)")
        if not (run_id.startswith("fixture:") or RUN_ID_RE.match(run_id)):
            return err(422, "bad run_id")
        src = await asyncio.to_thread(find_replay_source, dash, run_id)
        if src is None:
            return err(404, "no recorded frames for this run (dashboard_record/*.jsonl or frames.jsonl)")
        if dash.replayer and dash.replayer.active:
            await asyncio.to_thread(dash.replayer.stop)
        dash.replayer = Replayer(dash, src, run_id.removeprefix("fixture:"), float(speed), float(t0))
        dash.replayer.start()
        ev = dash.events.add("dashboard", "note", "info", {"msg": "replay started", "label": dash.replayer.label,
                                                           "source": src.name, **client_info(req)})
        return jresp({"ok": True, "label": dash.replayer.label, **now_meta(ev)})

    @app.post("/api/replay/stop")
    async def replay_stop(req: Request) -> Response:
        if not dash.replayer or not dash.replayer.active:
            return err(409, "no replay running")
        await asyncio.to_thread(dash.replayer.stop)
        return jresp({"ok": True, "sent": dash.replayer.sent})

    # ---------- WebSocket ----------------------------------------------------------------------
    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        if len(dash.hub.clients) >= dash.hub.max_clients:
            await ws.close(code=1013, reason="too many clients")
            return
        await ws.accept(subprotocol="aegis.v2")
        client = WSClient()
        dash.hub.clients.add(client)

        async def reader():
            with contextlib.suppress(WebSocketDisconnect, RuntimeError):
                while True:
                    await ws.receive_text()           # client messages are ignored (no commands on WS)

        rtask = asyncio.create_task(reader())
        try:
            await ws.send_text(dumps({"type": "hello", "boot_id": dash.boot_id, "run_id": dash.run_id,
                                      "target": dash.target.kind if dash.target else "none",
                                      "labels": await asyncio.to_thread(dash.labels),
                                      "last_event_id": dash.events.last_id}))
            for t in ("status", "telem", "pose", "brain"):
                if t in dash.hub.last:
                    await ws.send_text(dash.hub.last[t])
            while not rtask.done():
                try:
                    await asyncio.wait_for(client.wake.wait(), 1.0)
                except asyncio.TimeoutError:
                    continue
                client.wake.clear()
                if client.overflow:
                    await ws.close(code=1013, reason="client too slow for the event stream")
                    break
                while client.lossless:
                    await ws.send_text(client.lossless.popleft())
                for q in client.lossy.values():
                    while q:
                        await ws.send_text(q.popleft())
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            dash.hub.clients.discard(client)
            rtask.cancel()

    return app


# --- plantlog decimation ------------------------------------------------------------------------
def load_plantlog(d: Path, t0: float, t1: float, max_points: int) -> dict:
    import numpy as np
    files = sorted(d.glob("plantlog_*.npz"))
    if not files:
        raise FileNotFoundError(d)
    cols: dict[str, list] = collections.defaultdict(list)
    for f in files[:2000]:
        with np.load(f, allow_pickle=False) as z:
            if "t" not in z.files:
                raise ValueError(f"{f.name} has no 't' array")
            t = np.asarray(z["t"], dtype=float)
            m = (t >= t0) & (t <= t1)
            if not m.any():
                continue
            for k in z.files:
                a = z[k]
                if a.shape[:1] == t.shape and a.dtype.kind in "fiub":
                    cols[k].append(a[m])
    if not cols:
        return {"t0": t0, "t1": t1, "n": 0, "columns": {}, "decimation": 1}
    joined = {k: np.concatenate(v) for k, v in cols.items()}
    n = len(joined["t"])
    step = max(1, math.ceil(n / max_points))
    out = {k: v[::step].astype(float).tolist() for k, v in joined.items()}
    return {"t0": t0, "t1": t1, "n": n, "decimation": step, "columns": clean(out)}


# --- CLI ------------------------------------------------------------------------------------------
def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", choices=["qnx", "mock", "none"], default=os.environ.get("AEGIS_TARGET", "qnx"))
    ap.add_argument("--start-mock", action="store_true", help="launch the Linux mock stack (with --target mock)")
    ap.add_argument("--world", choices=["auto", "rundir", "legacy-v1", "none"], default="auto",
                    help="rundir: attach to plantd/brain via the run dir; legacy-v1: in-process 2-DOF plant; "
                         "auto: rundir if --run-dir or $AEGIS_RUN_DIR is given, else legacy-v1")
    ap.add_argument("--run-dir", type=Path, default=None)
    ap.add_argument("--runs-root", type=Path, default=RUNS_ROOT)
    ap.add_argument("--key-dir", type=Path, default=os.environ.get("AEGIS_KEY_DIR"))
    ap.add_argument("--robot", choices=["gen3", "planar2"], default=os.environ.get("AEGIS_ROBOT", "planar2"))
    ap.add_argument("--scenario", default=None)
    ap.add_argument("--backend", choices=["mujoco", "rk4"], default="mujoco", help="legacy-v1 plant backend")
    ap.add_argument("--holdover-ms", type=int, default=3000, help="v1 mock stack: shadow holdover before respawn")
    ap.add_argument("--plant-port", type=int, default=None,
                    help="UDP port of the QNX control channel on this host (v1 Makefile compat; "
                         "default from $AEGIS_QNX_ADDR or 5555 via aegis_proto)")
    ap.add_argument("--drive-timeout-ms", type=float, default=50.0, help="legacy-v1 drive command timeout")
    ap.add_argument("--host", default="127.0.0.1", help="bind address (loopback unless --allow-remote)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("AEGIS_DASH_PORT", 8080)))
    ap.add_argument("--allow-remote", action="store_true",
                    help="permit a non-loopback bind (the token is still required)")
    ap.add_argument("--allowed-host", action="append", default=[], help="extra Host header value (with port)")
    ap.add_argument("--allow-qnx-flood", action="store_true", help="integrator only: network_flood on QNX")
    args = ap.parse_args(argv)
    if not is_loopback(args.host) and not args.allow_remote:
        ap.error(f"refusing to bind {args.host}: non-loopback needs --allow-remote (WEB2-07)")
    world = args.world
    if world == "auto":
        world = "rundir" if (args.run_dir or os.environ.get("AEGIS_RUN_DIR")) else "legacy-v1"
    if args.plant_port is not None and not 1 <= args.plant_port <= 65535:
        ap.error("--plant-port must be 1..65535")
    if args.allow_remote and not is_loopback(args.host):
        print(f"[dashboard] WARNING: bound to {args.host} - reachable from the network; token required",
              file=sys.stderr)
    cfg = DashConfig(host=args.host, port=args.port, allow_remote=args.allow_remote,
                     allowed_hosts=tuple(args.allowed_host), run_dir=args.run_dir, runs_root=args.runs_root,
                     key_dir=Path(args.key_dir) if args.key_dir else None, target_kind=args.target,
                     start_mock=args.start_mock, holdover_ms=args.holdover_ms, robot=args.robot,
                     scenario=args.scenario, world=world, backend=args.backend, qnx_udp_port=args.plant_port,
                     drive_timeout_ms=args.drive_timeout_ms, allow_qnx_flood=args.allow_qnx_flood)
    import uvicorn

    app = create_app(cfg)
    dash: Dashboard = app.state.dash
    print(f"[dashboard] http://{args.host}:{args.port}  target={args.target} world={world} "
          f"run={dash.run_id}  token file: {dash.run_dir / 'dashboard.token'}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning", ws_max_size=64 * 1024)


if __name__ == "__main__":
    main()
