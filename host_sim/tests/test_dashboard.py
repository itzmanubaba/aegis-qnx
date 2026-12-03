from fastapi.testclient import TestClient

from dashboard_server import AppState, create_app


def make_client():
    state = AppState(target_kind="none", backend="mujoco", start_mock=False, holdover_ms=3000,
                     host="127.0.0.1", port=5598)
    return TestClient(create_app(state)), state


def test_index_and_config():
    client, _ = make_client()
    with client:
        r = client.get("/")
        assert r.status_code == 200 and "AEGIS-QNX Mission Control" in r.text
        for label in ("UNPROTECTED AI POLICY ARM", "AEGIS-QNX PROTECTED ARM", "Inject Rogue Torque Spike",
                      "Inject AI Inference Freeze", "chaos_hog", "slay -9 safety_supervisor", "/dev/aegis/estop"):
            assert label in r.text, label
        cfg = client.get("/api/config").json()
        assert cfg["backend"] == "mujoco" and cfg["limits"]["q_max"] == [2.2, 2.0]


def test_fault_buttons_and_websocket_stream():
    client, state = make_client()
    with client:
        assert client.post("/api/fault/rogue?duration=0.5").json()["ok"]
        assert client.post("/api/fault/freeze?duration=0.25").json()["ok"]
        assert client.post("/api/fault/corrupt?count=3").json()["ok"]
        with client.websocket_connect("/ws/telemetry") as ws:
            msg = ws.receive_json()
            for key in ("t", "qnx", "raw", "tau_ai", "state", "role", "margin_pct", "metrics", "target", "events"):
                assert key in msg, key
            assert msg["type"] == "telemetry"
            assert any("rogue" in e["msg"] for e in msg["events"])
        ev = client.get("/api/events").json()
        assert len(ev) >= 3


def test_target_actions_require_a_target():
    client, _ = make_client()
    with client:
        for path in ("/api/target/slay", "/api/target/chaos", "/api/target/estop",
                     "/api/target/respawn", "/api/target/reset_counters"):
            assert client.post(path).status_code == 409, path
