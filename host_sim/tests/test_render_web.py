"""render-3d acceptance tests (contract §9 render-3d).

Static checks (always run, never skip): vendored three.js integrity + licence, asset budget < 40 MB, glb
integrity against index.json, no CDN/off-origin URLs, no innerHTML-family sinks, no WebGPU, no banned claims.

Browser checks (`-m gpu`): headless Chromium with the contract GPU flags drives the dev harness
(host_sim/static/js/scene3d/dev/harness.html) under the dashboard CSP, with every non-origin request aborted:
  * info().gpu is true (hardware renderer, not SwiftShader/llvmpipe);
  * fps at 1920x1080 split on `high` (and the other tiers, reported);
  * every displayed joint angle equals the streamed q within 1e-3 rad (frame times and interpolated midpoints);
  * VFX appear only with their telem/event cause; mandatory labels present; Scene3DUnavailable without WebGL.

Fixture: AEGIS_RENDER_FIXTURE=<jsonl> (a recorded fixture, manifest line first) if set; otherwise a SYNTHETIC
fixture is generated with host_sim/static/assets/tools/make_fixture.py from a MuJoCo Menagerie checkout
(AEGIS_MENAGERIE, third_party/menagerie or third_party/mujoco_menagerie). It is labelled synthetic everywhere.
Set AEGIS_RENDER_EVIDENCE=1 to write screenshots + measured numbers to codelab/evidence/render-3d/.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import pathlib
import re
import subprocess
import sys
import time
import urllib.parse

import numpy as np
import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_render_web_support import GPU_ARGS, ROOT, STATIC, net_lock, serve  # noqa: E402

REPO = ROOT.parent
SCENE3D = STATIC / "js" / "scene3d"
ASSETS = STATIC / "assets"
VENDOR = SCENE3D / "vendor" / "three"
EVIDENCE = REPO / "codelab" / "evidence" / "render-3d"
WANT_EVIDENCE = os.environ.get("AEGIS_RENDER_EVIDENCE") == "1"
THREE_TGZ_SHA256 = "4a608a355dcaba72e0e5383cdc814303f5b6060b43c238cdf6932dceb699238d"


def _own_js():
    return [p for p in SCENE3D.rglob("*.js") if VENDOR not in p.parents]


# ----------------------------------------------------------------------------------------------- static checks
def test_vendored_three_is_pinned_and_licensed():
    notice = (VENDOR / "NOTICE.md").read_text()
    assert "three@0.170.0" in notice and THREE_TGZ_SHA256 in notice
    lic = (VENDOR / "LICENSE").read_text()
    assert "MIT License" in lic and "three.js authors" in lic
    files = json.loads((VENDOR / "files.json").read_text())
    for rel, sha in files.items():
        assert hashlib.sha256((VENDOR / rel).read_bytes()).hexdigest() == sha, f"{rel} differs from the vendored copy"
    # every import inside the vendored tree resolves inside the tree (no bare 'three', no URLs)
    for p in VENDOR.rglob("*.js"):
        code = "\n".join(x for x in p.read_text().splitlines() if not x.lstrip().startswith(("//", "*", "/*")))
        for m in re.finditer(r"""^\s*(?:import|export)\b[^;'"]*?\bfrom\s*['"]([^'"]+)['"]|^\s*import\s*['"]([^'"]+)['"]""",
                             code, re.M):
            spec = m.group(1) or m.group(2)
            assert spec.startswith("."), f"{p.relative_to(VENDOR)} imports {spec!r}"
            assert (p.parent / spec).resolve().exists(), f"{p.relative_to(VENDOR)} -> missing {spec}"


