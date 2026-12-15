#!/usr/bin/env python3
"""Drive every dashboard control headlessly and screenshot each observed state.

    python3 scripts/capture_dashboard.py --base http://127.0.0.1:8150 --out codelab/img/mega

Needs a running dashboard (host_sim/dashboard_server.py) and playwright + chromium in the
venv. Every button is pressed through a real pointer click on the page, and every
screenshot is taken only after the state it is named for was observed in /api/state (or the
button's REST call returned). Nothing is staged: if a state is never observed the script
fails and says which one. A JSON log of what was observed, and when, is written next to the
screenshots (capture_log.json).
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright


class Driver:
    def __init__(self, page, base: str, out: Path) -> None:
        self.page, self.base, self.out = page, base.rstrip("/"), out
        self.t0 = time.monotonic()
        self.log: list[dict] = []
        self.shots: list[str] = []
        self.fallbacks: list[dict] = []
        self._stop = threading.Event()
        self._sampler = threading.Thread(target=self._sample_fallbacks, daemon=True)
        self._sampler.start()

    def _sample_fallbacks(self) -> None:
        """Timestamp every drive-fallback increment (plant braked locally: no QNX reply in time)."""
        last = None
        while not self._stop.wait(0.05):
            try:
                n = self.state()["metrics"]["drive_fallback_ticks"]
            except OSError:
                continue
            if last is not None and n > last:
                self.fallbacks.append({"t": self._t(), "drive_fallback_ticks": n,
                                       "after": self.log[-1] if self.log else None})
            last = n

    def close(self) -> None:
        self._stop.set()
        self._sampler.join(timeout=2)

    def _t(self) -> float:
        return round(time.monotonic() - self.t0, 2)

    def state(self) -> dict:
        with urllib.request.urlopen(self.base + "/api/state", timeout=30) as r:
            return json.load(r)

    def wait_for(self, what: str, pred, timeout: float = 30.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            st = self.state()
            if pred(st):
                self.log.append({"t": self._t(), "observed": what})
                return st
            self.page.wait_for_timeout(50)
        raise RuntimeError(f"capture: timed out waiting for {what}")

    def click(self, button: str, route: str) -> dict:
        with self.page.expect_response(lambda r: route in r.url, timeout=60000) as resp:
            self.page.click(f"#{button}")
        r = resp.value
        body = r.json() if r.ok else {"status": r.status}
        self.log.append({"t": self._t(), "clicked": button, "route": route, "http": r.status,
                         "ok": bool(body.get("ok", r.ok)) if isinstance(body, dict) else r.ok})
        if not r.ok:
            raise RuntimeError(f"capture: {button} -> {route} returned HTTP {r.status}: {body}")
        return body

    def shot(self, name: str, settle_ms: int = 400) -> None:
        self.page.wait_for_timeout(settle_ms)   # let the 30 Hz WebSocket repaint the DOM
        path = self.out / f"{name}.png"
        self.page.screenshot(path=str(path), full_page=True)
        self.shots.append(path.name)
        self.log.append({"t": self._t(), "screenshot": path.name})
        print(f"  {path}")


def run(base: str, out: Path, width: int, height: int) -> int:
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--ignore-gpu-blocklist", "--enable-gpu-rasterization"])
        page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
        console: list[str] = []
        page.on("console", lambda m: console.append(f"{m.type}: {m.text}") if m.type in ("error", "warning") else None)
        page.on("pageerror", lambda e: console.append(f"pageerror: {e}"))
        page.goto(base)
        d = Driver(page, base, out)
        final = None
        try:
            d.wait_for("link to target up, PRIMARY in control", lambda s: s["link_ok"] and s["role"] == "PRIMARY")
            page.wait_for_selector("#statePill")
            d.click("btnSimReset", "/api/sim/reset")
            d.click("btnResetCounters", "/api/target/reset_counters")
            page.wait_for_timeout(2500)
            d.shot("01_nominal")

            d.click("btnRogue", "/api/fault/rogue")
            d.wait_for("unprotected arm violates its limit", lambda s: s["raw"]["violated"])
            d.wait_for("CBF_CLAMPED on target", lambda s: s["state"] == "CBF_CLAMPED", timeout=10)
            d.shot("02_rogue_torque_cbf_clamped", settle_ms=150)
            d.wait_for("rogue torque over", lambda s: not s["rogue"], timeout=10)

            before = d.state()["metrics"]["states_seen"].get("WATCHDOG", 0)
            d.click("btnFreeze", "/api/fault/freeze")
            d.wait_for("WATCHDOG on target", lambda s: s["metrics"]["states_seen"].get("WATCHDOG", 0) > before)
            d.shot("03_inference_freeze_watchdog", settle_ms=100)

            d.click("btnChaos", "/api/target/chaos")
            d.wait_for("chaos_hog running", lambda s: s["target"]["chaos_on"])
            page.wait_for_timeout(1500)
            d.shot("04_chaos_hog_storm_on")

            pid0 = (d.state()["target"]["status"] or {}).get("primary_pid")
            d.click("btnSlay", "/api/target/slay")
            d.wait_for("SHADOW drives the arm", lambda s: s["role"] == "SHADOW", timeout=20)
            d.shot("05_slay9_n1_failover_shadow", settle_ms=300)
            d.wait_for("respawned PRIMARY back in control", lambda s: s["role"] == "PRIMARY", timeout=40)
            # /dev/aegis/status is polled over ssh (0.5 s, slower under the CPU storm): wait until it
            # also reports the new primary pid alive, so the screenshot is internally consistent.
            d.wait_for("status: new primary pid alive", lambda s: (s["target"]["status"] or {}).get("primary_alive")
                       and (s["target"]["status"] or {}).get("primary_pid") not in (None, pid0), timeout=30)
            d.shot("06_primary_respawned", settle_ms=600)

            d.click("btnChaos", "/api/target/chaos")
            d.wait_for("chaos_hog stopped", lambda s: not s["target"]["chaos_on"])

            d.click("btnEstop", "/api/target/estop")
            d.wait_for("ESTOP on target", lambda s: s["state"] == "ESTOP", timeout=10)
            d.shot("07_estop_latched")
            d.click("btnEstop", "/api/target/estop")
            d.wait_for("ESTOP released", lambda s: s["state"] != "ESTOP" and not s["target"]["estop_on"], timeout=10)

            crc0 = (d.state()["target"]["status"] or {}).get("crc_rejects", 0)
            d.click("btnCorrupt", "/api/fault/corrupt")
            d.wait_for("target counted the bad-CRC packets",
                       lambda s: (s["target"]["status"] or {}).get("crc_rejects", 0) >= crc0 + 5, timeout=10)
            d.shot("08_crc_rejects", settle_ms=800)

            d.click("btnRespawn", "/api/target/respawn")
            page.wait_for_timeout(1500)
            d.wait_for("PRIMARY in control after RESPAWN command", lambda s: s["role"] == "PRIMARY", timeout=40)
            d.shot("09_respawn_command")

            final = d.state()   # metrics of the whole fault sequence, before the counters are cleared
            d.click("btnResetCounters", "/api/target/reset_counters")
            d.click("btnSimReset", "/api/sim/reset")
            page.wait_for_timeout(2500)
            d.shot("10_reset_rehomed")
        finally:
            d.close()
            (out / "capture_log.json").write_text(json.dumps(
                {"base": base, "viewport": [width, height], "log": d.log, "screenshots": d.shots,
                 "metrics_before_final_reset": final["metrics"] if final else None,
                 "drive_fallback_increments": d.fallbacks,
                 "browser_console_errors": console}, indent=1) + "\n")
            browser.close()
    m = final["metrics"]
    print(f"capture: {len(d.shots)} screenshots; protected-arm violation steps={m['qnx_violation_steps']}, "
          f"drive_fallback_ticks={m['drive_fallback_ticks']}, console errors={len(console)}")
    return 0 if m["qnx_violation_steps"] == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default="http://127.0.0.1:8150")
    ap.add_argument("--out", type=Path, default=Path("codelab/img/mega"))
    ap.add_argument("--width", type=int, default=1600)
    ap.add_argument("--height", type=int, default=1000)
    a = ap.parse_args()
    return run(a.base, a.out, a.width, a.height)


if __name__ == "__main__":
    sys.exit(main())
