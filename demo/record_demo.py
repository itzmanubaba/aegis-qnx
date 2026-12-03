#!/usr/bin/env python3
"""Record the AEGIS-QNX demo video against the live QNX OS 8.0 guest.

    make demo-video            (sources scripts/qnx_env.sh, then runs this script)

The director page (demo/director.html) shows the live dashboard, a terminal of real
commands run on the QNX guest, and captions that follow the storyboard in AGENT_SPEC.md.
Every beat waits on an observed state change (role SHADOW, role PRIMARY, WATCHDOG seen),
not on a guess. The run ends with demo/out/demo_run.json; the script exits non-zero if any
functional-safety invariant failed, so a video that shows a violation is never mistaken
for a good take.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "host_sim"))

from playwright.sync_api import Page, sync_playwright  # noqa: E402

from plant_bridge import check  # noqa: E402
from target import QnxSshTarget  # noqa: E402

OUT = ROOT / "demo" / "out"
REPO_URL = "github.com/manvendersingh21/aegis-qnx"
STATUS_FIELDS = ("platform", "state", "active_role", "ticks", "primary_pid", "shadow_pid", "shadow_active",
                 "clamp_events", "watchdog_events", "failover_count", "respawn_count", "crc_rejects",
                 "lockstep_checks", "lockstep_mismatch", "limit_violations")
PRIMITIVES = (
    ("resmgr_attach", "native resource manager: /dev/aegis/{status,estop,cmd}"),
    ("MsgReceivePulse", "1 kHz loop on timer_create + SIGEV_PULSE_INIT pulses"),
    ("SCHED_SPORADIC", "priority 60 safety supervisor, CPU runmask pinning"),
    ("PTHREAD_PRIO_INHERIT", "priority-inheritance mutex in the resource manager"),
    ("shm_open", "seqlock state mirror in /dev/shmem for the N+1 shadow"),
    ("posix_spawn", "clean primary respawn after holdover"),
    ("slog2f", "SLOG2_CRITICAL failover audit trail (slog2info)"),
    ("io-sock", "CRC32-checked UDP control channel"),
)


class Demo:
    def __init__(self, page: Page, base: str, target: QnxSshTarget) -> None:
        self.page, self.base, self.target = page, base, target
        self.frame = page.frame_locator("#dash")
        self.t0 = time.monotonic()
        self.log: list[dict] = []
        self.status_before = target.status()
        self.fallbacks: list[dict] = []
        self._stop = threading.Event()
        self._sampler = threading.Thread(target=self._sample_fallbacks, daemon=True)
        self._sampler.start()

    def _sample_fallbacks(self) -> None:
        """Timestamp every drive-fallback increment so a rejected take says when it failed."""
        last = 0
        while not self._stop.wait(0.05):
            try:
                n = self.state()["metrics"]["drive_fallback_ticks"]
            except OSError:
                continue
            if n != last:
                self.fallbacks.append({"t": round(time.monotonic() - self.t0, 2), "drive_fallback_ticks": n,
                                       "during": self.log[-1] if self.log else None})
                last = n

    # ---------------------------------------------------------------- plumbing
    def api(self, path: str, method: str = "GET") -> dict:
        req = urllib.request.Request(self.base + path, method=method)
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)

    def state(self) -> dict:
        return self.api("/api/state")

    def at(self, t: float) -> None:
        """Pace the narration: hold until t seconds into the take (no-op if already later)."""
        remaining = self.t0 + t - time.monotonic()
        if remaining > 0:
            self.page.wait_for_timeout(int(remaining * 1000))

    def wait_for(self, what: str, pred, timeout: float = 30.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            st = self.state()
            if pred(st):
                self.log.append({"t": round(time.monotonic() - self.t0, 2), "observed": what})
                return st
            self.page.wait_for_timeout(50)
        raise RuntimeError(f"demo: timed out waiting for {what}")

    def js(self, expr: str, *args) -> None:
        self.page.evaluate(f"(a) => director.{expr}(...a)", list(args))

    def caption(self, kicker: str, text: str, sub: str = "") -> None:
        self.js("caption", kicker, text, sub)

    def qnx(self, cmd: str, transform=None) -> str:
        """Run cmd on the QNX guest and show exactly that command and its output."""
        self.js("cmd", cmd)
        self.log.append({"t": round(time.monotonic() - self.t0, 2), "qnx": cmd})
        out = self.target.run(cmd, timeout=60)
        self.js("out", transform(out) if transform else out)
        return out

    def click(self, button: str, route: str) -> dict:
        """Press a dashboard button through its own onclick handler. A pointer click can't be
        used: the dashboard is a CSS-scaled cross-origin iframe, so hit-testing misses."""
        btn = self.frame.locator(f"#{button}")
        with self.page.expect_response(lambda r: route in r.url, timeout=60000) as resp:
            btn.focus()
            btn.dispatch_event("click")
        body = resp.value.json()
        self.log.append({"t": round(time.monotonic() - self.t0, 2), "clicked": button, "ok": body.get("ok", True)})
        return body

    # ---------------------------------------------------------------- storyboard
    def run(self) -> dict:
        d = self
        d.js("segment", "<b>1 / 5</b> · The problem")
        d.caption("The problem", "AI robot policies stutter and spike. The safety layer has to keep the arm inside "
                  "its limits whatever the policy does.",
                  "Left: AI torque goes straight to the motors. Right: the same torque passes through AEGIS-QNX on QNX OS 8.0.")
        d.qnx("uname -a")
        d.qnx("pidin | grep -E 'aegis_resmgr|safety_supervisor|shadow_controller'")
        d.at(25)

        d.js("segment", "<b>2 / 5</b> · Normal operation")
        d.caption("Normal operation", "A 1 kHz kernel-timer pulse loop runs the control barrier function at "
                  "priority 60. A native resource manager publishes the live state.",
                  "ChannelCreate · timer_create · SIGEV_PULSE_INIT · MsgReceivePulse · resmgr_attach")
        d.qnx("ls -l /dev/aegis")
        d.at(33)
        d.qnx("cat /dev/aegis/status", transform=status_subset)
        d.at(50)
        d.caption("Normal operation", "The N+1 shadow controller mirrors every tick through a seqlock in "
                  "/dev/shmem and cross-checks the primary in lockstep.",
                  "lockstep_checks rises, lockstep_mismatch stays 0")
        d.qnx("cat /dev/aegis/status", transform=status_subset)
        d.at(65)

        d.js("segment", "<b>3 / 5</b> · Fault injection")
        d.caption("Fault A · Rogue torque spike", "The AI policy commands +80 Nm into the joint limit. The "
                  "unprotected arm slams into the red zone; AEGIS-QNX clamps the torque at the barrier.")
        d.click("btnRogue", "/api/fault/rogue")
        d.wait_for("unprotected arm violates its limit", lambda s: s["raw"]["violated"])
        d.wait_for("CBF_CLAMPED on QNX", lambda s: s["metrics"]["states_seen"].get("CBF_CLAMPED", 0) > 0)
        d.at(78)
        d.caption("Fault B · Inference freeze", "The policy goes silent for 250 ms. The 25 ms dead-man watchdog "
                  "takes over and damps the arm.", "AEGIS_STATE_WATCHDOG: τ = −Kd·q̇")
        before = d.state()["metrics"]["states_seen"].get("WATCHDOG", 0)
        d.click("btnFreeze", "/api/fault/freeze")
        d.wait_for("WATCHDOG on QNX", lambda s: s["metrics"]["states_seen"].get("WATCHDOG", 0) > before)
        d.at(88)
        d.caption("Fault C · CPU storm", "chaos_hog saturates both cores with SCHED_RR threads at priority 10. "
                  "The priority 60 safety loop preempts them, and a second rogue spike is still clamped.")
        chaos = d.click("btnChaos", "/api/target/chaos")
        d.js("cmd", "dashboard: POST /api/target/chaos  (bounded 20 s storm)")
        d.js("out", chaos.get("output") or chaos.get("error", ""))
        d.at(94)
        d.click("btnRogue", "/api/fault/rogue")
        d.at(105)

        d.js("segment", "<b>4 / 5</b> · N+1 failover")
        d.caption("The killer moment", "We kill the primary safety supervisor with slay -9 while the arm is "
                  "being pushed into its limit.")
        d.click("btnRogue", "/api/fault/rogue")
        d.at(108)
        slay = d.click("btnSlay", "/api/target/slay")
        d.js("cmd", "slay -9 safety_supervisor   (dashboard: POST /api/target/slay)")
        d.js("out", slay.get("output") or slay.get("error", ""), "crit")
        d.wait_for("SHADOW drives the arm", lambda s: s["role"] == "SHADOW", timeout=20)
        d.caption("N+1 failover", "The shadow controller is promoted: same CBF law, same state, zero bump. "
                  "It logs SLOG2_CRITICAL and keeps the arm inside its limits.")
        d.wait_for("clean primary back in control", lambda s: s["role"] == "PRIMARY", timeout=40)
        d.caption("Clean respawn", "After the holdover the shadow respawns a fresh primary with posix_spawn and "
                  "hands control back. The audit trail lives in slog2.")
        d.qnx("slog2info | grep -E 'PROMOTED|posix_spawn|HANDOVER' | tail -n 4",
              transform=lambda o: "\n".join(shorten_slog(ln) for ln in o.splitlines()))
        d.at(135)
        d.qnx("pidin | grep -E 'safety_supervisor|shadow_controller'")
        d.at(145)

        verdict = judge(d.state(), d.status_before, d.target.status())
        d.js("segment", "<b>5 / 5</b> · Recap")
        sub = ("All functional-safety invariants held in this take: zero joint-limit violations"
               if verdict["invariants_hold"] else
               f"Invariants failed in this take: {', '.join(c['name'] for c in verdict['checks'] if not c['ok'])}")
        d.js("card", "AEGIS-QNX", sub, [list(p) for p in PRIMITIVES],
             [["GitHub", REPO_URL], ["Codelab", "codelab/CODELAB.md"]])
        d.at(170)
        d._stop.set()
        verdict["timeline"] = d.log
        verdict["drive_fallback_events"] = d.fallbacks
        return verdict


def judge(final: dict, before: dict, after: dict) -> dict:
    """The take's verdict: the same invariants verify_e2e.sh asserts (plant_bridge.check)."""
    result = {"metrics": final["metrics"], "status_before": before, "status_after": after}
    checks = {name: (ok, detail) for scenario in ("failover", "freeze")
              for name, ok, detail in check(result, scenario, with_target=True)}
    return {
        "backend": final.get("backend"),
        "checks": [{"name": n, "ok": ok, "detail": d} for n, (ok, d) in checks.items()],
        "invariants_hold": all(ok for ok, _ in checks.values()),
        "final_role": final["role"],
    }


