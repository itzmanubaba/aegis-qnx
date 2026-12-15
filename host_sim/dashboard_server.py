#!/usr/bin/env python3
"""
AEGIS-QNX Mission Control: unified async FastAPI + WebSocket app.

One process runs
  * the 500 Hz physics plant + AI policy + fault injector (bridge.PlantBridge, own thread),
  * a target poller (cat /dev/aegis/status every 0.5 s -> audit/slog2 events),
  * the web UI (static/index.html) with a 30 Hz WebSocket telemetry stream,
  * REST endpoints for the demo buttons (faults on the host, slay/chaos/estop on the target).

Run against the QNX 8.0 QEMU guest:
    python3 host_sim/dashboard_server.py --target qnx
Run against the Linux mock target (test only, no QNX SDP needed):
    python3 host_sim/dashboard_server.py --target mock --start-mock
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse  # noqa: E402

import aegis_params as P  # noqa: E402
from aegis_proto import CTRL_PORT  # noqa: E402
from bridge import PlantBridge  # noqa: E402
from target import BaseTarget, MockLocalTarget, TargetError, make_target  # noqa: E402

STATIC = Path(__file__).resolve().parent / "static"
SLOW_ACTION_S = 1.0          # target actions slower than this get a "reached the target" feed entry
STATUS_KEYS = ("platform", "state", "active_role", "ticks", "estop", "clamp_events", "clamp_ticks",
               "watchdog_events", "estop_events", "failover_count", "crc_rejects", "limit_violations",
               "primary_pid", "primary_alive", "shadow_pid", "shadow_alive", "shadow_active",
               "lockstep_checks", "lockstep_mismatch", "respawn_count")


class AppState:
    def __init__(self, target_kind: str, backend: str, start_mock: bool, holdover_ms: int,
                 host: str, port: int, drive_timeout_ms: float = 50.0) -> None:
        self.target_kind = target_kind
        self.target: BaseTarget | None = None
        if target_kind != "none":
            self.target = make_target(target_kind, holdover_ms=holdover_ms)
        self.start_mock = start_mock and isinstance(self.target, MockLocalTarget)
        if port is None:
            port = self.target.udp_port if self.target else CTRL_PORT
        self.bridge = PlantBridge(host, port, backend=backend, drive_timeout_s=drive_timeout_ms / 1000.0)
        self.target_status: dict = {}
        self.target_error: str | None = None
        self.last_audit_id = 0
        self.last_audit_resmgr_pid = None
        self._stop = threading.Event()
        self._poller: threading.Thread | None = None
        self.action_lock = threading.Lock()
        self._audit_primed = False

    def start(self) -> None:
        if self.start_mock:
            self.target.start_stack()
        if self.target:
            try:
                self.target.warmup()
            except TargetError as exc:
                self.target_error = str(exc)[:200]
        self.bridge.start()
        if self.target:
            self._poller = threading.Thread(target=self._poll, name="target-poller", daemon=True)
            self._poller.start()

    def stop(self) -> None:
        self._stop.set()
        self.bridge.stop()
        if self.start_mock and self.target:
            self.target.close()

    def _poll(self) -> None:
        while not self._stop.is_set():
            try:
                st = self.target.status()
                self.target_error = None
                self._ingest_audit(st)
                self.target_status = {k: st.get(k) for k in STATUS_KEYS}
            except (TargetError, OSError, ValueError) as exc:
                self.target_error = str(exc)[:200]
            self._stop.wait(0.5)

    def _ingest_audit(self, st: dict) -> None:
        """Mirror the resmgr's audit ring (same text it writes to slog2) into the event feed."""
        events = st.get("events") or []
        if not events:
            return
        if events[-1]["id"] < self.last_audit_id:     # resmgr restarted: ring ids restarted
            self.last_audit_id = 0
        # The first ring we read holds entries the target logged before this dashboard
        # connected (e.g. a previous verify run). They carry no sim time of this session.
        prior = not self._audit_primed
        self._audit_primed = True
        for e in events:
            if e["id"] > self.last_audit_id:
                self.last_audit_id = e["id"]
                self.bridge.add_event("slog2", e.get("sev", "INFO"), e.get("msg", ""), prior=prior)

    def telemetry(self) -> dict:
        snap = self.bridge.snapshot()
        snap["target"] = {
            "kind": self.target_kind,
            "label": self.target.label if self.target else "none (plant only)",
            "status": self.target_status,
            "error": self.target_error,
            "chaos_on": bool(self.target and self.target.chaos_on),
            "estop_on": bool(self.target_status.get("estop")) if self.target_status else False,
        }
        return snap


