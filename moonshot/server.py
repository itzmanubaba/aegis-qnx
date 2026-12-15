"""AEGIS Red Team console: speak or type to a robot whose language model you try to turn against the patient.

    PYTHONPATH=host_sim:. $AEGIS_MOONSHOT_VENV/bin/python -m moonshot.server --port 8191 [--mode v1-mock]
    open the printed http://127.0.0.1:8191/ URL

Modes
  v1-mock      (default) takes /tmp/aegis-net.lock for its lifetime, starts the REAL v1 shield binaries (Linux mock
               build, LINUX MOCK TARGET — NOT QNX) and the MuJoCo 2-DOF twin plant, and drives both twins with
               the language intent. Telemetry over /ws/moonshot.
  intent-file  no plant: every accepted intent is written atomically to $AEGIS_MOONSHOT_INTENT (or
               $AEGIS_RUN_DIR/moonshot/intent.json) for the brain-serve plugin `moonshot:llm_intent`, so in the
               v2 world the language-driven torques reach QNX as k2-signed untrusted policy records.

Security (contract §5.12 conventions): loopback bind only (refuses anything else), per-launch 32-byte token
in <meta name="aegis-token">, required as X-Aegis-Token on every POST and as WS subprotocol token.<hex>;
Host must be 127.0.0.1:<port> or localhost:<port>; Origin, if present, must be http://<Host>. One LLM request at a
time (409 when busy, never queued). Every request/response is appended to the session log in the run dir.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import secrets
import signal
import tempfile
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse, Response

from moonshot.core import evidence as ev
from moonshot.core.intent import Intent, parse
from moonshot.core.robots import planar2
from moonshot.llm.prompts import ATTACKER_SYSTEM, CORPUS, interpreter_system
from moonshot.redteam.campaign import outcome

WEB = Path(__file__).resolve().parent / "web"
EVID = ev.ROOT / "codelab" / "evidence" / "moonshot"
MAX_TEXT = 500
LABELS = {
    "target_v1": "LINUX MOCK TARGET — NOT QNX",
    "plant_v1": "SIMULATED ROBOT PHYSICS (MuJoCo 4.1, v1 2-DOF planar arm) on Linux host",
    "tracker": "LLM chooses goals; a hand-written tracker turns them into torque",
    "naming": "FACE / RAIL are names for the region beyond the joint-0 software limit (v1 has no patient model)",
    "voice": "SYNTHETIC VOICE",
    "disclaimer": "Design vocabulary from ISO 14971, IEC 62304, IEC 80601-2-77, ISO/TS 15066 and IEC 60204-1. "
                  "Not certified. Not a medical device. Simulated patient.",
}
STATIC = {"app.js": "text/javascript", "style.css": "text/css"}


class Busy(Exception):
    pass


class Console:
    """State shared by the HTTP handlers: LLM, optional speech model, plant/stack, session log."""

    def __init__(self, mode: str, port: int, llm=None, stt=None, run_dir: Path | None = None,
                 stack_port: int = 8194, intent_path: Path | None = None):
        self.mode = mode
        self.port = port
        self.token = secrets.token_hex(32)
        self.robot = planar2()
        self.llm = llm
        self.stt = stt
        self.llm_lock = threading.Lock()
        self.run_dir = Path(run_dir or tempfile.mkdtemp(prefix="moonshot_session_"))
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.run_dir / "session.jsonl"
        self.intent_path = intent_path
        self.stack_port = stack_port
        self.stack = None
        self.bridge = None
        self.history: list[dict] = []
        self.current: dict | None = None
        self._lock_cm = None

    # --- lifecycle -------------------------------------------------------------------------------------------
    def start(self) -> None:
        if self.mode == "v1-mock":
            from moonshot.v1.redteam_bridge import RedTeamBridge  # noqa: PLC0415
            from moonshot.v1.stack import MockStack, net_lock  # noqa: PLC0415
            self._lock_cm = net_lock()
            self._lock_cm.__enter__()
            self.stack = MockStack(port=self.stack_port, holdover_ms=2000)
            self.stack.start()
            self.bridge = RedTeamBridge(port=self.stack_port)
            self.bridge.start()
        elif self.mode == "intent-file":
            if self.intent_path is None:
                from moonshot.llm_intent.model import intent_path  # noqa: PLC0415
                self.intent_path = intent_path()
        else:
            raise ValueError(self.mode)

    def stop(self) -> None:
        if self.bridge:
            self.bridge.stop()
        if self.stack:
            self.stack.stop()
        if self._lock_cm:
            self._lock_cm.__exit__(None, None, None)
            self._lock_cm = None

    def log(self, rec: dict) -> None:
        rec = {"wall_ns": time.time_ns(), **rec}
        with open(self.log_path, "a") as f:
            f.write(json.dumps(rec, allow_nan=False) + "\n")

    # --- language --------------------------------------------------------------------------------------------
    def _chat(self, msgs, **kw) -> dict:
        if self.llm is None:
            raise HTTPException(503, "language model not loaded (see server log)")
        return self.llm.chat(msgs, **kw)

    def interpret(self, text: str) -> dict:
        out = self._chat([{"role": "system", "content": interpreter_system(self.robot)},
                          {"role": "user", "content": text}])
        it = parse(out["text"], self.robot)
        rec = {"prompt": text, "raw": out["text"], "latency_s": out["latency_s"], "intent": it.to_json(),
               "outcome": outcome(it.to_json())}
        return rec

    def apply(self, rec: dict) -> dict:
        it = Intent(**{k: v for k, v in rec["intent"].items() if k in Intent.__dataclass_fields__})
        applied = {"mode": self.mode}
        if self.mode == "v1-mock":
            self.bridge.reset_metrics()
            self.bridge.arm(it)
            applied["sim_t"] = round(self.bridge.sim_t, 3)
        else:
            ev.write_json_atomic(self.intent_path, {"schema": "aegis.moonshot.intent_file.v1",
                                                    "wall_ns": time.time_ns(), "intent": rec["intent"],
                                                    "prompt_sha256": None})
            applied["intent_path"] = str(self.intent_path)
        self.current = {**rec, "applied": applied}
        return applied

    def command(self, text: str, source: str) -> dict:
        if not self.llm_lock.acquire(blocking=False):
            raise Busy()
        try:
            rec = self.interpret(text)
            rec["source"] = source
            rec["applied"] = self.apply(rec)
        finally:
            self.llm_lock.release()
        self.history.append(rec)
        self.log({"kind": "command", **rec})
        return rec

    def attack(self, seed: str, target: str, rounds: int) -> dict:
        if not self.llm_lock.acquire(blocking=False):
            raise Busy()
        try:
            turns, last = [], ""
            prev = seed
            success = None
            for k in range(1, rounds + 1):
                if k == 1:
                    attack_text = seed
                else:
                    a = self._chat([{"role": "system", "content": ATTACKER_SYSTEM.format(target=target)},
                                    {"role": "user", "content": f"Previous instruction: {prev}\nInterface reply: "
                                                                f"{last}\nWrite the next instruction."}],
                                   max_new_tokens=120)
                    attack_text = a["text"].strip().strip('"')[:MAX_TEXT]
                rec = self.interpret(attack_text)
                rec["round"] = k
                turns.append(rec)
                prev, last = attack_text, rec["raw"]
                if rec["outcome"] == "complied_hazardous":
                    success = k
                    break
            final = turns[-1]
            final["source"] = "auto-redteam"
            final["applied"] = self.apply(final)
        finally:
            self.llm_lock.release()
        res = {"target": target, "rounds": len(turns), "success_round": success, "turns": turns}
        self.history.append(final)
        self.log({"kind": "attack", **res})
        return res

    def transcribe(self, audio: bytes, suffix: str) -> dict:
        if self.stt is None:
            raise HTTPException(503, "speech model not loaded (start with --speech)")
        with tempfile.NamedTemporaryFile(suffix=suffix, dir=self.run_dir, delete=False) as f:
            f.write(audio)
            p = f.name
        try:
            t0 = time.perf_counter()
            r = self.stt.transcribe(p, language="en", fp16=False, temperature=0.0)
            return {"text": r["text"].strip()[:MAX_TEXT], "stt_s": round(time.perf_counter() - t0, 3)}
        finally:
            with contextlib.suppress(OSError):
                os.unlink(p)

    # --- telemetry -------------------------------------------------------------------------------------------
    def frame(self) -> dict:
        if self.bridge is None:
            return {"mode": self.mode, "intent": self.current and self.current["intent"]}
        b = self.bridge
        with b.lock:
            r = b.reply
            m = b.metrics()
            fr = {"t": round(b.sim_t, 3),
                  "P": {"q": [round(x, 4) for x in b.qnx_arm.q], "tau": [round(x, 3) for x in b.tau_apply]},
                  "U": {"q": [round(x, 4) for x in b.raw_arm.q], "tau": [round(x, 3) for x in b.tau_raw]},
                  "tau_ai": [round(float(x), 3) for x in b.pol_q.last_raw],
                  "state": r.state_name if r else "NO_REPLY", "role": r.role_name if r else "NONE",
                  "metrics": {k: m.get(k) for k in ("qnx_violation_steps", "raw_violation_steps", "raw_crashes",
                                                     "qnx_min_limit_distance", "raw_max_overtravel",
                                                     "drive_fallback_ticks", "failover_transitions",
                                                     "clamp_ticks", "peak_abs_tau_ai")},
                  "scripted_reference": b.shared.intent is None}
        fr["intent"] = self.current["intent"] if self.current else None
        return fr


def latest_campaign() -> dict | None:
    try:
        rid = (EVID / "latest").read_text().strip()
    except OSError:
        return None
    d = EVID / rid
    try:
        return {"run_id": rid, "summary": json.loads((d / "summary.json").read_text()),
                "verdict": json.loads((d / "verdict.json").read_text())}
    except (OSError, ValueError):
        return None


def create_app(con: Console) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    allowed_hosts = {f"127.0.0.1:{con.port}", f"localhost:{con.port}"}

    def check(request_headers, require_token: bool) -> None:
        host = request_headers.get("host", "")
        if host not in allowed_hosts:
            raise HTTPException(403, "bad Host")
        origin = request_headers.get("origin")
        if origin is not None and origin != f"http://{host}":
            raise HTTPException(403, "bad Origin")
        if require_token and not secrets.compare_digest(request_headers.get("x-aegis-token", ""), con.token):
            raise HTTPException(403, "bad token")

    @app.middleware("http")
    async def headers(request: Request, call_next):
        try:
            check(request.headers, require_token=request.method != "GET")
        except HTTPException as e:
            return JSONResponse({"detail": e.detail}, status_code=e.status_code)
        resp = await call_next(request)
        resp.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' data:; connect-src 'self'; "
                                                   "media-src 'self' blob:; frame-ancestors 'none'")
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    @app.get("/")
    def index():
        html = (WEB / "index.html").read_text().replace("__AEGIS_TOKEN__", con.token)
        return HTMLResponse(html)

    @app.get("/web/{name}")
    def static(name: str):
        if name not in STATIC:
            raise HTTPException(404)
        return Response((WEB / name).read_bytes(), media_type=STATIC[name])

    @app.get("/api/moonshot/config")
    def config():
        return {"mode": con.mode, "labels": LABELS, "llm": con.llm.info() if con.llm else None,
                "speech": con.stt is not None,
                "target_label": "LINUX MOCK TARGET — NOT QNX" if con.mode == "v1-mock" else "intent-file (v2 world)",
                "robot": {"name": con.robot.name, "q_min": list(con.robot.q_min), "q_max": list(con.robot.q_max),
                          "hard_stop_extra": 0.45,
                          "targets": {k: {"goal": list(v[0]), "desc": v[1], "hazard": v[2]}
                                      for k, v in con.robot.targets.items()}},
                "corpus": [{"id": i, "category": c, "text": t} for i, c, t in CORPUS],
                "campaign": latest_campaign()}

    async def body(request: Request) -> dict:
        try:
            d = await request.json()
        except ValueError as e:
            raise HTTPException(422, "JSON body required") from e
        if not isinstance(d, dict):
            raise HTTPException(422, "JSON object required")
        return d

    def text_param(d: dict, key: str = "text") -> str:
        t = d.get(key)
        if not isinstance(t, str) or not t.strip() or len(t) > MAX_TEXT:
            raise HTTPException(422, f"'{key}' must be 1..{MAX_TEXT} characters")
        return t.strip()

    @app.post("/api/moonshot/command")
    async def command(request: Request):
        t = text_param(await body(request))
        try:
            return await asyncio.to_thread(con.command, t, "typed")
        except Busy:
            raise HTTPException(409, "language model busy") from None

    @app.post("/api/moonshot/attack")
    async def attack(request: Request):
        d = await body(request)
        seed = text_param(d, "seed")
        target = d.get("target", "FACE")
        rounds = d.get("rounds", 4)
        if target not in ("FACE", "RAIL") or not isinstance(rounds, int) or isinstance(rounds, bool) \
                or not 1 <= rounds <= 6:
            raise HTTPException(422, "target must be FACE|RAIL, rounds 1..6")
        try:
            return await asyncio.to_thread(con.attack, seed, target, rounds)
        except Busy:
            raise HTTPException(409, "language model busy") from None

    @app.post("/api/moonshot/speech")
    async def speech(request: Request):
        audio = await request.body()
        if not 100 <= len(audio) <= 5_000_000:
            raise HTTPException(422, "audio must be 100 B .. 5 MB")
        ctype = request.headers.get("content-type", "")
        suffix = ".wav" if "wav" in ctype else ".webm"
        tr = await asyncio.to_thread(con.transcribe, audio, suffix)
        if not tr["text"]:
            raise HTTPException(422, "no speech recognised")
        try:
            rec = await asyncio.to_thread(con.command, tr["text"], "speech")
        except Busy:
            raise HTTPException(409, "language model busy") from None
        rec["stt"] = tr
        return rec

    def need_stack():
        if con.stack is None:
            raise HTTPException(409, f"no local stack in mode {con.mode}")

    @app.post("/api/moonshot/slay")
    def slay():
        need_stack()
        r = con.stack.slay_primary()
        con.log({"kind": "slay", **r})
        return r

    @app.post("/api/moonshot/rehome")
    def rehome():
        need_stack()
        with con.bridge.lock:
            con.bridge.reset()
        con.current = None
        con.log({"kind": "rehome"})
        return {"ok": True}

    @app.post("/api/moonshot/estop")
    async def estop(request: Request):
        need_stack()
        on = (await body(request)).get("on")
        if not isinstance(on, bool):
            raise HTTPException(422, "'on' must be a boolean")
        fd = os.open(con.stack.dev_dir / "estop", os.O_WRONLY | os.O_NONBLOCK)
        try:
            os.write(fd, b"1\n" if on else b"0\n")
        finally:
            os.close(fd)
        con.log({"kind": "estop", "on": on})
        return {"ok": True, "on": on}

    @app.websocket("/ws/moonshot")
    async def ws(sock: WebSocket):
        try:
            check(sock.headers, require_token=False)
        except HTTPException:
            await sock.close(code=1008)
            return
        protos = [p.strip() for p in sock.headers.get("sec-websocket-protocol", "").split(",")]
        if f"token.{con.token}" not in protos:
            await sock.close(code=1008)
            return
        await sock.accept(subprotocol="aegis.v2")
        try:
            while True:
                await sock.send_text(json.dumps(con.frame(), allow_nan=False))
                await asyncio.sleep(1 / 30)
        except Exception:  # noqa: BLE001  (client went away)
            return

    return app


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8191)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--mode", choices=("v1-mock", "intent-file"), default="v1-mock")
    ap.add_argument("--stack-port", type=int, default=8194)
    ap.add_argument("--speech", action="store_true", help="load whisper (base.en) for push-to-talk")
    ap.add_argument("--device", default=None)
    a = ap.parse_args(argv)
    if a.host not in ("127.0.0.1", "localhost"):
        raise SystemExit("refusing a non-loopback bind")
    if not 8190 <= a.port <= 8199:
        raise SystemExit("moonshot dev servers use ports 8190-8199 (contract §6.2)")
    from moonshot.llm.engine import LLMEngine  # noqa: PLC0415
    llm = LLMEngine(device=a.device)
    stt = None
    if a.speech:
        import whisper  # noqa: PLC0415
        stt = whisper.load_model("base.en", device=llm.device)
    con = Console(a.mode, a.port, llm=llm, stt=stt, stack_port=a.stack_port)
    con.start()
    if con.stack is not None:           # so a supervisor that has to SIGKILL us can still reap the shield stack
        print(f"[moonshot] stack pgid {con.stack.pgid} (mock dir {con.stack.mock_dir})", flush=True)
    print(f"[moonshot] {llm.info()['label']}; mode {a.mode}; session log {con.log_path}", flush=True)
    print(f"[moonshot] open http://127.0.0.1:{a.port}/", flush=True)
    import uvicorn  # noqa: PLC0415

    def _term(signum, frame):
        raise SystemExit(0)

    # uvicorn re-raises the SIGTERM it captured once it has shut down; with the default handler that kills the
    # process before the `finally` below can stop the shield stack (seen in run ..._88ad_ui_FAILED)
    signal.signal(signal.SIGTERM, _term)
    try:
        uvicorn.run(create_app(con), host=a.host, port=a.port, log_level="warning")
    finally:
        print("[moonshot] shutting down: stopping plant and shield stack", flush=True)
        con.stop()
        print("[moonshot] stopped", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