def test_asset_budget_and_glb_integrity():
    total = sum(p.stat().st_size for p in ASSETS.rglob("*") if p.is_file())
    total += sum(p.stat().st_size for p in SCENE3D.rglob("*") if p.is_file())
    assert total < 40 * 1024 * 1024, f"assets + scene3d = {total / 1e6:.1f} MB"
    idx = json.loads((ASSETS / "meshes" / "gen3" / "index.json").read_text())
    assert idx["source"]["commit"] == "c78175e250ba36b0c131b8886bdce64eb77bb22a"
    assert len(idx["meshes"]) >= 8
    for name, info in idx["meshes"].items():
        data = (ASSETS / "meshes" / "gen3" / f"{name}.glb").read_bytes()
        assert data[:4] == b"glTF", name
        assert hashlib.sha256(data).hexdigest() == info["sha256"], name
        gl = json.loads(data[20:20 + int.from_bytes(data[12:16], "little")])
        attrs = gl["meshes"][0]["primitives"][0]["attributes"]
        assert "POSITION" in attrs and "NORMAL" in attrs, f"{name}: {attrs}"
    assert "BSD" in (ASSETS / "meshes" / "gen3" / "LICENSE").read_text() or \
        "Redistribution" in (ASSETS / "meshes" / "gen3" / "LICENSE").read_text()
    hdr = (ASSETS / "env" / "hospital_room_1k.hdr").read_bytes()
    assert hashlib.md5(hdr).hexdigest() == "07b6bd6a9113bb89bd4c85540e413f1b"
    notice = (ASSETS / "NOTICE.md").read_text()
    for needle in ("Kinova", "BSD-3-Clause", "Poly Haven", "CC0", "three.js", "MIT"):
        assert needle in notice, needle


def test_no_cdn_no_html_sinks_no_webgpu_no_banned_claims():
    banned_sink = re.compile(r"\.(innerHTML|outerHTML)\s*=|insertAdjacentHTML|document\.write\(")
    url = re.compile(r"""['"`](?:https?:)?//[^'"`\s]+""")
    claims = re.compile(r"\b(proves|guarantees|certified)\b", re.I)
    for p in _own_js() + list(SCENE3D.rglob("*.html")):
        src = p.read_text()
        rel = p.relative_to(STATIC)
        assert not banned_sink.search(src), f"{rel}: HTML sink"
        assert not url.search(src), f"{rel}: absolute/CDN URL {url.search(src).group(0)}"
        assert "navigator.gpu" not in src and "WebGPU" not in src.replace("no WebGPU", ""), f"{rel}: WebGPU"
        for m in claims.finditer(src):
            line = src[:m.start()].count("\n") + 1
            ctx = src.splitlines()[line - 1]
            assert "Not certified" in ctx, f"{rel}:{line}: claim word {m.group(0)!r}"
        assert "<script>" not in src, f"{rel}: inline script (CSP forbids)"
        assert "setAttribute('style'" not in src and 'setAttribute("style"' not in src, rel
    for p in SCENE3D.rglob("*.html"):
        assert not re.search(r"\sstyle=", p.read_text()), f"{p}: inline style attribute"


def test_mount_api_surface():
    src = (SCENE3D / "index.js").read_text()
    for name in ("export async function mountScene3D", "export class Scene3DUnavailable", "pushPose(", "pushTelem(",
                 "pushEvent(", "setCamera(", "setSplit(", "setOverlay(", "setReplay(", "info()", "screenshot()",
                 "dispose()"):
        assert name in src, name
    assert "getContext('webgl2'" in src, "must require WebGL2 (3D3-08)"
    for o in ("envelopes", "zones", "ghost", "forces", "xray", "labels", "trails"):
        assert f"'{o}'" in src
    play = (SCENE3D / "playout.js").read_text()
    assert "PLAYOUT_DELAY_S = 0.050" in play


# ----------------------------------------------------------------------------------------------- fixture
def _menagerie():
    for c in (os.environ.get("AEGIS_MENAGERIE"), REPO / "third_party" / "menagerie",
              REPO / "third_party" / "mujoco_menagerie"):
        if c and (pathlib.Path(c) / "kinova_gen3" / "gen3.xml").exists():
            return pathlib.Path(c)
    return None


@pytest.fixture(scope="module")
def fixture_file(tmp_path_factory):
    env = os.environ.get("AEGIS_RENDER_FIXTURE")
    if env:
        return pathlib.Path(env), False
    men = _menagerie()
    if men is None:
        pytest.skip("no recorded fixture (AEGIS_RENDER_FIXTURE) and no Menagerie checkout (AEGIS_MENAGERIE)")
    out = tmp_path_factory.mktemp("r3d") / "synthetic_fixture.jsonl"
    subprocess.run([sys.executable, str(ASSETS / "tools" / "make_fixture.py"), "--menagerie", str(men),
                    "--out", str(out)], check=True, capture_output=True, timeout=300)
    return out, True


