"""V2Client against a contract §5.12 TEST DOUBLE (no v2 dashboard exists on this branch).

The double binds an ephemeral loopback port, so the test takes /tmp/aegis-net.lock itself
(ground rule: anything binding ports holds the lock)."""
import fcntl
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from aegisdemo.clients import ApiError, Unsupported, V2Client, detect

TOKEN = "ab" * 32


class Double(BaseHTTPRequestHandler):  # TEST DOUBLE (contract §10.3)
    posts: list = []

    def log_message(self, *a):
        pass

    def _send(self, code, obj, ctype="application/json"):
        raw = obj.encode() if isinstance(obj, str) else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/":
            return self._send(200, f'<html><head><meta name="aegis-token" content="{TOKEN}"></head></html>',
                              "text/html")
        if self.headers.get("X-Aegis-Token") != TOKEN:
            return self._send(403, {"error": "token"})
        if self.path == "/api/config":
            return self._send(200, {"target": "mock", "labels": {"target": "LINUX MOCK TARGET — NOT QNX",
                                                                 "disclaimer": "d"},
                                    "features": {"scene3d": True, "humans": False},
                                    "faults": {"rogue_torque": {}, "slay_primary": {}}})
        if self.path == "/api/state":
            return self._send(200, {"telem": {"sim_t": 1.5, "qnx": {"state": "NOMINAL", "role": "PRIMARY", "epoch": 3},
                                              "link": {"steps": 10, "replies": 10}},
                                    "status": {"redundancy": "N+1", "platform": "linux-mock"}})
        if self.path.startswith("/api/events"):
            return self._send(200, [{"id": 1, "kind": "state_change", "sim_t": 1.0, "twin": "P",
                                     "detail": {"to": "CBF_CLAMPED"}}])
        return self._send(404, {})

    def do_POST(self):
        if self.headers.get("X-Aegis-Token") != TOKEN:
            return self._send(403, {"error": "token"})
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        Double.posts.append((self.path, body))
        return self._send(200, {"ok": True, "applied": body, "event_id": 42, "sim_t": 2.25, "wall_ns": 1})


@pytest.fixture
def server():
    held = os.environ.get("AEGIS_NET_LOCK_HELD") == "1"   # caller already holds it (flock ... env ...)
    fd = os.open("/tmp/aegis-net.lock", os.O_RDWR | os.O_CREAT, 0o666)
    if not held:
        fcntl.flock(fd, fcntl.LOCK_EX)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Double)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()
        if not held:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def test_v2_detect_token_and_actions(server):
    c = detect(server)
    assert isinstance(c, V2Client) and c.token == TOKEN
    assert c.target_kind() == "mock" and c.labels()["target"].endswith("NOT QNX")
    f = c.features()
    assert f["scene3d"] is True and f["humans"] is False and f["faults"] == ["rogue_torque", "slay_primary"]
    a = c.fault("rogue_torque", duration_s=4.0, direction="toward_face")
    assert a.ok and a.server_sim_t == 2.25 and a.server_event["id"] == 42
    assert Double.posts[-1] == ("/api/fault/rogue_torque", {"duration_s": 4.0, "direction": "toward_face"})
    c.fault("slay_primary")
    assert Double.posts[-1][0] == "/api/target/slay"
    c.estop(False)
    c.estop_enable()
    assert Double.posts[-2:] == [("/api/estop/reset", {"step": "RESET"}), ("/api/estop/reset", {"step": "ENABLE"})]
    with pytest.raises(Unsupported):
        c.fault("cuda_crash")
    cnt = c.counters(c.state())
    assert cnt["epoch"] == 3 and cnt["t_redundancy"] == "N+1" and cnt["steps"] == 10


def test_v2_bad_token_is_an_error(server):
    c = V2Client(server, token="00" * 32)
    with pytest.raises(ApiError):
        c.config()
