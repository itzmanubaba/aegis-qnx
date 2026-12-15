"""ui-front acceptance tests (contract §9 ui-front).

Static checks run anywhere. Browser checks drive headless Chromium (Playwright) against the
TEST DOUBLE in test_ui_fixture.py, which serves SYNTHETIC TEST FRAMES (contract §10.3).
They bind a loopback port, so run them under the net lock:

    flock /tmp/aegis-net.lock host_sim/.venv/bin/python -m pytest -q host_sim/tests/test_ui_front.py

Set AEGIS_UI_EVIDENCE=<dir> to also save screenshots and a manifest of the synthetic run.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
STATIC = HERE.parent / "static"
sys.path.insert(0, str(HERE))

from test_ui_fixture import FAULTS, FixtureServer  # noqa: E402  (TEST DOUBLE, contract §10.3)

INDEX = (STATIC / "index.html").read_text()
JS_FILES = [p for p in (STATIC / "js").rglob("*.js") if "scene3d" not in p.parts]
CSS_FILES = list((STATIC / "css").rglob("*.css"))

REQUIRED_IDS = ["statePill", "rolePill", "epochChip", "linkChip", "targetLabel", "policyLabel", "simLabel",
                "disclaimer", "scene3d", "scene2d", "marginBars", "charts", "latencyHist", "timeline", "pidinTable",
                "slogFeed", "auditFeed", "faultPanel", "estopBtn", "estopReset", "replayBar", "injectChip", "toast"]

ROUTES = {  # data-action -> (path, body subset)
    "estop": ("/api/estop", {}),
    "scenario-select": ("/api/scenario/select", {"scenario": "bedside_efast", "model": "expert", "seed": 0}),
    "scenario-reset": ("/api/scenario/reset", {}),
    "chaos": ("/api/target/chaos", {"seconds": 25}),
    "slay": ("/api/target/slay", {}),
    "respawn": ("/api/target/respawn", {}),
    "handback": ("/api/target/handback", {}),
    "reset-counters": ("/api/target/reset_counters", {}),
    "mark": ("/api/target/mark", {"token": "take"}),
    "record-start": ("/api/record/start", {}),
    "record-stop": ("/api/record/stop", {}),
    "replay-start": ("/api/replay/start", {"speed": 0.25, "t0": 0}),
    "replay-stop": ("/api/replay/stop", {}),
}
FAULT_ROUTE = {"chaos_storm": "/api/target/chaos", "slay_primary": "/api/target/slay", "estop": "/api/estop"}


# ------------------------------------------------------------------ static checks (no browser)
def test_required_ids_present():
    for i in REQUIRED_IDS:
        assert re.search(rf'id="{i}"', INDEX), f"missing #{i}"


def test_no_inline_script_style_or_handlers():
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", INDEX), "inline <script> (WEB1-06)"
    assert "<style" not in INDEX
    assert not re.search(r"\sstyle=", INDEX)
    assert not re.search(r"\son[a-z]+=", INDEX), "inline on* handler"


def test_no_html_injection_sinks_in_js():
    for p in JS_FILES:
        src = p.read_text()
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
            assert sink not in src, f"{p.name} uses {sink}"


def test_no_cdn_or_external_urls():
    for p in [STATIC / "index.html", *JS_FILES, *CSS_FILES]:
        for url in re.findall(r"https?://[^\s'\"<>)]+", p.read_text()):
            pytest.fail(f"{p.name}: external URL {url}")


def test_banned_words_outside_disclaimer():
    # contract §0.6: these words may appear only inside the disclaimer string
    text = INDEX + "".join(p.read_text() for p in JS_FILES)
    text = text.replace("Not certified. Not a medical device.", "")
    for w in ("proves", "guarantees", "certified", "medical device"):
        assert not re.search(rf"\b{w}\b", text, re.I), f"banned word {w!r}"


def test_no_webgpu():
    assert all("navigator.gpu" not in p.read_text() for p in JS_FILES)


def test_static_data_actions_in_closed_list():
    allowed = re.compile(r"^(estop|estop-reset|estop-enable|fault:[a-z_]+|scenario-select|scenario-reset|chaos|slay|respawn|"
                         r"handback|reset-counters|mark|record-start|record-stop|replay-start|replay-stop|camera:[\w-]+|"
                         r"overlay:(envelopes|zones|ghost|forces|xray|labels|trails)|split-toggle|quality:(low|medium|high))$")
    for a in re.findall(r'data-action="([^"]+)"', INDEX):
        assert allowed.match(a), a


# ------------------------------------------------------------------ browser fixtures
@pytest.fixture(scope="module")
def server():
    with FixtureServer() as fs:
        yield fs


@pytest.fixture(scope="module")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as e:  # pragma: no cover - environment without browsers
            pytest.skip(f"chromium unavailable: {e}")
        yield b
        b.close()


def reset_ctrl(server):
    c = server.ctrl
    c.stall = c.nulls = c.estop = c.reset_armed = c.no_token = False
    c.force_state = None
    c.fake_scene3d = None
    c.posts.clear()


EXPECTED_CONSOLE = "Failed to load resource: the server responded with a status of 404"   # scene3d absent in the double


@pytest.fixture()
def page(server, browser):
    reset_ctrl(server)
    pg = browser.new_page(viewport={"width": 1920, "height": 1080})
    errors: list[str] = []
    pg.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    pg.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}")
          if m.type == "error" and EXPECTED_CONSOLE not in m.text else None)
    pg.aegis_errors = errors
    yield pg
    pg.close()


def load(pg, server, query=""):
    pg.goto(f"{server.url}/{query}")
    pg.wait_for_function("() => document.querySelector('#statePill .pill-text').textContent !== 'CONNECTING'", timeout=10000)
    pg.wait_for_function("() => window.__aegis && window.__aegis.store.hist.length > 5", timeout=10000)


def wait_post(server, path, timeout=6.0, since=0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        for p in server.ctrl.posts[since:]:
            if p["path"] == path:
                return p
        time.sleep(0.05)
    raise AssertionError(f"no POST {path}; got {[p['path'] for p in server.ctrl.posts[since:]]}")


def click_action(pg, action):
    btn = pg.locator(f'[data-action="{action}"]').first
    btn.scroll_into_view_if_needed()
    btn.click()
    dlg = pg.locator("#confirmDlg")
    try:
        dlg.wait_for(state="visible", timeout=400)
        pg.click("#confirmOk")
    except Exception:
        pass


# ------------------------------------------------------------------ browser checks
def test_page_boots_without_errors_and_shows_labels(page, server):
    load(page, server)
    assert page.text_content("#targetLabel").strip() == "LINUX MOCK TARGET — NOT QNX"
    assert "Not a medical device" in page.text_content("#disclaimer")
    assert "SCRIPTED" in page.text_content("#policyLabel")
    assert page.is_visible("#mockWatermark")
    protos = server.ctrl.ws_protocols[-1]
    assert protos[0] == "aegis.v2" and protos[1] == f"token.{server.ctrl.token}"
    assert page.aegis_errors == []


def test_every_fault_button_posts_its_route(page, server):
    load(page, server)
    names = page.eval_on_selector_all("[data-action^='fault:']", "els => els.map(e => e.dataset.action.slice(6))")
    assert sorted(names) == sorted(FAULTS), "fault panel must be generated from /api/config.faults"
    for name in FAULTS:
        n0 = len(server.ctrl.posts)
        click_action(page, f"fault:{name}")
        p = wait_post(server, FAULT_ROUTE.get(name, f"/api/fault/{name}"), since=n0)
        assert p["token"] == server.ctrl.token
        if name not in FAULT_ROUTE:
            defaults = {k: v.get("default") for k, v in FAULTS[name]["params"].items()}
            assert p["body"] == defaults, (name, p["body"])
        if name == "estop":
            server.ctrl.estop = False


def test_fault_param_validation_blocks_bad_input(page, server):
    load(page, server)
    page.locator("[data-fault='policy_freeze'] summary, [data-fault='policy_freeze'] .fault-toggle").first.click()
    inp = page.locator("[data-fault='policy_freeze'] input").first
    inp.fill("99")
    n0 = len(server.ctrl.posts)
    page.click("[data-action='fault:policy_freeze']")
    time.sleep(0.5)
    assert all(p["path"] != "/api/fault/policy_freeze" for p in server.ctrl.posts[n0:])
    assert page.locator("[data-fault='policy_freeze'] .fault-err").text_content().strip() != ""
    inp.fill("1.5")
    page.click("[data-action='fault:policy_freeze']")
    assert wait_post(server, "/api/fault/policy_freeze", since=n0)["body"] == {"duration_s": 1.5}


@pytest.mark.parametrize("action", list(ROUTES))
def test_control_actions_post_routes(page, server, action):
    load(page, server)
    if action == "replay-start":
        page.wait_for_function("() => document.querySelector('#replayRun').options.length > 0")
    n0 = len(server.ctrl.posts)
    click_action(page, action)
    path, body = ROUTES[action]
    p = wait_post(server, path, since=n0)
    for k, v in body.items():
        assert p["body"].get(k) == v, (action, p["body"])
    assert p["token"] == server.ctrl.token


def test_confirm_cancel_sends_nothing(page, server):
    load(page, server)
    n0 = len(server.ctrl.posts)
    page.click("[data-action='slay']")
    page.locator("#confirmDlg").wait_for(state="visible")
    page.keyboard.press("Escape")
    time.sleep(0.4)
    assert [p for p in server.ctrl.posts[n0:] if p["path"] == "/api/target/slay"] == []


def test_space_is_estop_even_in_inputs_then_hold_reset_and_enable(page, server):
    load(page, server)
    page.focus("#markToken")
    n0 = len(server.ctrl.posts)
    page.keyboard.press("Space")
    wait_post(server, "/api/estop", since=n0)
    assert page.input_value("#markToken") == "take", "Space must not type into the field"
    page.wait_for_function("() => document.querySelector('#statePill').className.includes('state-ESTOP')")
    reset = page.locator("#estopReset")
    page.wait_for_function("() => !document.querySelector('#estopReset').disabled")
    # a short press is cancelled
    box = reset.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    time.sleep(0.4)
    page.mouse.up()
    time.sleep(0.3)
    assert all(p["path"] != "/api/estop/reset" for p in server.ctrl.posts[n0:])
    # a 1.6 s hold sends RESET
    page.mouse.down()
    time.sleep(1.7)
    page.mouse.up()
    assert wait_post(server, "/api/estop/reset", since=n0)["body"] == {"step": "RESET"}
    page.wait_for_function("() => !document.querySelector('#estopEnable').disabled", timeout=5000)
    n1 = len(server.ctrl.posts)
    page.click("#estopEnable")
    assert wait_post(server, "/api/estop/reset", since=n1)["body"] == {"step": "ENABLE"}
    page.wait_for_function("() => !document.querySelector('#statePill').className.includes('state-ESTOP')", timeout=5000)


def test_stale_overlay_appears_and_clears(page, server):
    load(page, server)
    assert page.is_hidden("#staleOverlay")
    server.ctrl.stall = True
    t0 = time.time()
    page.wait_for_selector("#staleOverlay", state="visible", timeout=3000)
    appeared = time.time() - t0
    assert "NOLINK" in page.get_attribute("#statePill", "class") or "STALE" in page.text_content("#statePill").upper() \
        or "NO" in page.text_content("#statePill").upper()
    server.ctrl.stall = False
    page.wait_for_selector("#staleOverlay", state="hidden", timeout=6000)
    assert appeared < 1.5


def test_null_fields_render_dash_never_nan(page, server):
    load(page, server)
    server.ctrl.nulls = True
    time.sleep(1.5)
    body = page.inner_text("body")
    body = body.replace("Policy NaN output", "")       # a fault title, not a value
    for bad in ("NaN", "undefined", "Infinity", "[object Object]"):
        assert bad not in body, bad
    vals = page.eval_on_selector_all("#marginBars .mbar-val", "els => els.map(e => e.textContent)")
    assert vals and all(v in ("—", "no data") for v in vals), vals
    assert "—" in page.text_content("#taskGrid")
    labels = page.eval_on_selector_all("canvas[aria-label]", "els => els.map(e => e.getAttribute('aria-label'))")
    assert not any("NaN" in s for s in labels)
    server.ctrl.nulls = False


@pytest.mark.parametrize("vw,vh", [(1920, 1080), (1600, 1000)])
def test_no_page_scroll(browser, server, vw, vh):
    reset_ctrl(server)
    pg = browser.new_page(viewport={"width": vw, "height": vh})
    try:
        load(pg, server)
        time.sleep(1.0)
        sw, sh, iw, ih = pg.evaluate("[document.documentElement.scrollWidth, document.documentElement.scrollHeight, innerWidth, innerHeight]")
        assert sw <= iw and sh <= ih, (sw, sh, iw, ih)
        # scene gets a real share of the screen
        sb = pg.locator(".scene-wrap").bounding_box()
        assert sb["width"] >= 0.4 * vw and sb["height"] >= 0.3 * vh, sb
    finally:
        pg.close()


def test_mobile_layout_scrolls_vertically_only(browser, server):
    reset_ctrl(server)
    pg = browser.new_page(viewport={"width": 390, "height": 844})
    try:
        load(pg, server)
        sw, iw = pg.evaluate("[document.documentElement.scrollWidth, innerWidth]")
        assert sw <= iw + 1
        assert pg.is_visible("#estopBtn")
    finally:
        pg.close()


def test_boot_id_change_resets_session(page, server):
    load(page, server)
    old = server.ctrl.boot_id
    server.ctrl.boot_id = "feedfacefeedface"
    server.ctrl.stall = True          # silent socket -> client recycles it after 2 s -> new hello
    try:
        page.wait_for_function("() => window.__aegis.store.bootId === 'feedfacefeedface'", timeout=10000)
    finally:
        server.ctrl.stall = False
        server.ctrl.boot_id = old
    assert "dashboard restarted" in page.text_content("#eventFeed")


def test_3d_unavailable_falls_back_to_2d(page, server):
    load(page, server)                 # fixture serves 404 for scene3d/index.js
    page.wait_for_function("() => !document.querySelector('#scene2d').hidden")
    assert "3D unavailable" in page.text_content("#sceneStatus")
    assert page.is_disabled("[data-action='overlay:xray']")


FAKE_SCENE3D = """
// TEST DOUBLE (contract §10.3): records the calls ui-front makes on the render-3d handle.
export class Scene3DUnavailable extends Error {}
window.__s3d = { calls: [] };
export async function mountScene3D(el, opts) {
  window.__s3d.opts = { quality: opts.quality, split: opts.split, hasManifest: !!opts.manifest, assetBase: opts.assetBase };
  const rec = (n) => (...a) => { window.__s3d.calls.push([n, typeof a[0] === 'object' ? (a[0] && a[0].schema) : a[0], a[1]]); };
  return { pushPose: rec('pushPose'), pushTelem: rec('pushTelem'), pushEvent: rec('pushEvent'), setCamera: rec('setCamera'),
    setSplit: rec('setSplit'), setOverlay: rec('setOverlay'), setReplay: rec('setReplay'), setQuality: rec('setQuality'),
    info: () => ({ renderer: 'fake', gpu: true }), screenshot: () => null, dispose: rec('dispose') };
}
"""


def test_scene3d_handle_integration(page, server):
    server.ctrl.fake_scene3d = FAKE_SCENE3D
    load(page, server)
    page.wait_for_function("() => window.__s3d && window.__s3d.calls.some(c => c[0] === 'pushPose')")
    opts = page.evaluate("window.__s3d.opts")
    assert opts == {"quality": "high", "split": True, "hasManifest": True, "assetBase": "/static/assets/"}
    page.click("[data-action='camera:cam_top']")
    page.click("[data-action='overlay:xray']")
    page.click("[data-action='split-toggle']")
    page.click("[data-action='quality:low']")
    page.keyboard.press("Digit1")
    calls = page.evaluate("window.__s3d.calls.filter(c => !c[0].startsWith('push'))")
    assert ["setCamera", "cam_top", None] in calls
    assert ["setOverlay", "xray", True] in calls
    assert ["setSplit", False, None] in calls
    assert ["setQuality", "low", None] in calls
    assert ["setCamera", "cam_hero", None] in calls      # key 1 = first manifest camera
    kinds = {c[1] for c in page.evaluate("window.__s3d.calls.filter(c => c[0].startsWith('push'))")}
    assert {"aegis.pose.v1", "aegis.telem.v2"} <= kinds
    assert server.ctrl.posts == [], "scene actions are client-only"


def test_pidin_and_feeds_render_as_text(page, server):
    load(page, server)
    page.click("#tab-pidin")
    page.wait_for_function("() => document.querySelectorAll('#pidinTable tbody tr').length >= 3")
    assert page.locator("#pidinTable tbody tr.aegis").count() == 2
    page.click("#tab-slog")
    page.wait_for_function("() => document.querySelector('#slogFeed').textContent.includes('synthetic slog2')")
    page.click("#tab-audit")
    page.wait_for_function("() => document.querySelector('#auditFeed').textContent.includes('synthetic audit entry')")


def test_accessible_names_and_contrast(page, server):
    load(page, server)
    time.sleep(1.0)
    missing = page.evaluate("""() => [...document.querySelectorAll('button, input, select, [role=tab], [role=meter]')]
      .filter(e => e.offsetParent !== null)
      .filter(e => {
        const name = (e.getAttribute('aria-label') || e.textContent || e.title || '').trim()
          || (e.labels && [...e.labels].map(l => l.textContent).join('').trim())
          || (e.getAttribute('aria-labelledby') && document.getElementById(e.getAttribute('aria-labelledby'))?.textContent.trim());
        return !name;
      }).map(e => e.outerHTML.slice(0, 120))""")
    assert missing == [], missing
    # WCAG AA contrast for visible text (own check; axe-core is MPL-2.0 so it is not vendored)
    bad = page.evaluate("""() => {
      const lum = (c) => { const m = c.match(/[\\d.]+/g).map(Number); const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
        return 0.2126 * f(m[0]) + 0.7152 * f(m[1]) + 0.0722 * f(m[2]); };
      const alpha = (c) => { const m = c.match(/[\\d.]+/g); return m.length > 3 ? Number(m[3]) : 1; };
      const bgOf = (e) => { for (let n = e; n; n = n.parentElement) { const b = getComputedStyle(n).backgroundColor; if (alpha(b) >= 0.95) return b; } return 'rgb(10,12,15)'; };
      const out = [];
      for (const e of document.querySelectorAll('body *')) {
        if (!e.offsetParent || e.closest('[hidden], canvas, .watermark, [aria-hidden=true]')) continue;
        const own = [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
        if (!own) continue;
        const cs = getComputedStyle(e);
        if (alpha(cs.color) < 0.95 || Number(cs.opacity) < 0.95) continue;
        if (e.closest('button:disabled')) continue;     // WCAG 1.4.3 exempts inactive controls
        const L1 = lum(cs.color), L2 = lum(bgOf(e));
        const ratio = (Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05);
        const large = parseFloat(cs.fontSize) >= 24 || (parseFloat(cs.fontSize) >= 18.66 && Number(cs.fontWeight) >= 700);
        if (ratio < (large ? 3 : 4.5)) out.push(`${e.tagName}#${e.id}.${e.className} '${e.textContent.trim().slice(0, 30)}' ${ratio.toFixed(2)}`);
      }
      return out; }""")
    assert bad == [], bad
    assert page.get_attribute("#statePill", "aria-live") == "assertive"


def test_help_dialog_and_keyboard_shortcuts(page, server):
    load(page, server)
    page.keyboard.press("Shift+Slash")
    page.locator("#helpDlg").wait_for(state="visible")
    page.keyboard.press("Escape")
    page.keyboard.press("p")
    assert page.get_attribute("#pauseBtn", "aria-pressed") == "true"
    page.keyboard.press("p")
    assert page.get_attribute("#pauseBtn", "aria-pressed") == "false"


def test_missing_token_is_reported(page, server):
    server.ctrl.no_token = True
    page.goto(f"{server.url}/")
    page.wait_for_selector("#toast >> text=No dashboard token", timeout=5000)


@pytest.mark.skipif(not os.environ.get("AEGIS_UI_EVIDENCE"), reason="set AEGIS_UI_EVIDENCE=<dir> to save screenshots")
def test_save_screenshots(browser, server):
    out = Path(os.environ["AEGIS_UI_EVIDENCE"])
    out.mkdir(parents=True, exist_ok=True)
    reset_ctrl(server)
    files = []
    for vw, vh, q in ((1920, 1080, ""), (1600, 1000, ""), (390, 844, "")):
        pg = browser.new_page(viewport={"width": vw, "height": vh})
        load(pg, server, q)
        time.sleep(7)   # let the synthetic cycle reach a clamp episode and fill the charts
        name = f"hud_{vw}x{vh}.png"
        pg.screenshot(path=str(out / name))
        files.append(name)
        pg.close()
    manifest = {
        "what": "ui-front HUD screenshots against SYNTHETIC TEST FRAMES (contract §10.3); not evidence of the AEGIS system",
        "fixture": "host_sim/tests/test_ui_fixture.py (TEST DOUBLE)", "scene3d": "not mounted (404) -> 2D fallback",
        "taken_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "files": {f: hashlib.sha256((out / f).read_bytes()).hexdigest() for f in files},
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


GPU_ARGS = ["--use-angle=vulkan", "--enable-features=Vulkan", "--ignore-gpu-blocklist"]


@pytest.mark.skipif(not (os.environ.get("AEGIS_UI_SCENE3D_STATIC") and os.environ.get("AEGIS_UI_RENDER_FIXTURE")),
                    reason="integration with render-3d: set AEGIS_UI_SCENE3D_STATIC=<dir with js/scene3d, assets> "
                           "and AEGIS_UI_RENDER_FIXTURE=<render-3d fixture.jsonl>")
def test_real_scene3d_integration():
    """The HUD mounts render-3d's real module (not a double) and feeds it render-3d's SYNTHETIC fixture frames."""
    sync_api = pytest.importorskip("playwright.sync_api")
    with FixtureServer() as fs, sync_api.sync_playwright() as p:
        fs.ctrl.load_render_fixture(Path(os.environ["AEGIS_UI_RENDER_FIXTURE"]), Path(os.environ["AEGIS_UI_SCENE3D_STATIC"]))
        b = p.chromium.launch(args=GPU_ARGS)
        try:
            pg = b.new_page(viewport={"width": 1920, "height": 1080})
            errors: list[str] = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(f"{fs.url}/")
            pg.wait_for_function("() => /^3D|3D unavailable/.test(document.querySelector('#sceneStatus').textContent)", timeout=30000)
            status = pg.text_content("#sceneStatus")
            assert status.startswith("3D ·"), status
            pg.wait_for_function("() => window.__aegis.store.hist.length > 30", timeout=20000)
            time.sleep(6)
            pg.click("[data-action='camera:" + fs.ctrl.replay_manifest["cameras"][1]["name"] + "']")
            time.sleep(1.5)
            assert errors == [], errors
            assert pg.is_hidden("#scene2d")
            out = os.environ.get("AEGIS_UI_EVIDENCE")
            if out:
                Path(out).mkdir(parents=True, exist_ok=True)
                pg.click("[data-action='camera:" + fs.ctrl.replay_manifest["cameras"][0]["name"] + "']")
                time.sleep(2)
                pg.screenshot(path=str(Path(out) / "hud_with_render3d_1920x1080.png"))
                (Path(out) / "render3d_integration.json").write_text(json.dumps({
                    "what": "HUD + render-3d's real scene3d module, fed render-3d's SYNTHETIC fixture frames "
                            "(toy shield, scripted states; NOT a QNX run)",
                    "scene_status": status,
                    "fixture_sha256": hashlib.sha256(Path(os.environ["AEGIS_UI_RENDER_FIXTURE"]).read_bytes()).hexdigest(),
                    "fixture_run_id": fs.ctrl.replay_manifest.get("run_id"),
                    "taken_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "page_errors": errors,
                }, indent=2) + "\n")
        finally:
            b.close()
