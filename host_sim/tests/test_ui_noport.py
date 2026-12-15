"""ui-front checks that bind NO port (no /tmp/aegis-net.lock needed).

Chromium is driven over Playwright's pipe; every HTTP request is answered by `page.route` and the `/ws` socket by
`page.route_web_socket`, so nothing listens on the network. Data are SYNTHETIC TEST FRAMES (contract §10.3): the
generators of the ui-front TEST DOUBLE (test_ui_fixture.py) or, for the render-3d integration, render-3d's own
synthetic fixture.jsonl (toy shield, scripted states; NOT a QNX run).

    host_sim/.venv/bin/python -m pytest -q host_sim/tests/test_ui_noport.py
    # integration with render-3d's real module (GPU 1 style ANGLE/Vulkan flags):
    AEGIS_UI_SCENE3D_STATIC=<dir with js/scene3d + assets> AEGIS_UI_RENDER_FIXTURE=<fixture.jsonl> \
    AEGIS_UI_EVIDENCE=<dir> host_sim/.venv/bin/python -m pytest -q host_sim/tests/test_ui_noport.py
"""
from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
STATIC = HERE.parent / "static"
sys.path.insert(0, str(HERE))
import test_ui_fixture as fx  # noqa: E402  (TEST DOUBLE generators only; no server is started here)

BASE = "http://aegis.test"
TOKEN = "ab" * 32
GPU_ARGS = ["--use-angle=vulkan", "--enable-features=Vulkan", "--ignore-gpu-blocklist"]


class NoPortSite:
    def __init__(self, scene3d_root: Path | None = None, render_lines: list | None = None):
        self.root = scene3d_root
        self.lines = render_lines
        self.sockets = []

    def _file(self, route, p: Path, base: Path):
        p = p.resolve()
        if p.is_relative_to(base.resolve()) and p.is_file():
            return route.fulfill(path=str(p), content_type=mimetypes.guess_type(str(p))[0] or "application/octet-stream")
        return route.fulfill(status=404, body="")

    def http(self, route):
        url = route.request.url[len(BASE):].split("?")[0]
        if url == "/":
            return route.fulfill(body=(STATIC / "index.html").read_text().replace("__AEGIS_TOKEN__", TOKEN),
                                 content_type="text/html",
                                 headers={"Content-Security-Policy": "default-src 'self'; img-src 'self' blob: data:; connect-src 'self'"})
        for prefix, sub in (("/static/js/scene3d/", "js/scene3d"), ("/static/assets/", "assets")):
            if url.startswith(prefix):
                if not self.root:
                    return route.fulfill(status=404, body="")
                return self._file(route, self.root / sub / url[len(prefix):], self.root / sub)
        if url.startswith("/static/"):
            return self._file(route, STATIC / url[len("/static/"):], STATIC)
        if url == "/api/config":
            return route.fulfill(json={"labels": fx.LABELS, "faults": fx.FAULTS, "target": "mock", "robot": "gen3",
                                       "scenario": "bedside_efast", "run_id": "noport_synthetic", "boot_id": "b00b",
                                       "features": {"scene3d": True}, "ports": {}})
        if url == "/api/world/manifest":
            if self.lines:
                return route.fulfill(json=self.lines[0])
            return route.fulfill(json={"robot": {"name": "gen3", "n": fx.N, "joint_names": fx.JOINTS, "q_min": fx.Q_MIN,
                                                 "q_max": fx.Q_MAX, "dq_max": fx.DQ_MAX, "tau_max": fx.TAU_MAX},
                                       "bodies": [], "cameras": [{"name": "cam_hero"}]})
        return route.fulfill(json={})

    def ws(self, ws):
        self.sockets.append(ws)
        ws.send(json.dumps({"type": "hello", "boot_id": "b00b", "run_id": "noport_synthetic", "target": "mock", "labels": fx.LABELS}))

    def open(self, browser, vw, vh):
        pg = browser.new_page(viewport={"width": vw, "height": vh})
        pg.aegis_errors = []
        pg.on("pageerror", lambda e: pg.aegis_errors.append(str(e)))
        pg.route(BASE + "/**", self.http)
        pg.route_web_socket("ws://aegis.test/ws", self.ws)
        pg.goto(BASE + "/")
        return pg

    def pump(self, pg, seconds):
        ctrl = fx.Ctrl()
        t0 = time.time()
        seq = i = 0
        while time.time() - t0 < seconds:
            if self.lines:
                while i < len(self.lines) - 1 and (self.lines[1 + i]["data"].get("sim_t") or 0) <= time.time() - t0:
                    for w in self.sockets:
                        w.send(json.dumps(self.lines[1 + i]))
                    i += 1
            else:
                seq += 1
                telem, pose, _, _ = fx.make_frames(ctrl, seq)
                for w in self.sockets:
                    w.send(json.dumps({"type": "telem", "data": telem}))
                    w.send(json.dumps({"type": "pose", "data": pose}))
            pg.wait_for_timeout(33)