def _load(path):
    lines = [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
    return lines[0], lines[1:]


# ----------------------------------------------------------------------------------------------- browser session
class Session:
    def __init__(self, page, base, blocked, logs):
        self.page, self.base, self.blocked, self.logs = page, base, blocked, logs

    def ev(self, js, arg=None):
        return self.page.evaluate(js, arg)


def _open(pw, base, query, args, blocked, logs):
    b = pw.chromium.launch(headless=True, args=args)
    ctx = b.new_context(viewport={"width": 1920, "height": 1080 + 26})
    page = ctx.new_page()
    page.on("console", lambda m: logs.append(f"{m.type}: {m.text}"))
    page.on("pageerror", lambda e: logs.append(f"PAGEERROR {e}"))

    def route(r):
        if r.request.url.startswith(base + "/"):
            return r.continue_()
        blocked.append(r.request.url)
        return r.abort()
    page.route("**/*", route)
    qs = urllib.parse.urlencode({"fixture": "/fixture.jsonl", **query})
    page.goto(f"{base}/static/js/scene3d/dev/harness.html?{qs}")
    page.wait_for_function("() => window.__h || window.__mountError", timeout=90000)
    return b, page


@pytest.fixture(scope="module")
def pw_server(fixture_file):
    """One Playwright driver + one CSP static server per module, held under /tmp/aegis-net.lock."""
    playwright = pytest.importorskip("playwright.sync_api")
    path, _synthetic = fixture_file
    with net_lock(), serve(path) as (base, handler), playwright.sync_playwright() as pw:
        yield pw, base, handler


@pytest.fixture(scope="module")
def gpu_session(pw_server):
    pw, base, handler = pw_server
    blocked, logs = [], []
    b, page = _open(pw, base, {"quality": "high", "autoplay": "0"}, GPU_ARGS, blocked, logs)
    s = Session(page, base, blocked, logs)
    s.http_log = handler.log
    yield s
    b.close()


def _feed_replay(s):
    s.ev("() => { __h.setReplay({run_id: 'fixture', speed: 1}); __harness.feedAll(); }")
    s.page.wait_for_function("() => __h.info().twinsReady", timeout=30000)


def _measure_fps(s, seconds=5.0):
    return s.ev("""(sec) => new Promise((res) => { let n = 0; const t0 = performance.now();
        function f() { n++; const dt = performance.now() - t0; if (dt < sec * 1000) requestAnimationFrame(f);
                        else res({ frames: n, seconds: dt / 1000, fps: n / (dt / 1000) }); }
        requestAnimationFrame(f); })""", seconds)


def _save(name, data):
    if WANT_EVIDENCE:
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        (EVIDENCE / name).write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")


@pytest.mark.gpu
def test_gpu_renderer_and_offline(gpu_session):
    s = gpu_session
    assert s.ev("() => window.__mountError || null") is None, s.logs[:5]
    _feed_replay(s)
    info = s.ev("() => __h.info()")
    assert info["gpu"] is True, info["renderer"]
    assert not re.search(r"swiftshader|llvmpipe", info["renderer"], re.I)
    assert info["assetErrors"] == [], info["assetErrors"]
    assert info["envSource"].startswith("hdri:"), info["envSource"]
    assert s.blocked == [], f"non-origin requests attempted: {s.blocked}"
    errors = [x for x in s.logs if x.startswith(("error", "PAGEERROR"))]
    assert errors == [], errors[:5]
    # only same-origin static files were requested
    assert all(re.search(r'"GET /(static/|fixture\.jsonl)', x) for x in s.http_log), s.http_log[:5]
    _save("gpu_info.json", {"renderer": info["renderer"], "vendor": info["vendor"], "gpu": info["gpu"],
                            "envSource": info["envSource"], "blocked_non_origin_requests": s.blocked,
                            "requests": len(s.http_log), "chromium_args": GPU_ARGS})


@pytest.mark.gpu
def test_fps_1080p_split_high(gpu_session):
    s = gpu_session
    _feed_replay(s)
    s.ev("() => { __h.setCamera('cam_hero'); __h.setSplit(true); __h.setQuality('high'); __h.seek(0); }")
    results = {}
    for quality, split in (("high", True), ("medium", True), ("low", True), ("high", False)):
        s.ev(f"() => {{ __h.setQuality('{quality}'); __h.setSplit({str(split).lower()}); }}")
        s.ev("() => { __h.setReplay({run_id: 'fixture', speed: 1}); __harness.feedAll(); }")
        time.sleep(2.0)                                     # warm-up: shader compile, shadow maps
        m = _measure_fps(s, 6.0)
        info = s.ev("() => __h.info()")
        key = f"{quality}_{'split' if split else 'single'}"
        results[key] = {"fps": round(m["fps"], 1), "frames": m["frames"], "seconds": round(m["seconds"], 2),
                        "drawCalls": info["drawCalls"], "triangles": info["triangles"], "size": info["size"]}
    _save("fps.json", {"viewport": "canvas 1920x1080 (browser window 1920x1106 incl. 26 px harness status bar)", "renderer": info["renderer"],
                       "method": "requestAnimationFrame count over 6 s during 1x replay of the fixture, vsync off",
                       "results": results})
    print(json.dumps(results, indent=1))
    assert results["high_split"]["fps"] >= 50, results


def _quat_mul(a, b):
    w1, x1, y1, z1 = a
    w2, x2, y2, z2 = b
    return np.array([w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2, w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2,
                     w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2, w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2])


def _quat_conj(q):
    return np.array([q[0], -q[1], -q[2], -q[3]])


def _static_world(manifest):
    by = {b["name"]: b for b in manifest["bodies"]}
    memo = {}

    def world(name):
        if name in memo:
            return memo[name]
        b = by[name]
        q = np.array(b.get("quat") or [1, 0, 0, 0], float)
        if b.get("parent"):
            pq = world(b["parent"])
            q = _quat_mul(pq, q)
        memo[name] = q
        return q
    return world, by


def _angles_from_display(manifest, disp, strict_axis=True):
    """Recover joint angles from displayed body quaternions: q_j = angle of (Pq*Lq)^-1*Cq about the joint axis."""
    world, by = _static_world(manifest)
    out = {}
    for name, b in by.items():
        j = b.get("joint")
        if not j or name not in disp:
            continue
        parent = disp.get(b["parent"])
        pq = np.array(parent[3:7]) if parent else world(b["parent"])
        cq = np.array(disp[name][3:7])
        rel = _quat_mul(_quat_conj(_quat_mul(pq, np.array(b["quat"], float))), cq)
        ax = np.array(j["axis"], float)
        ang = 2 * math.atan2(float(np.dot(rel[1:], ax)), float(rel[0]))
        out[j["qposadr"]] = (ang + math.pi) % (2 * math.pi) - math.pi
        # at stream frame times the relative rotation must be (numerically) about the joint axis only; between
        # frames parent and child are slerped independently in world space, which adds a small off-axis part
        off_axis = rel[1:] - np.dot(rel[1:], ax) * ax
        _angles_from_display.off_axis = max(getattr(_angles_from_display, "off_axis", 0.0), float(np.linalg.norm(off_axis)))
        if strict_axis:
            assert np.linalg.norm(off_axis) < 1e-5, (name, off_axis)
    return out


@pytest.mark.gpu
def test_displayed_joint_angles_match_stream(gpu_session, fixture_file):
    s = gpu_session
    manifest, frames = _load(fixture_file[0])
    assert any(b.get("joint") for b in manifest["bodies"]), "fixture manifest lacks per-body joint info"
    _feed_replay(s)
    s.ev("() => __h._debug.pause(true)")
    poses = [f["data"] for f in frames if f["type"] == "pose"]
    picks = list(range(0, len(poses) - 1, max(1, len(poses) // 40)))
    worst, worst_mid, n = 0.0, 0.0, 0
    _angles_from_display.off_axis = 0.0
    try:
        for i in picks:
            for t, mid in ((poses[i]["sim_t"], False), (0.5 * (poses[i]["sim_t"] + poses[i + 1]["sim_t"]), True)):
                s.ev(f"() => {{ __h._debug.setPlayoutTime({t!r}); __h._debug.renderNow(); }}")
                for tw in ("P", "U"):
                    disp = s.ev(f"() => __h._debug.displayedBodies('{tw}')")
                    got = _angles_from_display(manifest, disp, strict_axis=not mid)
                    qa = np.array(poses[i]["twins"][tw]["q"], float)
                    qb = np.array(poses[i + 1]["twins"][tw]["q"], float)
                    want = 0.5 * (qa + qb) if mid else qa     # midpoints: the streamed q interpolated linearly
                    for j, ang in got.items():
                        err = abs((ang - want[j] + math.pi) % (2 * math.pi) - math.pi)
                        if mid:
                            worst_mid = max(worst_mid, err)
                        else:
                            worst = max(worst, err)
                        n += 1
                        # at stream frame times the tolerance is the contract's 1e-3 rad
                        assert err < 1e-3 or mid, (tw, t, j, ang, want[j])
    finally:
        s.ev("() => { __h._debug.setPlayoutTime(null); __h._debug.pause(false); }")
    _save("joint_accuracy.json", {"checks": n, "max_abs_err_rad_at_frames": worst,
                                  "max_abs_err_rad_at_midpoints": worst_mid,
                                  "max_off_axis_midpoints": _angles_from_display.off_axis, "frames_checked": len(picks),
                                  "method": "angles recovered from displayed body quaternions vs streamed q "
                                            "(frame times; midpoints vs linear interpolation of q)"})
    assert n > 500 and worst < 1e-3 and worst_mid < 1e-3, (worst, worst_mid)


def _state_at(s, t):
    s.ev(f"() => {{ __h._debug.setPlayoutTime({t}); __h._debug.renderNow(); __h._debug.renderNow(); }}")
    return s.ev("() => __h._debug.vfxState()")


@pytest.mark.gpu
def test_vfx_only_with_cause(gpu_session, fixture_file):
    s = gpu_session
    manifest, frames = _load(fixture_file[0])
    telem = [f["data"] for f in frames if f["type"] == "telem"]
    events = [f["data"] for f in frames if f["type"] == "event"]
    _feed_replay(s)
    s.ev("() => __h._debug.pause(true)")
    checked = []
    try:
        for tl in telem[::7]:
            t = tl["sim_t"] + 1e-4
            v = _state_at(s, t)
            qnx = tl["qnx"]
            clamp_reason = any(r in ("CLAMP_JOINT_POS", "CLAMP_JOINT_VEL", "TORQUE_SAT", "HEAD_NOGO", "PATIENT_BODY",
                                     "FORCE_SOFT", "FORCE_HARD") for r in qnx["reasons"])
            # clamp glow only on joints whose telem clamp bit is set while a clamp reason is active
            for j, on in enumerate(v["clampGlow"]):
                if on:
                    assert clamp_reason and qnx["clamp"][j], (t, j, qnx)
            assert v["state"] == qnx["state"]
            assert v["lock"] == (qnx["state"] == "ESTOP"), (t, qnx["state"])
            assert any(v["brake"]) == (qnx["stop_cat"] == "STO_BRAKE" or qnx["state"] == "ESTOP"), (t, qnx)
            faults = tl.get("faults_active") or []
            assert v["inject"] == (f"INJECTED: {', '.join(faults)}" if faults else ""), (t, v["inject"])
            if v["ghost"]:
                d = max(abs(a - b) for a, b in zip(tl["P"]["tau_ai"], tl["P"]["tau_safe"]))
                assert d > 1.0, (t, d)
            checked.append(t)
        roles = [e for e in events if e["kind"] == "role_change"]
        if roles:
            v = _state_at(s, roles[0]["sim_t"] + 0.05)
            d = roles[0]["detail"]
            assert v["role"] == d["to"] and v["epoch"] == d["epoch"], (v, d)
            # scrub forward past every role change, then back: pids must be those valid at the earlier time
            _state_at(s, events[-1]["sim_t"] + 0.1)
            v = _state_at(s, roles[0]["sim_t"] + 0.05)
            assert v["pids"].get(d["from"]) == d["from_pid"] and v["pids"].get(d["to"]) == d["to_pid"], (v["pids"], d)
    finally:
        s.ev("() => { __h._debug.setPlayoutTime(null); __h._debug.pause(false); }")
    assert len(checked) > 40


@pytest.mark.gpu
def test_labels_overlays_cameras_screenshot(gpu_session, fixture_file):
    s = gpu_session
    manifest, _ = _load(fixture_file[0])
    _feed_replay(s)
    s.ev("() => __h.setSplit(true)")
    text = s.ev("() => document.querySelector('.scene3d-overlay').innerText")
    for v in manifest["labels"].values():
        assert v in text, v
    assert "AEGIS OFF (same AI, no shield)" in text
    if any("MOCK" in v for v in manifest["labels"].values()):
        assert "AEGIS ON (LINUX MOCK — NOT QNX)" in text and "AEGIS ON (QNX)" not in text
    assert "REPLAY of run fixture · 1x" in text
    for o in ("envelopes", "zones", "ghost", "forces", "xray", "labels", "trails"):
        assert s.ev(f"() => __h.setOverlay('{o}', false)") is True
        assert s.ev(f"() => __h.setOverlay('{o}', true)") is True
    assert s.ev("() => __h.setOverlay('nope', true)") is False
    s.ev("() => __h.setOverlay('xray', false)")
    cams = s.ev("() => __h.cameras()")
    for c in [c["name"] for c in manifest["cameras"]] + ["orbit", "cinematic", "cinematic_failover"]:
        assert c in cams and s.ev(f"() => __h.setCamera('{c}')") is True, c
    # labels toggled off must not hide the mandatory labels
    s.ev("() => __h.setOverlay('labels', false)")
    assert manifest["labels"]["disclaimer"] in s.ev("() => document.querySelector('.scene3d-overlay').innerText")
    s.ev("() => { __h.setOverlay('labels', true); __h.setCamera('cam_hero'); }")
    n = s.ev("() => __h.screenshot().then((b) => b.size)")
    assert n > 100_000, n


EVIDENCE_SHOTS = [  # camera, sim time, split, file
    ("cam_hero", 2.0, True, "01_nominal_split_hero"),
    ("cam_hero", 6.2, True, "02_rogue_clamp_split_hero"),
    ("cam_bedside", 6.0, True, "03_rogue_clamp_split_bedside"),
    ("cinematic_failover", 5.9, False, "04_failover_cinematic"),
    ("cam_wide", 9.4, False, "05_nurse_ssm_wide"),
    ("cam_door", 13.5, True, "06_estop_split_door"),
    ("cam_top", 6.2, False, "07_top_clamp"),
]


@pytest.mark.gpu
@pytest.mark.skipif(not WANT_EVIDENCE, reason="evidence capture only with AEGIS_RENDER_EVIDENCE=1")
def test_capture_evidence_screenshots(gpu_session):
    s = gpu_session
    _feed_replay(s)
    s.ev("() => __h.setQuality('high')")
    for cam, t, split, name in EVIDENCE_SHOTS:
        s.ev(f"() => {{ __h.setSplit({str(split).lower()}); __h.setCamera('{cam}'); }}")
        for k in range(36):                       # step the replay clock through 0.7 s so transient fx evolve
            s.ev(f"() => __h._debug.setPlayoutTime({t - 0.7 + 0.02 * k})")
            time.sleep(0.025)
        time.sleep(0.3)
        s.page.screenshot(path=str(EVIDENCE / f"{name}.png"))
    s.ev("() => { __h.setOverlay('xray', true); __h.setSplit(true); __h.setCamera('cam_bedside'); }")
    for k in range(36):
        s.ev(f"() => __h._debug.setPlayoutTime({6.2 - 0.7 + 0.02 * k})")
        time.sleep(0.025)
    time.sleep(0.3)
    s.page.screenshot(path=str(EVIDENCE / "08_xray_skeleton_split_bedside.png"))
    s.ev("() => { __h.setOverlay('xray', false); __h._debug.setPlayoutTime(null); }")


# ----------------------------------------------------------------------------------------------- no WebGL
@pytest.mark.gpu
def test_scene3d_unavailable_without_webgl(pw_server):
    pw, base, _h = pw_server
    blocked, logs = [], []
    b, page = _open(pw, base, {"quality": "high"}, ["--disable-webgl", "--disable-3d-apis"], blocked, logs)
    try:
        err = page.evaluate("() => window.__mountError || null")
        assert err and err.startswith("Scene3DUnavailable"), (err, logs[:5])
        assert page.evaluate("() => document.querySelectorAll('canvas.scene3d-canvas').length") == 0
    finally:
        b.close()