def create_app(state: AppState) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        await asyncio.to_thread(state.start)
        try:
            yield
        finally:
            await asyncio.to_thread(state.stop)

    app = FastAPI(title="AEGIS-QNX Mission Control", lifespan=lifespan)
    app.state.aegis = state

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.get("/api/config")
    async def config() -> dict:
        return {
            "target": state.target.info() if state.target else {"kind": "none", "label": "none (plant only)"},
            "backend": state.bridge.backend_name,
            "limits": {"q_min": P.Q_MIN, "q_max": P.Q_MAX, "delta": P.DELTA, "tau_max": P.TAU_MAX},
        }

    @app.get("/api/state")
    async def api_state() -> dict:
        return state.telemetry()

    @app.get("/api/events")
    async def api_events(since: int = 0) -> list:
        return state.bridge.events_since(since)

    # ---- host-side fault injection --------------------------------------------------------
    @app.post("/api/fault/rogue")
    async def fault_rogue(duration: float = 1.5) -> dict:
        state.bridge.inject_rogue(max(0.1, min(duration, 10.0)))
        return {"ok": True, "action": "rogue", "duration": duration}

    @app.post("/api/fault/freeze")
    async def fault_freeze(duration: float = 0.25) -> dict:
        state.bridge.inject_freeze(max(0.05, min(duration, 5.0)))
        return {"ok": True, "action": "freeze", "duration": duration}

    @app.post("/api/fault/corrupt")
    async def fault_corrupt(count: int = 5) -> dict:
        state.bridge.inject_corrupt(max(1, min(count, 100)))
        return {"ok": True, "action": "corrupt", "count": count}

    @app.post("/api/sim/reset")
    async def sim_reset() -> dict:
        state.bridge.reset()
        state.bridge.add_event("host", "INFO", "simulation reset (both arms re-homed, metrics cleared)")
        return {"ok": True}

    # ---- target actions (SSH to QNX, or local mock) ----------------------------------------
    async def target_action(name: str, fn, *args) -> dict:
        if state.target is None:
            raise HTTPException(409, "no target configured (start with --target qnx|mock)")

        def run():
            with state.action_lock:
                return fn(*args)

        chaos_was_on = bool(state.target.chaos_on)
        t0 = time.monotonic()
        try:
            out = await asyncio.to_thread(run)
        except TargetError as exc:
            state.bridge.add_event("target", "ERROR", f"{name} failed: {exc}")
            return JSONResponse({"ok": False, "action": name, "error": str(exc)}, status_code=502)
        dt = time.monotonic() - t0
        if dt >= SLOW_ACTION_S:
            # The operator line is stamped when the button is pressed; say when the command
            # actually reached the target, or the feed suggests a slow failover instead of a
            # slow SSH session (e.g. sshd starved by the chaos_hog storm).
            why = " (chaos_hog storm running on the target)" if chaos_was_on else ""
            state.bridge.add_event("target", "NOTICE",
                                   f"{name}: command reached the target after a {dt:.1f} s round trip{why}")
        return {"ok": True, "action": name, "output": out, "elapsed_s": round(dt, 3)}

    @app.post("/api/target/slay")
    async def target_slay() -> dict:
        state.bridge.add_event("target", "CRITICAL", "operator: slay -9 safety_supervisor")
        return await target_action("slay", state.target.slay_primary if state.target else None)

    @app.post("/api/target/chaos")
    async def target_chaos(on: bool | None = None) -> dict:
        want = (not state.target.chaos_on) if (state.target and on is None) else bool(on)
        state.bridge.add_event("target", "WARNING", f"operator: chaos_hog CPU storm {'ON' if want else 'OFF'}")
        # A UI storm self-terminates after 20 s: on an emulated guest an equal-priority storm
        # can starve the ssh session needed to stop it.
        return await target_action("chaos", state.target.set_chaos if state.target else None, want,
                                   20.0 if want else None)

    @app.post("/api/target/estop")
    async def target_estop(on: bool | None = None) -> dict:
        cur = bool(state.target_status.get("estop")) if state.target_status else False
        want = (not cur) if on is None else bool(on)
        state.bridge.add_event("target", "WARNING", f"operator: /dev/aegis/estop <- {1 if want else 0}")
        res = await target_action("estop", state.target.set_estop if state.target else None, want)
        if isinstance(res, dict) and res.get("ok"):
            state.target_status["estop"] = 1 if want else 0     # optimistic until next poll
        return res

    @app.post("/api/target/respawn")
    async def target_respawn() -> dict:
        state.bridge.add_event("target", "NOTICE", "operator: RESPAWN -> /dev/aegis/cmd")
        return await target_action("respawn", state.target.command if state.target else None, "RESPAWN")

    @app.post("/api/target/reset_counters")
    async def target_reset_counters() -> dict:
        state.bridge.add_event("target", "NOTICE", "operator: RESET_COUNTERS -> /dev/aegis/cmd")
        state.bridge.reset_metrics()
        return await target_action("reset_counters", state.target.command if state.target else None,
                                   "RESET_COUNTERS")

    @app.get("/api/target/slog")
    async def target_slog(lines: int = 40) -> dict:
        if state.target is None:
            raise HTTPException(409, "no target configured")
        try:
            return {"lines": await asyncio.to_thread(state.target.slog, max(1, min(lines, 200)))}
        except TargetError as exc:
            raise HTTPException(502, str(exc)) from exc

    # ---- live telemetry ---------------------------------------------------------------------
    @app.websocket("/ws/telemetry")
    async def telemetry_ws(ws: WebSocket) -> None:
        await ws.accept()
        last_event = 0
        try:
            while True:
                msg = state.telemetry()
                ev = state.bridge.events_since(last_event)
                if ev:
                    last_event = ev[-1]["id"]
                msg["events"] = ev
                msg["type"] = "telemetry"
                await ws.send_json(msg)
                await asyncio.sleep(1 / 30)
        except (WebSocketDisconnect, RuntimeError):
            return

    return app


