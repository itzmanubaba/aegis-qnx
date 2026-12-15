#!/usr/bin/env python3
"""Record one AEGIS-QNX demo take and judge it.

    # self-contained rehearsal on the Linux mock (any stream; takes the net lock itself):
    python demo/record_demo.py --dry-run --target mock
    # several takes under one lock hold:
    flock /tmp/aegis-net.lock env AEGIS_NET_LOCK_HELD=1 sh -c 'python demo/record_demo.py --dry-run --target mock; ...'
    # the real take against the QNX guest (integrator only; `make demo-video`):
    source scripts/qnx_env.sh && python demo/record_demo.py --target qnx
    # then the final cut:
    python demo/edit_take.py demo/out/takes/<run_id>_GOOD

What a take is:
  * headless Chromium with GPU flags; the WebGL renderer string is read and a software renderer
    (SwiftShader/llvmpipe) rejects the take (3D2-01, 3D3-01); the string is kept in the verdict;
  * a storyboard (aegisdemo/storyboard_v1.py for the shipped v1 stack — variant B — or the contract
    v2 storyboard when the v2 dashboard is running); a beat whose dependency is missing is dropped;
  * every beat ends in gates on observed deltas; global gates are evaluated after the last recorded
    frame (DEMO2-01); the take is GOOD only if every exercised gate held and no negative control was
    inconclusive;
  * every take is archived under demo/out/takes/<run_id>_{GOOD|REJECTED}/ (both kept, DEMO1-04) with
    manifest.json, verdict.json, timeline, raw transcripts of every target command, server events,
    60 Hz telemetry and the raw video; small files are mirrored to codelab/evidence/demo/<run_id>/.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import platform
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "demo"))
sys.path.insert(0, str(ROOT / "host_sim"))

from aegisdemo import cards, verdict as V  # noqa: E402
from aegisdemo.clients import Unsupported, V1Client, detect  # noqa: E402
from aegisdemo.engine import Director, Sampler, Take  # noqa: E402
from aegisdemo.templating import TemplateError, render  # noqa: E402
from aegisdemo.terminal import MockTerminal, QnxTerminal  # noqa: E402

OUT = ROOT / "demo" / "out" / "takes"
EVID = ROOT / "codelab" / "evidence" / "demo"
NET_LOCK = "/tmp/aegis-net.lock"
EVIDENCE_LOCK = os.environ.get("AEGIS_EVIDENCE_LOCK", "/tmp/aegis-evidence.lock")
GPU_ARGS = ["--use-angle=vulkan", "--enable-features=Vulkan", "--ignore-gpu-blocklist"]
SOFTWARE_GL = ("swiftshader", "llvmpipe", "software", "softpipe")
REPLAY_SPEED = 0.25
SMALL_EVIDENCE = ("verdict.json", "manifest.json", "timeline.json", "transcript.json", "actions.json",
                  "events_server.json", "sampler_edges.json")


# ------------------------------------------------------------------------------ helpers
def git_info() -> dict:
    def g(*a):
        return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    sha = g("rev-parse", "HEAD")
    dirty = bool(g("status", "--porcelain", "--untracked-files=no"))
    return {"sha": sha, "sha7": sha[:7], "dirty": dirty, "branch": g("rev-parse", "--abbrev-ref", "HEAD")}


def make_run_id(git: dict) -> str:
    return (time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + f"_{git['sha7']}{'-dirty' if git['dirty'] else ''}"
            + f"_{secrets.token_hex(2)}")


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def free_port(kind: int, lo: int | None = None, hi: int | None = None) -> int:
    rng = range(lo, hi + 1) if lo else [0]
    for p in rng:
        s = socket.socket(socket.AF_INET, kind)
        try:
            s.bind(("127.0.0.1", p))
            return s.getsockname()[1]
        except OSError:
            continue
        finally:
            s.close()
    raise RuntimeError("no free port")


def wait_http(url: str, timeout: float = 60.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            urllib.request.urlopen(url, timeout=2).read()
            return
        except OSError:
            time.sleep(0.25)
    raise RuntimeError(f"dashboard did not come up at {url}")


@contextlib.contextmanager
def flock(path: str, exclusive: bool = True):
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    t0 = time.monotonic()
    fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
    try:
        yield round(time.monotonic() - t0, 2)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def host_info() -> dict:
    gpus = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], capture_output=True,
                          text=True).stdout.split("\n") if shutil.which("nvidia-smi") else []
    cpu = next((ln.split(":", 1)[1].strip() for ln in Path("/proc/cpuinfo").read_text().splitlines()
                if ln.startswith("model name")), "?")
    return {"cpus": os.cpu_count(), "cpu_model": cpu, "gpus": [g for g in gpus if g], "uname": platform.uname()._asdict()}


def gpu_compute_apps() -> str:
    if not shutil.which("nvidia-smi"):
        return ""
    return subprocess.run(["nvidia-smi", "--query-compute-apps=gpu_bus_id,pid,process_name,used_memory",
                           "--format=csv"], capture_output=True, text=True).stdout


# ------------------------------------------------------------------------------ stack
class Stack:
    """The dashboard (+ mock stack) this take records. Own process group; killed by pgid."""

    def __init__(self, args, take_dir: Path) -> None:
        self.args, self.take_dir = args, take_dir
        self.proc: subprocess.Popen | None = None
        self.mock_dir: Path | None = None
        self.log = None
        self.base = args.base
        self.holdover_ms = args.holdover_ms if args.target == "mock" else None

    def start(self) -> str:
        if self.base:
            return self.base
        py = sys.executable
        port = self.args.dash_port or free_port(socket.SOCK_STREAM, 8100, 8199)
        env = dict(os.environ)
        cmd = [py, str(ROOT / "host_sim" / "dashboard_server.py"), "--port", str(port), "--backend", self.args.backend]
        if self.args.target == "mock":
            r = subprocess.run(["make", "-C", str(ROOT / "qnx_target"), "host"], capture_output=True, text=True)
            if r.returncode:
                raise RuntimeError(f"make -C qnx_target host failed:\n{r.stdout[-1500:]}{r.stderr[-1500:]}")
            self.mock_dir = Path(tempfile.mkdtemp(prefix="aegis_demo_mock_"))
            env["AEGIS_MOCK_DIR"] = str(self.mock_dir)
            env["AEGIS_MOCK_UDP_PORT"] = str(free_port(socket.SOCK_DGRAM))
            cmd += ["--target", "mock", "--start-mock", "--holdover-ms", str(self.args.holdover_ms)]
        else:
            for var in ("QNX_SSH_PORT", "QNX_HOST_UDP_PORT", "AEGIS_DRIVE_TIMEOUT_MS"):
                if var not in os.environ:
                    raise RuntimeError(f"{var} not set: source scripts/qnx_env.sh (integrator only)")
            cmd += ["--target", "qnx", "--plant-port", os.environ["QNX_HOST_UDP_PORT"],
                    "--drive-timeout-ms", os.environ["AEGIS_DRIVE_TIMEOUT_MS"]]
        self.log = open(self.take_dir / "dashboard_server.log", "w")
        self.proc = subprocess.Popen(cmd, stdout=self.log, stderr=subprocess.STDOUT, env=env, cwd=str(ROOT),
                                     start_new_session=True)
        self.base = f"http://127.0.0.1:{port}"
        wait_http(self.base + "/api/config", 90)
        self.cmdline = cmd
        return self.base

    def stop(self) -> dict:
        info = {}
        if self.proc:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.proc.pid, signal.SIGTERM)     # uvicorn lifespan stops the mock stack
            try:
                self.proc.wait(20)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
                self.proc.wait(5)
            info["dashboard_exit"] = self.proc.returncode
        if self.log:
            self.log.close()
        if self.mock_dir:
            # anything still holding the mock dir is ours: report it (read /proc; never pgrep/pkill -f)
            info["mock_leftovers"] = _procs_mentioning(str(self.mock_dir))
            shutil.copytree(self.mock_dir, self.take_dir / "mock_target_files",
                            ignore=shutil.ignore_patterns("dev"), dirs_exist_ok=True)
            shutil.rmtree(self.mock_dir, ignore_errors=True)
        return info



def _procs_mentioning(needle: str) -> list[str]:
    """'<pid> <cmdline>' for live processes whose command line contains `needle` (read-only /proc scan)."""
    out = []
    for d in Path("/proc").iterdir():
        if not d.name.isdigit() or int(d.name) == os.getpid():
            continue
        try:
            cmd = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
        except OSError:
            continue
        if needle in cmd:
            out.append(f"{d.name} {cmd}")
    return out

# ------------------------------------------------------------------------------ browser
def probe_renderer(browser) -> dict:
    pg = browser.new_page()
    pg.set_content("<canvas id=c></canvas>")
    r = pg.evaluate("""() => { const gl = document.getElementById('c').getContext('webgl2');
        if (!gl) return {renderer: null, vendor: null};
        const e = gl.getExtension('WEBGL_debug_renderer_info');
        return {renderer: gl.getParameter(e ? e.UNMASKED_RENDERER_WEBGL : gl.RENDERER),
                vendor: gl.getParameter(e ? e.UNMASKED_VENDOR_WEBGL : gl.VENDOR)}; }""")
    pg.close()
    r["software"] = r["renderer"] is None or any(s in str(r["renderer"]).lower() for s in SOFTWARE_GL)
    return r


# ------------------------------------------------------------------------------ the take
def play(take: Take, sb, ctx: dict) -> list:
    gates: list = []
    total = sum(1 for b in sb.beats if not b.missing(ctx["features"]))
    n = 0
    status = [{"id": b.id, "title": b.title, "status": "drop" if b.missing(ctx["features"]) else "todo"}
              for b in sb.beats]
    take.director("timeline", status)
    for b in sb.beats:
        miss = b.missing(ctx["features"])
        vb = {"id": b.id, "title": b.title, "replay_after": b.replay_after, "planned_t": b.t, "planned_end": b.end}
        ctx["beats"].append(vb)
        if miss:
            vb.update(status="dropped", drop_reason=f"missing: {', '.join(miss)}")
            take.note("beat_dropped", beat=b.id, missing=miss)
            continue
        take.at(b.t)
        n += 1
        vb["status"] = "played"
        vb["t_start"] = round(take.t(), 3)
        take.note("beat_start", beat=b.id)
        take.director("segment", n, total, b.title)
        take.director("beatStatus", b.id, "now")
        vctx = {"verdict": {"facts": ctx["facts"]}}
        try:
            take.director("caption", render(b.live_kicker, vctx), render(b.live_caption, vctx), render(b.live_sub, vctx))
        except TemplateError as exc:
            take.director("caption", b.live_kicker, "", "")
            take.note("caption_missing", beat=b.id, missing=str(exc))
        if b.id == ctx.get("card_beat"):
            prov = provisional(ctx, gates, take)
            take.director("card", cards.card_data(prov, provisional=True))
        try:
            gates += b.run(take, ctx) if b.run else []
        except Exception as exc:  # a crashed beat is a failed gate, never a silent skip
            gates.append(V.gate(f"G-{b.id}-ran", f"Beat {b.id} ran to completion", b.id, False, "exception",
                                f"{type(exc).__name__}: {exc}", "no exception", evidence="timeline.json"))
            take.note("beat_crash", beat=b.id, error=traceback.format_exc()[-2000:])
        vb["t_end_observed"] = round(take.t(), 3)
        take.at(b.end)
        vb["t_end"] = round(take.t(), 3)
        take.director("beatStatus", b.id, "done")
    return gates


def provisional(ctx: dict, gates: list, take: Take) -> dict:
    c = take.counters()
    extra = base_extra(ctx, c)
    return V.build(ctx["run_id"], gates + global_gates(ctx, ctx["first"], c, take, final=False), extra)


def base_extra(ctx: dict, last: dict) -> dict:
    m = ctx["measured"]
    dt = ctx["facts"]["dt_s"]
    sc = {"unprotected_violation_steps": last.get("raw_violation_steps"),
          "protected_violation_steps": last.get("qnx_violation_steps"),
          "unprotected_crashes": last.get("raw_crashes"),
          "protected_min_limit_distance_rad": last.get("qnx_min_limit_distance")}
    if "cold_open" in m:
        sc["protected_cold_open_s"] = round(m["cold_open"]["protected_violation_steps"] * dt, 3)
    if "freeze" in m:
        sc["protected_freeze_s"] = round(m["freeze"]["protected_violation_steps"] * dt, 3)
    return {"kind": "demo_take", "storyboard": ctx["storyboard"], "target": ctx["facts"]["target_kind"],
            "facts": ctx["facts"], "measured": m, "scoreboard": sc, "beats": ctx["beats"],
            "renderer": ctx.get("renderer"), "git": ctx["git"], "card_beat": ctx.get("card_beat")}


def global_gates(ctx: dict, first: dict, last: dict, take: Take, final: bool) -> list:
    g = []
    d = lambda k: (last.get(k) or 0) - (first.get(k) or 0)  # noqa: E731
    raw_total = d("raw_violation_steps")
    g.append(V.gate("G-ALL-protected", "Protected arm: zero joint-limit violation steps over the whole take", None,
                    d("qnx_violation_steps") == 0, "qnx_violation_steps (take)", d("qnx_violation_steps"), "== 0",
                    0, V.NegativeControl("NC-ALL-unprotected", {"raw_violation_steps": raw_total}, raw_total > 0),
                    contract_ref="I1"))
    g.append(V.gate("G-ALL-no-drive-fallback", "QNX side always in control: plant brake fallback never used"
                    + (" (incl. after the card)" if final else ""), None, d("drive_fallback_ticks") == 0,
                    "drive_fallback_ticks (take)", d("drive_fallback_ticks"), "== 0", contract_ref="I8"))
    steps, rep = d("steps"), d("replies")
    ratio = round(rep / steps, 4) if steps else None
    g.append(V.gate("G-ALL-reply-ratio", "Safe-torque replies per plant packet over the take", None,
                    None if ratio is None else ratio >= 0.95, "replies / steps", {"replies": rep, "steps": steps,
                    "ratio": ratio}, ">= 0.95", 0.95, contract_ref="I20",
                    note="v1 counts all states; HONESTY3-01"))
    lc, lm = d("t_lockstep_checks"), d("t_lockstep_mismatch")
    g.append(V.gate("G-ALL-lockstep", "Shadow cross-check: zero mismatches, checks increasing", None,
                    lm == 0 and lc > 0, "lockstep deltas", {"checks": lc, "mismatches": lm}, "mismatch 0, checks > 0",
                    contract_ref="I12"))
    g.append(V.gate("G-ALL-target-limit-counter", "Target's own joint-limit violation counter unchanged", None,
                    d("t_limit_violations") == 0, "status limit_violations delta", d("t_limit_violations"), "== 0"))
    g.append(V.gate("G-ALL-final-primary", "Take ends with a PRIMARY in control", None,
                    last.get("t_active_role") == "PRIMARY", "status active_role", last.get("t_active_role"), "PRIMARY"))
    ev = take.client.events(0)
    noctl = [e for e in ev if "NO ACTIVE" in e.get("msg", "") and e.get("run", 0) != -1]
    g.append(V.gate("G-ALL-no-active-controller", "No NO-ACTIVE-CONTROLLER audit during the take", None,
                    not noctl, "audit events", [e.get("msg") for e in noctl], "none", contract_ref="I22",
                    evidence="events_server.json"))
    r = ctx.get("renderer")
    g.append(V.gate("G-ALL-gpu-webgl", "Recorder's WebGL ran on a GPU (no software renderer)", None,
                    None if r is None else not r["software"], "UNMASKED_RENDERER_WEBGL",
                    None if r is None else r["renderer"], "not SwiftShader/llvmpipe",
                    note="--no-video takes have no browser" if r is None else None))
    if ctx["facts"]["target_kind"] != "qnx":
        shown = ctx.get("mock_label_shown")
        g.append(V.gate("G-ALL-mock-label", "Mock take carries the LINUX MOCK TARGET — NOT QNX label on screen",
                        None, shown, "chip text read back from the page", ctx.get("chip_text"), "contains NOT QNX"))
    if final and ctx.get("video_sync") is not None:
        sy = ctx["video_sync"]
        ok = sy["offset_s"] is not None and (sy["spread_s"] or 0) <= 0.2
        g.append(V.gate("G-ALL-video-sync", "Take clock located in the video (beat starts agree within 0.2 s)", None,
                        ok, "segment-label change offsets", {"offset_s": sy["offset_s"], "spread_s": sy["spread_s"]},
                        "spread <= 0.2 s", 0.2))
    if final:
        g.append(V.gate("G-ALL-page-errors", "Director/dashboard pages raised no JavaScript errors", None,
                        None if ctx.get("page_errors") is None else not ctx["page_errors"], "pageerror events",
                        ctx.get("page_errors"), "none"))
        g.append(V.gate("G-ALL-sampler", "Telemetry sampler covered the take", None,
                        take.sampler is not None and take.sampler.samples >= 10 * ctx["take_end_s"],
                        "samples / errors", {"samples": take.sampler.samples if take.sampler else 0,
                                             "errors": take.sampler.errors if take.sampler else None,
                                             "take_s": ctx["take_end_s"]}, ">= 10 Hz average"))
    return g


def record(args) -> int:
    git = git_info()
    run_id = make_run_id(git)
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = OUT / f".tmp_{run_id}"
    tmp.mkdir()
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    print(f"[demo] take {run_id} -> {tmp}", flush=True)
    lock_path = NET_LOCK if args.target == "mock" else EVIDENCE_LOCK
    ctx: dict = {"run_id": run_id, "git": git, "measured": {}, "beats": [], "page_errors": None}
    stack_info: dict = {}
    video_raw = None
    held = os.environ.get("AEGIS_NET_LOCK_HELD") == "1" and args.target == "mock"
    with (contextlib.nullcontext("held by caller") if held else flock(lock_path)) as waited:
        print(f"[demo] {lock_path}: {waited if held else f'acquired after {waited} s'}", flush=True)
        stack = Stack(args, tmp)
        try:
            base = stack.start()
            client = detect(base)
            ctx["api"] = client.api
            ctx["features"] = client.features()
            if client.api == "v2":
                from aegisdemo import storyboard_v2 as SBM
            else:
                from aegisdemo import storyboard_v1 as SBM
            sb = SBM.storyboard()
            if args.storyboard_scale != 1.0:
                for b in sb.beats:
                    b.t, b.end = b.t * args.storyboard_scale, b.end * args.storyboard_scale
                sb.total *= args.storyboard_scale
            ctx["storyboard"] = sb.name
            ctx["card_beat"] = sb.beats[-1].id
            client.reset_counters()
            if isinstance(client, V1Client):
                client.sim_reset()
            time.sleep(1.0)
            term = (MockTerminal(stack.mock_dir, time.monotonic) if args.target == "mock"
                    else QnxTerminal(__import__("target").QnxSshTarget(), time.monotonic))
            ctx["gpu_apps_before"] = gpu_compute_apps()
            if args.no_video:
                ctx["renderer"] = None
                ctx["page_errors"] = None
                result = run_take(args, client, Director(None), term, tmp, sb, SBM, stack, ctx)
            else:
                from playwright.sync_api import sync_playwright
                with sync_playwright() as p:
                    browser = p.chromium.launch(args=GPU_ARGS)
                    ctx["renderer"] = probe_renderer(browser)
                    print(f"[demo] WebGL renderer: {ctx['renderer']['renderer']}", flush=True)
                    vdir = tmp / "video_tmp"
                    bctx = browser.new_context(viewport={"width": 1920, "height": 1080}, record_video_dir=str(vdir),
                                               record_video_size={"width": 1920, "height": 1080})
                    t_page = time.monotonic()
                    page = bctx.new_page()
                    errors: list[str] = []
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    ctx["page_errors"] = errors
                    page.goto((ROOT / "demo" / "director.html").as_uri())
                    page.evaluate("([u, t]) => director.load(u, t)", [base + "/", term.title])
                    page.frame_locator("#dash").locator("#statePill" if client.api == "v1" else "#statePill").wait_for(
                        timeout=30000)
                    result = run_take(args, client, Director(page), term, tmp, sb, SBM, stack, ctx, t_page=t_page)
                    t_close = time.monotonic()
                    video = page.video.path() if page.video else None
                    bctx.close()
                    browser.close()
                    if video:
                        video_raw = tmp / "raw.webm"
                        Path(video).replace(video_raw)
                        shutil.rmtree(vdir, ignore_errors=True)
                        dur = json.loads(subprocess.run(
                            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json",
                             str(video_raw)], capture_output=True, text=True).stdout)["format"]["duration"]
                        from aegisdemo import sync
                        starts = [(b["id"], b["t_start"]) for b in ctx["beats"] if b["status"] == "played"]
                        result["video"] = {"file": "raw.webm", "duration_s": float(dur),
                                           "offset_est_page_s": round(result["t0_mono"] - t_page, 3),
                                           "offset_est_end_s": round(float(dur) - (t_close - result["t0_mono"]), 3),
                                           "sync": sync.measure(video_raw, starts[1:])}
            # the verdict is closed after the last recorded frame (browser closed), while the stack still runs
            ctx["video_sync"] = (result.get("video") or {}).get("sync")
            result["final_gates"] = global_gates(ctx, ctx["first"], result["last"], result["take"], final=True)
            try:
                result["events"] = client.events(0)
            except Exception as exc:  # noqa: BLE001 - kept as the evidence file's content
                result["events"] = {"error": str(exc)}
        except BaseException:
            (tmp / "error.txt").write_text(traceback.format_exc())
            stack_info = stack.stop()
            tmp.rename(OUT / f"{run_id}_REJECTED")
            print(f"[demo] take aborted; kept as {OUT / (run_id + '_REJECTED')}", file=sys.stderr)
            raise
        stack_info = stack.stop()
    try:
        return finalize(args, ctx, result, tmp, run_id, started, stack, stack_info, video_raw)
    except BaseException:
        if tmp.exists():
            (tmp / "error.txt").write_text(traceback.format_exc())
            tmp.rename(OUT / f"{run_id}_REJECTED")
        raise


def run_take(args, client, director, term, tmp, sb, SBM, stack, ctx, t_page=None) -> dict:
    take = Take(client=client, director=director, terminal=term, out_dir=tmp, pace=args.pace)
    labels = client.labels()
    chip_kind = "qnx" if client.target_kind() == "qnx" else "mock"
    director("chips", [{"text": labels.get("target"), "kind": chip_kind}, {"text": labels.get("physics")},
                       {"text": labels.get("policy")}, {"text": f"Recorded live · raw take · run {ctx['run_id']}"}])
    director("disclaimer", labels.get("disclaimer"))
    ctx["chip_text"] = director.query("document.getElementById('chips').textContent")
    ctx["mock_label_shown"] = None if ctx["chip_text"] is None else "NOT QNX" in ctx["chip_text"]
    # pre-roll: the screencast lags the DOM by a few frames; without this the first frame of the cut
    # (take t = 0) can still lack the labels set just above
    director.wait(1.0)
    take.t0 = time.monotonic()
    take.sampler = Sampler(client.__class__(client.base), take.t, tmp)
    take.sampler.start()
    first = take.counters()
    ctx["first"] = first
    ctx["facts"] = SBM.facts(client, first, stack.holdover_ms)
    ctx["facts"]["replay_speed"] = REPLAY_SPEED
    ctx["facts"]["run_id"] = ctx["run_id"]
    gates = play(take, sb, ctx)
    take.at(sb.total)
    last = take.counters()
    take.sampler.stop()
    ctx["take_end_s"] = round(take.t(), 3)
    return {"take": take, "gates": gates, "last": last, "t0_mono": take.t0, "take_end_s": round(take.t(), 3)}


def finalize(args, ctx, result, tmp, run_id, started, stack, stack_info, video_raw) -> int:
    take: Take = result["take"]
    gates = result["gates"] + result["final_gates"]
    extra = base_extra(ctx, result["last"])
    vid = result.get("video")
    extra.update({"take_end_s": result["take_end_s"], "video": vid,
                  "video_offset_s": vid["sync"]["offset_s"] if vid else None,
                  "sampler": {"samples": take.sampler.samples, "errors": take.sampler.errors,
                              "fallback_events": take.sampler.fallback_events},
                  "dry_run": args.dry_run, "pace": args.pace, "api": ctx["api"],
                  "features": ctx["features"], "stack": stack_info,
                  "status_first": {k: v for k, v in ctx["first"].items() if k.startswith("t_")},
                  "status_last": {k: v for k, v in result["last"].items() if k.startswith("t_")}})
    verdict = V.build(run_id, gates, extra)
    status = V.take_status(verdict)
    (tmp / "verdict.json").write_text(V.dumps(verdict))
    (tmp / "timeline.json").write_text(json.dumps(take.timeline, indent=1) + "\n")
    (tmp / "transcript.json").write_text(json.dumps(take.transcript, indent=1) + "\n")
    (tmp / "actions.json").write_text(json.dumps(take.actions, indent=1, default=str) + "\n")
    (tmp / "sampler_edges.json").write_text(json.dumps(take.sampler.edges, indent=1) + "\n")
    (tmp / "events_server.json").write_text(json.dumps(result["events"], indent=1) + "\n")
    (tmp / "gpu_apps.txt").write_text("before take:\n" + ctx.get("gpu_apps_before", "") +
                                      "\nafter take:\n" + gpu_compute_apps())
    final_dir = OUT / f"{run_id}_{status}"
    manifest = {
        "schema": "aegis.evidence.v2", "run_id": run_id, "stream": "demo", "kind": "demo",
        "started_utc": started, "ended_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "git_sha": ctx["git"]["sha"], "git_dirty": ctx["git"]["dirty"], "cmdline": sys.argv,
        "host": host_info(), "target": "qnx" if verdict["target"] == "qnx" else "linux-mock",
        "robot": "planar2" if ctx["api"] == "v1" else None, "scenario": ctx["storyboard"], "seed": 0,
        "model": {"name": "pd_reference" if ctx["api"] == "v1" else None, "sha256": None,
                  "scripted": ctx["api"] == "v1"},
        "dashboard_cmdline": getattr(stack, "cmdline", None),
        "outputs": [{"path": p.name, "sha256": sha256(p), "bytes": p.stat().st_size}
                    for p in sorted(tmp.iterdir()) if p.is_file()],
        "take_dir": str(final_dir.relative_to(ROOT)), "result": verdict["result"], "verdict": "verdict.json",
        "notes": "demo take; big files (raw.webm, telemetry.jsonl, trajectory.jsonl) stay in demo/out (gitignored)",
    }
    (tmp / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    tmp.rename(final_dir)
    if not args.no_evidence:
        ev = EVID / (run_id if status == "GOOD" else f"{run_id}_FAILED")
        ev.mkdir(parents=True, exist_ok=True)
        for name in SMALL_EVIDENCE:
            if (final_dir / name).exists():
                shutil.copy2(final_dir / name, ev / name)
        if status == "GOOD":
            (EVID / "latest").write_text(run_id + "\n")
    print(f"\n=== take {run_id}: {verdict['summary']['text']} -> {verdict['result']} ({status}) ===")
    for g in verdict["invariants"]:
        print(f"  [{g['status']:>13}] {g['id']}: {g['name']}  observed={json.dumps(g['observed'], default=str)[:110]}")
    print(f"archived: {final_dir}")
    return 0 if status == "GOOD" else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", choices=["mock", "qnx"], default="qnx")
    ap.add_argument("--dry-run", action="store_true",
                    help="rehearsal: self-contained (starts its own mock stack + dashboard); the take is labelled")
    ap.add_argument("--no-video", action="store_true", help="drive and judge the storyboard without a browser")
    ap.add_argument("--pace", choices=["film", "fast"], default="film",
                    help="film: hold each beat to its storyboard time; fast: run beats back to back (tests)")
    ap.add_argument("--storyboard-scale", type=float, default=1.0, help=argparse.SUPPRESS)
    ap.add_argument("--base", help="attach to an already running dashboard instead of starting one")
    ap.add_argument("--dash-port", type=int, default=0)
    ap.add_argument("--backend", choices=["mujoco", "rk4"], default="mujoco")
    ap.add_argument("--holdover-ms", type=int, default=3000)
    ap.add_argument("--no-evidence", action="store_true", help="do not mirror into codelab/evidence/demo")
    args = ap.parse_args()
    if args.target == "qnx" and args.dry_run:
        print("--dry-run is the mock rehearsal; the QNX take is the integrator's `make demo-video`", file=sys.stderr)
        return 2
    try:
        return record(args)
    except Unsupported as exc:
        print(f"[demo] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