PROBE = """() => ({sw: document.documentElement.scrollWidth, sh: document.documentElement.scrollHeight,
  scene: document.querySelector('#sceneStatus').textContent, link: getComputedStyle(document.querySelector('#linkChip')).display,
  hist: window.__aegis.store.hist.length, state: document.querySelector('#statePill .pill-text').textContent,
  scene2dHidden: document.querySelector('#scene2d').hidden})"""


@pytest.fixture(scope="module")
def pw():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as p:
        yield p


@pytest.mark.parametrize("vw,vh", [(1920, 1080), (1600, 1000), (390, 844)])
def test_layout_without_network(pw, vw, vh):
    b = pw.chromium.launch()
    try:
        site = NoPortSite()
        pg = site.open(b, vw, vh)
        site.pump(pg, 3)
        r = pg.evaluate(PROBE)
        assert pg.aegis_errors == []
        assert r["hist"] > 20 and r["state"] not in ("No telemetry", "Connecting")
        assert r["sw"] <= vw, r
        if vw >= 1600:
            assert r["sh"] <= vh, r
        assert r["link"] != "none", "link chip must stay visible at every size"
        assert r["scene"].startswith("3D unavailable") and not r["scene2dHidden"]
    finally:
        b.close()


@pytest.mark.skipif(not (os.environ.get("AEGIS_UI_SCENE3D_STATIC") and os.environ.get("AEGIS_UI_RENDER_FIXTURE")),
                    reason="set AEGIS_UI_SCENE3D_STATIC and AEGIS_UI_RENDER_FIXTURE to mount render-3d's real module")
def test_real_scene3d_without_network(pw):
    fixture = Path(os.environ["AEGIS_UI_RENDER_FIXTURE"])
    lines = [json.loads(x) for x in fixture.read_text().splitlines() if x.strip()]
    b = pw.chromium.launch(args=GPU_ARGS)
    try:
        site = NoPortSite(Path(os.environ["AEGIS_UI_SCENE3D_STATIC"]), lines)
        pg = site.open(b, 1920, 1080)
        site.pump(pg, 12)
        r = pg.evaluate(PROBE)
        assert pg.aegis_errors == [], pg.aegis_errors
        assert r["scene"].startswith("3D ·"), r["scene"]
        assert r["scene2dHidden"] and r["sw"] <= 1920 and r["sh"] <= 1080, r
        out = os.environ.get("AEGIS_UI_EVIDENCE")
        if out:
            d = Path(out)
            d.mkdir(parents=True, exist_ok=True)
            pg.screenshot(path=str(d / "hud_render3d_1920x1080.png"))
            (d / "manifest.json").write_text(json.dumps({
                "what": "ui-front HUD with render-3d's real scene3d module, fed render-3d's SYNTHETIC fixture frames "
                        "(toy shield, scripted states, placeholder room/humans; NOT a QNX run). No network: page.route + "
                        "route_web_socket.",
                "test": "host_sim/tests/test_ui_noport.py::test_real_scene3d_without_network",
                "scene_status": r["scene"], "state_at_capture": r["state"], "page_errors": pg.aegis_errors,
                "fixture_sha256": hashlib.sha256(fixture.read_bytes()).hexdigest(),
                "fixture_run_id": lines[0].get("run_id"),
                "taken_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "files": {"hud_render3d_1920x1080.png": hashlib.sha256((d / "hud_render3d_1920x1080.png").read_bytes()).hexdigest()},
            }, indent=2) + "\n")
    finally:
        b.close()