def build_from_env() -> FastAPI:
    """`uvicorn dashboard_server:app` entry point (configured via AEGIS_* env vars)."""
    return create_app(AppState(
        target_kind=os.environ.get("AEGIS_TARGET", "none"),
        backend=os.environ.get("AEGIS_BACKEND", "mujoco"),
        start_mock=os.environ.get("AEGIS_START_MOCK", "0") == "1",
        holdover_ms=int(os.environ.get("AEGIS_HOLDOVER_MS", "3000")),
        host=os.environ.get("AEGIS_PLANT_HOST", "127.0.0.1"),
        port=int(os.environ.get("AEGIS_PLANT_PORT", CTRL_PORT)),
    ))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", choices=["qnx", "mock", "none"], default="qnx")
    ap.add_argument("--start-mock", action="store_true", help="launch the Linux mock stack (with --target mock)")
    ap.add_argument("--backend", choices=["mujoco", "rk4"], default="mujoco")
    ap.add_argument("--holdover-ms", type=int, default=3000, help="mock stack: shadow holdover before respawn")
    ap.add_argument("--plant-host", default="127.0.0.1", help="QNX control endpoint (QEMU hostfwd)")
    ap.add_argument("--plant-port", type=int, default=None,
                    help="target UDP port (default 5555, or the mock stack's private port)")
    ap.add_argument("--drive-timeout-ms", type=float, default=50.0,
                    help="simulated drive command timeout (raise for TCG-emulated targets)")
    ap.add_argument("--host", default="127.0.0.1", help="dashboard bind address")
    ap.add_argument("--port", type=int, default=8080)
    args = ap.parse_args()

    import uvicorn

    app = create_app(AppState(args.target, args.backend, args.start_mock, args.holdover_ms,
                              args.plant_host, args.plant_port, args.drive_timeout_ms))
    print(f"[dashboard] http://{args.host}:{args.port}  target={args.target} backend={args.backend}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
