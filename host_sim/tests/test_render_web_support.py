"""Shared helpers for test_render_web*.py (no tests here): a CSP-enforcing static server and a GPU Chromium launcher.

The server serves host_sim/static under /static/ with the dashboard CSP from docs/mega/CONTRACT.md
(default-src 'self'; img-src 'self' blob: data:; connect-src 'self') plus a fixture file at /fixture.jsonl.
Callers must hold /tmp/aegis-net.lock while the server is bound (tests take it via fcntl.flock).
"""
from __future__ import annotations

import contextlib
import fcntl
import functools
import http.server
import os
import pathlib
import socket
import threading

ROOT = pathlib.Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
CSP = "default-src 'self'; img-src 'self' blob: data:; connect-src 'self'"
GPU_ARGS = ["--use-angle=vulkan", "--enable-features=Vulkan", "--ignore-gpu-blocklist",
            "--enable-gpu-rasterization", "--disable-gpu-vsync", "--disable-frame-rate-limit"]
LOCK = "/tmp/aegis-net.lock"


class _Handler(http.server.SimpleHTTPRequestHandler):
    fixture_path: pathlib.Path | None = None
    log: list = []

    def end_headers(self):
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def translate_path(self, path):
        p = path.split("?", 1)[0]
        if p == "/fixture.jsonl" and self.fixture_path:
            return str(self.fixture_path)
        if p.startswith("/static/"):
            return str(STATIC / p[len("/static/"):])
        return str(STATIC / "__nope__")

    def log_message(self, fmt, *args):
        self.log.append(fmt % args)


_Handler.extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map,
                           ".js": "text/javascript", ".glb": "model/gltf-binary", ".hdr": "application/octet-stream",
                           ".jsonl": "application/json"}


_held = {"n": 0, "fd": None}


@contextlib.contextmanager
def net_lock():
    """Re-entrant within this process (a nested flock on a second fd would deadlock against ourselves)."""
    # Integrator: inherit the lock when the caller (flock/make, see conftest) already holds it; taking it again on a
    # new fd queued behind our own parent `flock` and hung the session until the outer timeout.
    if _held["n"] == 0 and os.environ.get("AEGIS_NET_LOCK_HELD") != "1":
        fd = os.open(LOCK, os.O_RDWR | os.O_CREAT, 0o666)
        fcntl.flock(fd, fcntl.LOCK_EX)
        _held["fd"] = fd
    _held["n"] += 1
    try:
        yield
    finally:
        _held["n"] -= 1
        if _held["n"] == 0 and _held["fd"] is not None:
            fcntl.flock(_held["fd"], fcntl.LOCK_UN)
            os.close(_held["fd"])
            _held["fd"] = None


def _free_port(lo=8100, hi=8199):
    for port in range(lo + os.getpid() % 50, hi + 1):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("no free port in 8100-8199")


@contextlib.contextmanager
def serve(fixture: pathlib.Path):
    handler = type("H", (_Handler,), {"fixture_path": fixture, "log": []})
    port = _free_port()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        yield f"http://127.0.0.1:{port}", handler
    finally:
        srv.shutdown()
        srv.server_close()
