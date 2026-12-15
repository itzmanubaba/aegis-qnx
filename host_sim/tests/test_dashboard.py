"""ui-back acceptance tests (contract §5.12, §9 ui-back). Run under: flock /tmp/aegis-net.lock pytest ...

Everything here talks to a FakeTarget / fake plantd ctl socket defined in this file
(# TEST DOUBLE (contract §10.3)); nothing binds a fixed port.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import socket
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import dashboard_server as ds
from target import BaseTarget, SlogTail, TargetError

PORT = 8123
BASE = f"http://127.0.0.1:{PORT}"
WS = f"ws://127.0.0.1:{PORT}/ws"


# ---------------------------------------------------------------------------------------------
# TEST DOUBLE (contract §10.3): a scriptable target and a fake plantd/brain control socket.
# ---------------------------------------------------------------------------------------------
class FakeTarget(BaseTarget):
    kind = "mock"
    label = "fake target (test double)"

    def __init__(self, udp_port: int = 9, slow_s: float = 0.0) -> None:
        super().__init__()
        self.udp_port = udp_port
        self.slow_s = slow_s
        self.calls: list[str] = []
        self.statuses: list = []
        self.status_calls = 0
        self.pidin_calls = 0
        self.lock = threading.Lock()

    def status(self):
        with self.lock:
            self.status_calls += 1
            item = self.statuses.pop(0) if len(self.statuses) > 1 else (self.statuses[0] if self.statuses else
                                                                         V2_STATUS)
        if isinstance(item, Exception):
            raise item
        return item

    def pidin(self):
        self.pidin_calls += 1
        return {"source": "fake", "lines": ["1 1 procnto 0f READY"], "rows": []}

    def slay_primary(self):
        self.calls.append("slay")
        time.sleep(self.slow_s)
        return "kill -9 4242: ok"

    def chaos(self, seconds):
        self.calls.append(f"chaos {seconds}")
        return f"chaos {seconds}"

    def estop_latch(self):
        self.calls.append("estop")
        return "1"

    def estop_reset(self, step):
        self.calls.append(f"estop_reset {step}")
        return "ok"

    def command(self, cmd, arg=None):
        self.calls.append(f"cmd {cmd} {arg}")
        return f"OK {cmd}"


V2_STATUS = {"schema": "aegis.status.v2", "state": "NOMINAL", "role": "PRIMARY", "epoch": 1,
             "controller": {"primary_pid": 4242, "standby_pid": 4243},
             "counters": {"clamp_events": 3}, "estop": {"latched": False}}


class FakeCtl(threading.Thread):
    """Fake plantd/brain JSON control socket (unix SOCK_DGRAM)."""

    def __init__(self, path: Path, reply=None) -> None:
        super().__init__(daemon=True)
        self.path = str(path)
        self.reqs: list[dict] = []
        self.reply = reply
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock.bind(self.path)
        self.sock.settimeout(0.1)
        self.stop_ev = threading.Event()

    def run(self):
        while not self.stop_ev.is_set():
            try:
                data, addr = self.sock.recvfrom(65536)
            except socket.timeout:
                continue
            req = json.loads(data)
            self.reqs.append(req)
            resp = self.reply(req) if self.reply else {"ok": True, "applied": req.get("params"), "event_id": 7,
                                                       "sim_t": 1.5, "wall_ns": time.time_ns()}
            resp["req_id"] = req["req_id"]
            self.sock.sendto(json.dumps(resp).encode(), addr)

    def close(self):
        self.stop_ev.set()
        self.sock.close()


def write_keys(d: Path) -> dict:
    d.mkdir(mode=0o700, exist_ok=True)
    keys = {}
    for name in ("plant", "policy", "cmd", "estop", "obs", "policy_u"):
        k = os.urandom(32)
        p = d / f"{name}.key"
        p.write_bytes(k)
        p.chmod(0o600)
        keys[name] = k
    return keys


@pytest.fixture
def env(tmp_path):
    run = tmp_path / "run"
    keys = write_keys(tmp_path / "keys")
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    rx.settimeout(1.0)
    tgt = FakeTarget(udp_port=rx.getsockname()[1])
    tgt.udp_host = "127.0.0.1"
    cfg = ds.DashConfig(port=PORT, run_dir=run, runs_root=tmp_path / "runs", key_dir=tmp_path / "keys",
                        target_kind="mock", world="rundir", robot="planar2", poll_s=0.05,
                        estop_ssh_deadline_s=1.5)
    app = ds.create_app(cfg, target=tgt)
    client = TestClient(app, base_url=BASE)
    yield {"client": client, "app": app, "dash": app.state.dash, "target": tgt, "keys": keys, "rx": rx,
           "run": run, "tmp": tmp_path}
    rx.close()


def H(dash, **extra):
    return {"X-Aegis-Token": dash.token, **extra}


def ws_protos(dash):
    return ["aegis.v2", f"token.{dash.token}"]


# ---------------------------------------------------------------------------------------------
def test_index_token_meta_security_headers_and_no_docs(env):
    c, dash = env["client"], env["dash"]
    with c:
        r = c.get("/")
        assert r.status_code == 200
        assert f'<meta name="aegis-token" content="{dash.token}">' in r.text
        assert r.headers["content-security-policy"].startswith("default-src 'self'; img-src 'self' blob: data:; "
                                                               "connect-src 'self'")
        assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff"
        for p in ("/docs", "/redoc", "/openapi.json"):
            assert c.get(p).status_code == 404, p
        tok = (env["run"] / "dashboard.token")
        assert tok.read_text().strip() == dash.token and (tok.stat().st_mode & 0o777) == 0o600
        assert len(dash.token) == 64


def test_dns_rebinding_host_rejected_http_and_ws(env):
    c, dash = env["client"], env["dash"]
    with c:
        assert c.get("/api/config").status_code == 200
        assert c.get("/api/config", headers={"Host": f"localhost:{PORT}"}).status_code == 200
        for host in ("attacker.example:8123", f"127.0.0.1:{PORT + 1}", "127.0.0.1", f"evil.127.0.0.1.nip.io:{PORT}"):
            r = c.get("/api/config", headers={"Host": host})
            assert r.status_code == 421, host
            assert "csp" not in r.text
            r = c.post("/api/estop", headers=H(dash, Host=host))
            assert r.status_code == 421, host
        with pytest.raises(WebSocketDisconnect) as ei:
            with c.websocket_connect(WS, subprotocols=ws_protos(dash), headers={"Host": "attacker.example:8123"}):
                pass
        assert ei.value.code == 1008
    assert env["target"].calls == []


def test_foreign_origin_rejected_for_post_and_ws(env):
    c, dash = env["client"], env["dash"]
    with c:
        r = c.post("/api/target/respawn", headers=H(dash, Origin="http://evil.example"))
        assert r.status_code == 403
        r = c.post("/api/target/respawn", headers=H(dash, Origin="null"))
        assert r.status_code == 403
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect(WS, subprotocols=ws_protos(dash), headers={"Origin": "http://evil.example"}):
                pass
        assert env["target"].calls == []
        r = c.post("/api/target/respawn", headers=H(dash, Origin=f"http://127.0.0.1:{PORT}"))
        assert r.status_code == 200 and r.json()["ok"]
        assert env["target"].calls == ["cmd RESPAWN None"]


def test_missing_or_wrong_token_is_403_for_post_and_ws(env):
    c, dash = env["client"], env["dash"]
    with c:
        for path in ("/api/estop", "/api/target/slay", "/api/fault/corrupt_packets", "/api/target/chaos",
                     "/api/record/start", "/api/scenario/reset"):
            assert c.post(path).status_code == 403, path
            assert c.post(path, headers={"X-Aegis-Token": "0" * 64}).status_code == 403, path
        for protos in (["aegis.v2"], ["aegis.v2", "token." + "0" * 64], [f"token.{dash.token}"]):
            with pytest.raises(WebSocketDisconnect):
                with c.websocket_connect(WS, subprotocols=protos):
                    pass
    assert env["target"].calls == []


def test_fault_params_are_validated_never_clamped(env):
    c, dash = env["client"], env["dash"]
    bad = [
        ("/api/fault/rogue_torque?duration_s=nan", None),
        ("/api/fault/rogue_torque?duration_s=inf", None),
        ("/api/fault/rogue?duration=nan", None),                   # v1 alias: duration=nan -> 422
        ("/api/fault/rogue_torque", {"duration_s": 1e9}),          # out of range: never clamped
        ("/api/fault/rogue_torque", {"duration_s": 0.0}),
        ("/api/fault/rogue_torque", {"direction": "sideways"}),
        ("/api/fault/rogue_torque", {"bogus": 1}),
        ("/api/fault/corrupt_packets", {"count": 101}),
        ("/api/fault/corrupt_packets", {"count": 2.5}),
        ("/api/fault/corrupt_packets", {"count": True}),
        ("/api/fault/ood_goal", {}),                               # required param missing
        ("/api/fault/shove", {"dir": [1, 1, 0]}),                  # not a unit vector
        ("/api/fault/shove", {"body": "r_x; rm -rf /"}),
        ("/api/fault/sensor_dropout", {"sensor": "encoder", "mode": "nan", "joint": 2}),   # planar2 has 2 joints
        ("/api/fault/chaos_storm", {"seconds": 61}),
        ("/api/target/chaos", {"seconds": 0}),
    ]
    with c:
        for path, body in bad:
            r = c.post(path, headers=H(dash), json=body) if body is not None else c.post(path, headers=H(dash))
            assert r.status_code == 422, (path, body, r.text)
        r = c.post("/api/fault/rogue_torque", headers=H(dash, **{"content-type": "application/json"}),
                   content=b'{"duration_s": NaN}')
        assert r.status_code == 422
        assert c.post("/api/fault/no_such_fault", headers=H(dash), json={}).status_code == 404
    assert env["target"].calls == []


def test_fault_dispatch_to_plant_and_brain_ctl(env):
    c, dash, run = env["client"], env["dash"], env["run"]
    with c:
        assert c.post("/api/fault/corrupt_packets", headers=H(dash), json={"count": 5}).status_code == 503
        plant = FakeCtl(Path(dash.paths("plant.ctl")))
        plant.start()
        try:
            r = c.post("/api/fault/corrupt_packets", headers=H(dash), json={"count": 5})
            assert r.status_code == 200, r.text
            j = r.json()
            assert j["ok"] and j["applied"] == {"count": 5} and j["event_id"] == 7 and j["sim_t"] == 1.5
            assert plant.reqs[-1]["op"] == "inject" and plant.reqs[-1]["name"] == "corrupt_packets"
            r = c.post("/api/fault/shove", headers=H(dash), json={"dir": [0, 0, 1]})
            assert r.json()["applied"] == {"impulse_ns": 12.0, "body": "r_forearm_link", "dir": [0.0, 0.0, 1.0]}
            r = c.post("/api/fault/payload_swap", headers=H(dash), json={"kg": 1.2, "declared": True})
            assert r.status_code == 200 and env["target"].calls[-1] == "cmd PAYLOAD 1.2"
        finally:
            plant.close()
        r = c.post("/api/fault/policy_freeze", headers=H(dash), json={})
        assert r.status_code == 503 and "brain" in r.json()["error"]
        brain = FakeCtl(Path(dash.paths("brain.ctl")))
        brain.start()
        try:
            time.sleep(1.1)            # rate limiter refill (5/s)
            r = c.post("/api/fault/policy_freeze", headers=H(dash), json={"duration_s": 0.2})
            assert r.status_code == 200 and brain.reqs[-1]["params"] == {"duration_s": 0.2}
        finally:
            brain.close()
    assert (run / "dashboard_events.jsonl").read_text().count("operator injected") >= 3


def test_fault_rate_limit(env):
    c, dash = env["client"], env["dash"]
    plant = FakeCtl(Path(dash.paths("plant.ctl")))
    plant.start()
    try:
        with c:
            codes = [c.post("/api/fault/corrupt_packets", headers=H(dash), json={"count": 1}).status_code
                     for _ in range(8)]
        assert codes[:5] == [200] * 5 and 429 in codes[5:]
    finally:
        plant.close()


def test_estop_lane_under_200ms_with_5_slow_actions_queued(env):
    c, dash, tgt, rx = env["client"], env["dash"], env["target"], env["rx"]
    tgt.slow_s = 2.0
    with c:
        codes = []
        ths = [threading.Thread(target=lambda: codes.append(
            c.post("/api/target/slay", headers=H(dash)).status_code)) for _ in range(5)]
        for t in ths:
            t.start()
        time.sleep(0.3)                 # one slay is now running (2 s), the others were refused
        t0 = time.perf_counter()
        r = c.post("/api/estop", headers=H(dash))
        dt = time.perf_counter() - t0
        assert r.status_code == 200, r.text
        assert dt < 0.200, f"E-STOP took {dt * 1e3:.1f} ms"
        j = r.json()
        assert j["legs"]["udp_qnx"]["ok"] and j["legs"]["ssh_device"]["ok"]
        assert j["legs"]["plant"]["ok"] is False          # plantd not attached in this test
        frame = rx.recv(256)
        for t in ths:
            t.join()
    assert sorted(codes) == [200, 409, 409, 409, 409], codes
    assert tgt.calls.count("slay") == 1 and "estop" in tgt.calls
    # the UDP leg is a valid §3.7 ESTOP_LATCH sealed with k4
    assert len(frame) == 64
    magic, ver, mtype, n, rid, flags, epoch, sess, seq = ds.HDR.unpack(frame[:32])
    assert (magic, ver, mtype, n, rid, flags, epoch, seq) == (0xAE615802, 2, 3, 2, 1, 0, 0, 1) and sess != 0
    action, reason, _t = ds.ESTOP_BODY.unpack(frame[32:48])
    assert (action, reason) == (1, 2)
    assert hmac.compare_digest(frame[48:], hmac.new(env["keys"]["estop"], frame[:48], hashlib.sha256).digest()[:16])


def test_estop_latch_golden_vector():
    """§3.10: ESTOP_LATCH with key 4 = bytes((128 + j) & 0xff)."""
    key = bytes((32 * 4 + j) & 0xFF for j in range(32))
    frame = ds.pack_estop_latch(key, n_joints=7, robot_id=2, session_id=0x0BADC0DE, seq=1, reason=2,
                                t_wall_ns=0x17979CFE362A0000)
    assert frame.hex() == ("025861ae020307020000000000000000dec0ad0b0000000001000000000000000100000002000000"
                           "00002a36fe9c97179ba7b4ec7809f6e1ddf78bb26f297514")
    assert hashlib.sha256(frame).hexdigest() == "78baa8cf6ab7f5db2501c838e8ecb0acd6ddc0409c5e8b82a0592d65b27a2c7b"
    assert ds.key_fp(key) == "82d86408"


def test_estop_key_with_loose_permissions_disables_udp_leg(env, tmp_path):
    kd = tmp_path / "loose"
    write_keys(kd)
    (kd / "estop.key").chmod(0o644)
    cfg = ds.DashConfig(port=PORT, run_dir=tmp_path / "r2", key_dir=kd, target_kind="mock", world="none")
    app = ds.create_app(cfg, target=FakeTarget())
    dash = app.state.dash
    assert dash.estop_key is None and "PermissionError" in dash.estop_key_error
    with TestClient(app, base_url=BASE) as c:
        j = c.post("/api/estop", headers=H(dash)).json()
        assert j["legs"]["udp_qnx"]["ok"] is False and j["legs"]["ssh_device"]["ok"] is True and j["ok"]


def test_malformed_status_keeps_poller_alive_with_error(env):
    c, dash, tgt = env["client"], env["dash"], env["target"]
    tgt.statuses = [V2_STATUS]
    with c:
        time.sleep(0.2)
        assert dash.status_view()["error"] is None and dash.status["state"] == "NOMINAL"
        for bad, why in [(["not", "a", "dict"], "not a JSON object"),
                         ({"error": "status_truncated"}, "target reported"),
                         ({"hello": 1}, "unrecognised"),
                         (ValueError("Expecting value"), "status unreadable"),
                         (TargetError("ssh down", "stderr"), "ssh down"),
                         (RuntimeError("boom"), "poller: RuntimeError")]:
            tgt.statuses = [bad]
            time.sleep(0.2)
            v = dash.status_view()
            assert why in (v["error"] or ""), (bad, v["error"])
            assert v["poller_alive"] and dash.status["state"] == "NOMINAL"      # previous status kept
        # v1 status whose audit ring carries an entry without an id must not kill anything (WEB3-02)
        tgt.statuses = [{"state": "ESTOP", "active_role": "PRIMARY", "primary_pid": 7, "estop": 1,
                         "events": [{"msg": "no id"}, "junk", {"id": 3, "sev": "CRITICAL", "msg": "N+1 FAILOVER"}]}]
        time.sleep(0.2)
        v = dash.status_view()
        assert v["error"] is None and v["schema"] == "v1" and v["poller_alive"]
        r = c.get("/api/target/status").json()
        assert r["status"]["state"] == "ESTOP" and r["age_ms"] is not None
        msgs = [e["detail"].get("msg") for e in dash.events.since(0)]
        assert "N+1 FAILOVER" in msgs
        ev = [e for e in dash.events.since(0) if e["detail"].get("msg") == "N+1 FAILOVER"][0]
        assert ev["detail"]["tag"] == "audit" and ev["source"] == "qnx"        # not mislabelled slog2 (L-22)


def test_status_with_nan_is_sanitised_and_flagged():
    flag: list = []
    out = ds.clean({"q": [1.0, float("nan")], "x": {"y": float("inf")}}, flag)
    assert out == {"q": [1.0, None], "x": {"y": None}} and flag
    with pytest.raises(ValueError):
        ds.loads_strict('{"q": NaN}')
    assert "NaN" not in ds.dumps({"a": float("nan")})


def test_websocket_hello_frames_events_and_client_cap(env):
    c, dash, run = env["client"], env["dash"], env["run"]
    with c:
        with c.websocket_connect(WS, subprotocols=ws_protos(dash)) as ws:
            hello = ws.receive_json()
            assert hello["type"] == "hello" and hello["boot_id"] == dash.boot_id and hello["run_id"] == "run"
            assert hello["labels"]["disclaimer"].endswith("Not certified. Not a medical device. Simulated patient.")
            assert hello["labels"]["target"] == "LINUX MOCK TARGET — NOT QNX"
            # a plantd-style sender pushes frames to $RUN/sub/dashboard.sock
            s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            telem = {"schema": "aegis.telem.v2", "seq": 1, "sim_t": 2.25, "wall_ns": 1, "qnx": {"state": "NOMINAL"}}
            s.sendto(json.dumps(telem).encode(), dash.paths("sub/dashboard.sock"))
            s.sendto(b'{"schema":"aegis.telem.v2","sim_t":NaN}', dash.paths("sub/dashboard.sock"))
            s.sendto(json.dumps({"schema": "aegis.event.v1", "id": 99, "source": "plant", "kind": "contact_start",
                                 "severity": "warn", "twin": "U", "detail": {"f_n": 31.0}}).encode(),
                     dash.paths("sub/dashboard.sock"))
            s.close()
            got = {}
            deadline = time.time() + 3
            while time.time() < deadline and not ("telem" in got and "contact_start" in got):
                m = ws.receive_json()
                if m["type"] == "telem":
                    got["telem"] = m["data"]
                elif m["type"] == "event":
                    got[m["data"]["kind"]] = m["data"]
            assert got["telem"]["sim_t"] == 2.25
            assert got["contact_start"]["origin_id"] == 99 and got["contact_start"]["twin"] == "U"
            assert dash.sub.counts["bad_json"] == 1
            st = c.get("/api/state").json()
            assert st["telem"]["sim_t"] == 2.25
        # client cap
        dash.hub.max_clients = 1
        with c.websocket_connect(WS, subprotocols=ws_protos(dash)) as ws1:
            ws1.receive_json()
            with pytest.raises(WebSocketDisconnect) as ei:
                with c.websocket_connect(WS, subprotocols=ws_protos(dash)) as ws2:
                    ws2.receive_json()
            assert ei.value.code == 1013


def test_actions_are_logged_after_outcome_with_source(env):
    c, dash, tgt = env["client"], env["dash"], env["target"]
    with c:
        r = c.post("/api/target/slay", headers=H(dash))
        assert r.status_code == 200 and r.json()["output"] == "kill -9 4242: ok"
        ev = [e for e in dash.events.since(0) if e["detail"].get("action") == "slay_primary"][-1]
        assert ev["detail"]["msg"].endswith(": ok") and ev["detail"]["client"] and ev["severity"] == "critical"
        r = c.post("/api/target/mark", headers=H(dash), json={"token": "take_1-A"})
        assert r.status_code == 200 and tgt.calls[-1] == "cmd MARK take_1-A"
        for bad in ({"token": "a b"}, {"token": "x" * 33}, {"token": "$(reboot)"}, {}, {"token": "a", "x": 1}):
            assert c.post("/api/target/mark", headers=H(dash), json=bad).status_code == 422, bad
        for bad in ({}, {"step": "release"}, {"step": "RESET", "x": 1}):
            assert c.post("/api/estop/reset", headers=H(dash), json=bad).status_code == 422
        assert c.post("/api/estop/reset", headers=H(dash), json={"step": "RESET"}).status_code == 200
        assert tgt.calls[-1] == "estop_reset RESET"
        r = c.post("/api/target/chaos", headers=H(dash), json={"seconds": 3})
        assert r.status_code == 200 and tgt.calls[-1] == "chaos 3"


def test_target_error_is_reported_without_server_detail(env):
    c, dash, tgt = env["client"], env["dash"], env["target"]

    def boom():
        raise TargetError("target command failed (exit 1)", "kill -9 4242: /secret/path stderr")
    tgt.slay_primary = boom
    with c:
        r = c.post("/api/target/slay", headers=H(dash))
        assert r.status_code == 502 and "secret" not in r.text and "exit 1" in r.text


def test_pidin_cached_two_seconds(env):
    c, dash, tgt = env["client"], env["dash"], env["target"]
    with c:
        a = c.get("/api/target/pidin").json()
        b = c.get("/api/target/pidin").json()
        assert tgt.pidin_calls == 1 and not a["cached"] and b["cached"]


def test_record_then_replay_is_labelled(env):
    c, dash = env["client"], env["dash"]
    with c:
        assert c.post("/api/record/start", headers=H(dash)).status_code == 200
        for i in range(5):
            dash._on_frame("telem", {"schema": "aegis.telem.v2", "seq": i, "sim_t": 0.1 * i, "wall_ns": i})
        time.sleep(0.4)
        r = c.post("/api/record/stop", headers=H(dash)).json()
        assert r["ok"] and r["frames"] >= 5
        bad = [{"run_id": "../etc", "speed": 1}, {"run_id": "run", "speed": 0}, {"run_id": "run", "speed": 100},
               {"run_id": "run", "speed": 1, "t0": -1}]
        for b in bad:
            assert c.post("/api/replay/start", headers=H(dash), json=b).status_code == 422, b
        with c.websocket_connect(WS, subprotocols=ws_protos(dash)) as ws:
            ws.receive_json()
            r = c.post("/api/replay/start", headers=H(dash), json={"run_id": "run", "speed": 4.0, "t0": 0})
            assert r.status_code == 200 and r.json()["label"] == "REPLAY of run run · 4x"
            seen = []
            deadline = time.time() + 3
            while time.time() < deadline and len(seen) < 5:
                m = ws.receive_json()
                if m["type"] == "telem" and "replay" in m:
                    seen.append(m)
            assert len(seen) == 5 and seen[0]["replay"]["label"] == "REPLAY of run run · 4x"
            assert [m["data"]["seq"] for m in seen] == list(range(5))


def test_runs_blackbox_and_plantlog_routes(env):
    c, dash, tmp = env["client"], env["dash"], env["tmp"]
    other = tmp / "runs" / "20261215T110000Z_abcdef1_beef"
    (other / "plantlog").mkdir(parents=True)
    (other / "blackbox.json").write_text(json.dumps({"schema": "aegis.blackbox.v1", "nodes": [], "edges": []}))
    t = np.arange(0, 10, 0.01)
    np.savez(other / "plantlog" / "plantlog_00000.npz", t=t, q=np.stack([np.sin(t), np.cos(t)], 1),
             tau_safe=np.where(t > 5, np.nan, 1.0))
    with c:
        runs = c.get("/api/runs").json()["runs"]
        assert {r["run_id"] for r in runs} >= {other.name, "run"}
        assert c.get(f"/api/runs/{other.name}/blackbox").json()["schema"] == "aegis.blackbox.v1"
        pl = c.get(f"/api/runs/{other.name}/plantlog", params={"t0": 4, "t1": 6, "max_points": 50}).json()
        assert pl["n"] == 201 and len(pl["columns"]["t"]) <= 50 and None in pl["columns"]["tau_safe"]
        assert c.get("/api/runs/..%2F..%2Fetc/blackbox").status_code == 404
        assert c.get("/api/runs/nope/plantlog").status_code == 404
        assert c.get(f"/api/runs/{other.name}/plantlog?t0=nan").status_code == 422
        assert c.get("/api/render/snapshot.jpg?camera=../../x").status_code == 422
        assert c.get("/api/render/snapshot.jpg?camera=cam_hero").status_code == 404


def test_config_labels_and_fault_schema(env):
    c, dash = env["client"], env["dash"]
    with c:
        cfg = c.get("/api/config").json()
    assert set(cfg["faults"]) == set(ds.FAULTS) and len(cfg["faults"]) == 23
    rp = cfg["faults"]["rogue_torque"]["params"]
    assert rp["duration_s"] == {"type": "float", "min": 0.1, "max": 10, "default": 3.0, "required": False}
    assert cfg["labels"]["policy"] == "policy: none (brain not running)"
    assert cfg["labels"]["humans"] == "SIMULATED PATIENT \N{AMPERSAND} NURSE (scripted, kinematic)"
    assert cfg["run_id"] == "run" and len(cfg["boot_id"]) == 16 and cfg["features"]["brain"] is False


def test_non_loopback_bind_refused_without_flag():
    with pytest.raises(SystemExit):
        ds.main(["--host", "0.0.0.0", "--target", "none"])


def test_legacy_v1_world_with_v1_aliases(tmp_path):
    cfg = ds.DashConfig(port=PORT, run_dir=tmp_path / "legacy", key_dir=tmp_path / "nokeys", target_kind="none",
                        world="legacy-v1")
    app = ds.create_app(cfg)
    dash = app.state.dash
    with TestClient(app, base_url=BASE) as c:
        assert c.post("/api/fault/rogue?duration=0.5").status_code == 403         # no token, no action
        r = c.post("/api/fault/rogue?duration=0.5", headers=H(dash))
        assert r.status_code == 200 and r.json()["applied"]["direction"] == "toward_limit"
        assert c.post("/api/fault/rogue_torque", headers=H(dash), json={"direction": "toward_face"}).status_code == 422
        assert c.post("/api/fault/policy_kill", headers=H(dash), json={}).status_code == 409
        time.sleep(1.1)
        assert c.post("/api/fault/corrupt", headers=H(dash)).status_code == 200
        assert dash.legacy.corrupt_pending in (20, 0) or dash.legacy.corrupt_pending <= 20
        assert c.post("/api/sim/reset", headers=H(dash)).status_code == 200
        m = c.get("/api/world/manifest").json()
        assert m["robot"]["n"] == 2 and "legacy-v1" in m["note"]
        with c.websocket_connect(WS, subprotocols=ws_protos(dash)) as ws:
            ws.receive_json()
            for _ in range(50):
                msg = ws.receive_json()
                if msg["type"] == "telem":
                    assert msg["data"]["schema"] == "aegis.telem.legacy-v1"
                    break
            else:
                raise AssertionError("no legacy telem")
    assert any("rogue" in json.dumps(e) for e in dash.events.since(0))


def test_slog_ring_since():
    t = SlogTail(keep=3)
    for i in range(5):
        t.push(f"Dec 15 aegis_primary.1 main {i}", "slog2")
    got = t.since(0)
    assert [x["seq"] for x in got] == [3, 4, 5] and got[0]["buffer"] == "aegis_primary"
    assert t.since(4)[0]["line"].endswith("4")
