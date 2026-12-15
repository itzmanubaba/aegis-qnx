"""ui-back live smoke: a real uvicorn dashboard (mock target + legacy-v1 plant) on 127.0.0.1:8137."""
import asyncio, json, os, signal, subprocess, sys, time, urllib.request, urllib.error
from pathlib import Path
import websockets
HS = Path(sys.argv[1]); RUN = Path(sys.argv[2]); KEYS = Path(sys.argv[3]); PORT = 8137
B = f"http://127.0.0.1:{PORT}"
def req(path, method="GET", headers=None, body=None):
    r = urllib.request.Request(B + path, method=method, headers=headers or {}, data=body)
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, resp.read().decode(), dict(resp.headers), (time.perf_counter() - t0) * 1e3
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(), dict(e.headers), (time.perf_counter() - t0) * 1e3
env = dict(os.environ, AEGIS_KEY_DIR=str(KEYS))
srv = subprocess.Popen([str(HS / ".venv/bin/python"), str(HS / "dashboard_server.py"), "--target", "mock", "--start-mock",
                        "--world", "legacy-v1", "--port", str(PORT), "--run-dir", str(RUN), "--key-dir", str(KEYS)],
                       env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
out = {}
try:
    for _ in range(100):
        try:
            if req("/api/config")[0] == 200: break
        except Exception: pass
        time.sleep(0.2)
    tok = (RUN / "dashboard.token").read_text().strip()
    T = {"X-Aegis-Token": tok, "Content-Type": "application/json"}
    st, body, hd, _ = req("/")
    out["index"] = {"status": st, "token_meta": f'content="{tok}"' in body, "csp": hd.get("content-security-policy")}
    cfg = json.loads(req("/api/config")[1])
    out["config"] = {k: cfg[k] for k in ("target", "robot", "world", "labels", "estop", "features")}
    out["rebinding_host"] = req("/api/config", headers={"Host": f"evil.example:{PORT}"})[0]
    out["foreign_origin_post"] = req("/api/target/respawn", "POST", {**T, "Origin": "http://evil.example"})[0]
    out["no_token_post"] = req("/api/estop", "POST")[0]
    out["nan_duration"] = req("/api/fault/rogue?duration=nan", "POST", T)[0]
    out["docs"] = req("/docs")[0]
    time.sleep(1.5)
    st0 = json.loads(req("/api/target/status")[1])
    out["status_before"] = {k: st0["status"].get(k) for k in ("state", "active_role", "primary_pid")} | {"error": st0["error"], "age_ms": st0["age_ms"]}
    s, b, _, ms = req("/api/fault/rogue_torque", "POST", T, json.dumps({"duration_s": 1.0, "direction": "toward_limit"}).encode())
    out["rogue"] = {"status": s, "ms": round(ms, 1), "body": json.loads(b)}
    time.sleep(1.5)
    s, b, _, ms = req("/api/target/slay", "POST", T)
    out["slay"] = {"status": s, "ms": round(ms, 1), "body": json.loads(b)}
    time.sleep(1.0)
    st1 = json.loads(req("/api/target/status")[1])
    out["status_after_slay"] = {k: st1["status"].get(k) for k in ("state", "active_role", "primary_pid")}
    s, b, _, ms = req("/api/estop", "POST", T)
    out["estop"] = {"status": s, "client_ms": round(ms, 1), "body": json.loads(b)}
    time.sleep(0.6)
    st2 = json.loads(req("/api/target/status")[1])
    out["status_after_estop"] = {k: st2["status"].get(k) for k in ("state", "estop")}
    out["pidin"] = json.loads(req("/api/target/pidin")[1])["source"]
    async def ws_probe():
        res = {}
        try:
            async with websockets.connect(f"ws://127.0.0.1:{PORT}/ws", subprotocols=["aegis.v2"]) as w:
                await w.recv()
        except Exception as e:
            res["no_token"] = type(e).__name__ + ":" + str(getattr(getattr(e, "rcvd", None), "code", ""))
        async with websockets.connect(f"ws://127.0.0.1:{PORT}/ws", subprotocols=["aegis.v2", f"token.{tok}"]) as w:
            hello = json.loads(await w.recv())
            res["hello"] = {k: hello[k] for k in ("type", "target", "run_id")}
            counts = {}
            t0 = time.time()
            while time.time() - t0 < 3:
                m = json.loads(await w.recv()); counts[m["type"]] = counts.get(m["type"], 0) + 1
            res["frames_3s"] = counts
        return res
    out["ws"] = asyncio.run(ws_probe())
    ev = json.loads(req("/api/events?since=0")[1])
    out["events_tail"] = [(e["source"], e["kind"], e["severity"], str(e["detail"].get("msg", ""))[:90]) for e in ev][-14:]
    slog = json.loads(req("/api/target/slog?since=0")[1])
    out["slog_lines"] = len(slog["lines"]); out["slog_sample"] = [l["line"] for l in slog["lines"]][-4:]
finally:
    os.killpg(srv.pid, signal.SIGTERM)
    try: srv.wait(10)
    except subprocess.TimeoutExpired: os.killpg(srv.pid, signal.SIGKILL)
    out["server_rc"] = srv.returncode
    out["server_log_tail"] = srv.stdout.read().splitlines()[-8:]
print(json.dumps(out, indent=1))