def status_subset(raw: str) -> str:
    s = json.loads(raw)
    lines = [f'  "{k}": {json.dumps(s[k])},' for k in STATUS_FIELDS if k in s]
    return "{\n" + "\n".join(lines) + "\n  ... }"


def shorten_slog(line: str) -> str:
    """slog2info prints a long prefix; keep the buffer name and the message."""
    parts = line.split(None, 4)
    return " ".join(parts[2:]) if len(parts) == 5 else line


def wait_http(url: str, timeout: float = 90.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(url, timeout=2)
            return
        except OSError:
            time.sleep(0.25)
    raise RuntimeError(f"dashboard did not come up at {url}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dash-port", type=int, default=8096)
    args = ap.parse_args()
    for var in ("QNX_SSH_PORT", "QNX_HOST_UDP_PORT", "AEGIS_DRIVE_TIMEOUT_MS"):
        if var not in os.environ:
            print(f"{var} not set: run via 'make demo-video' (sources scripts/qnx_env.sh)", file=sys.stderr)
            return 2

    OUT.mkdir(parents=True, exist_ok=True)
    target = QnxSshTarget()
    target.warmup()
    base = f"http://127.0.0.1:{args.dash_port}"
    server_log = open(OUT / "dashboard_server.log", "w")
    server = subprocess.Popen(
        [sys.executable, str(ROOT / "host_sim" / "dashboard_server.py"), "--target", "qnx",
         "--backend", "mujoco",
         "--plant-port", os.environ["QNX_HOST_UDP_PORT"], "--drive-timeout-ms", os.environ["AEGIS_DRIVE_TIMEOUT_MS"],
         "--port", str(args.dash_port)], stdout=server_log, stderr=subprocess.STDOUT)
    try:
        wait_http(base + "/api/config")
        # The browser and video encoder inherit this: they must never out-compete the
        # emulated QNX guest (QEMU) or the plant bridge for host CPU.
        os.nice(10)
        for path in ("/api/target/reset_counters", "/api/sim/reset"):
            urllib.request.urlopen(urllib.request.Request(base + path, method="POST"), timeout=60).read()
        with sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": 1920, "height": 1080},
                                      record_video_dir=str(OUT), record_video_size={"width": 1920, "height": 1080})
            page = ctx.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto((ROOT / "demo" / "director.html").as_uri())
            page.evaluate("([u, t]) => director.load(u, t)", [base + "/", f"root@qnx  (ssh -p {target.port})"])
            page.frame_locator("#dash").locator("#statePill").wait_for()
            page.wait_for_timeout(1500)
            verdict = Demo(page, base, target).run()
            verdict["page_errors"] = errors
            video = page.video.path() if page.video else None
            ctx.close()
            browser.close()
        if video:
            final = OUT / "aegis_qnx_demo.webm"
            Path(video).replace(final)
            verdict["video"] = str(final.relative_to(ROOT))
    finally:
        server.terminate()
        server.wait(10)
        server_log.close()

    (OUT / "demo_run.json").write_text(json.dumps(verdict, indent=2) + "\n")
    for c in verdict["checks"]:
        print(f"  [{'PASS' if c['ok'] else 'FAIL'}] {c['name']}  ({c['detail']})")
    ok = verdict["invariants_hold"] and not verdict["page_errors"]
    print("demo take: " + ("GOOD (all functional-safety invariants hold)" if ok else "REJECTED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
