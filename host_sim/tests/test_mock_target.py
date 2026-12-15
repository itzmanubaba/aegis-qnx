"""
Integration tests against the Linux mock target (qnx_target/build/linux-mock, TEST ONLY).
They exercise the real controller binaries (same C sources as the QNX build) through the
same UDP protocol and device semantics. Skipped if `make -C qnx_target host` was not run.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from bridge import PlantBridge
from target import MockLocalTarget

ROOT = Path(__file__).resolve().parents[2]
BIN = ROOT / "qnx_target" / "build" / "linux-mock"
pytestmark = pytest.mark.skipif(not (BIN / "safety_supervisor").exists(), reason="run: make -C qnx_target host")


def wait_for(pred, timeout=3.0, step=0.02):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if pred():
                return True
        except (OSError, ValueError):
            pass
        time.sleep(step)
    return False


@pytest.fixture
def stack(request):
    holdover = getattr(request, "param", 3000)
    t = MockLocalTarget(holdover_ms=holdover)
    t.start_stack()
    b = PlantBridge(port=t.udp_port)
    b.start()
    assert wait_for(lambda: b.metrics()["replies"] > 50), "no safe-torque replies from mock stack"
    yield t, b
    b.stop()
    t.close()


@pytest.mark.parametrize("stack", [0], indirect=True)
def test_manual_respawn_via_cmd_device(stack):
    target, bridge = stack
    pid0 = target.status()["primary_pid"]
    target.slay_primary()
    assert wait_for(lambda: target.status()["active_role"] == "SHADOW")
    time.sleep(1.0)                                     # holdover disabled: shadow keeps control
    st = target.status()
    assert st["active_role"] == "SHADOW" and st["respawn_count"] == 0
    target.command("RESPAWN")
    assert wait_for(lambda: target.status()["active_role"] == "PRIMARY", timeout=3)
    st = target.status()
    assert st["primary_pid"] != pid0 and st["respawn_count"] == 1 and st["failover_count"] == 1
    m = bridge.metrics()
    assert m["qnx_violation_steps"] == 0 and m["drive_fallback_ticks"] == 0


def test_hung_primary_is_fenced_and_replaced(stack):
    target, bridge = stack
    bridge.inject_rogue(2.0)
    time.sleep(0.4)
    pid = target.status()["primary_pid"]
    os.kill(pid, signal.SIGSTOP)                        # alive but hung: heartbeat stops
    assert wait_for(lambda: target.status()["active_role"] == "SHADOW", timeout=2)
    assert wait_for(lambda: not Path(f"/proc/{pid}").exists() or
                    Path(f"/proc/{pid}/stat").read_text().split(") ")[1][0] in "ZX", timeout=2), \
        "hung primary must be fenced with SIGKILL"
    log = "\n".join(target.slog(80))
    assert "fenced with SIGKILL" in log and "PROMOTED" in log
    assert wait_for(lambda: target.status()["active_role"] == "PRIMARY", timeout=6)   # holdover respawn
    assert bridge.metrics()["qnx_violation_steps"] == 0


def test_respawn_ignored_while_primary_alive_and_reset_counters(stack):
    target, bridge = stack
    bridge.inject_rogue(0.6)
    assert wait_for(lambda: target.status()["clamp_events"] >= 1, timeout=3)
    pid = target.status()["primary_pid"]
    target.command("RESPAWN")
    time.sleep(0.3)
    st = target.status()
    assert st["primary_pid"] == pid and st["active_role"] == "PRIMARY"
    assert "RESPAWN ignored" in "\n".join(target.slog(60))
    # Let the rogue spike and the policy's recovery motion finish, so no new
    # CBF interventions race the reset.
    assert wait_for(lambda: bridge.snapshot()["state"] == "NOMINAL", timeout=5)
    time.sleep(1.5)
    target.command("RESET_COUNTERS")
    assert wait_for(lambda: target.status()["clamp_events"] == 0 and target.status()["clamp_ticks"] == 0)
    assert "RESET_COUNTERS applied by PRIMARY" in "\n".join(target.slog(60))


def test_estop_latches_until_released(stack):
    target, bridge = stack
    target.set_estop(True)
    assert wait_for(lambda: bridge.snapshot()["state"] == "ESTOP")
    time.sleep(0.3)
    assert bridge.snapshot()["state"] == "ESTOP" and target.status()["estop"] == 1
    target.set_estop(False)
    assert wait_for(lambda: bridge.snapshot()["state"] in ("NOMINAL", "CBF_CLAMPED"))
    assert target.status()["estop_events"] == 1


def test_second_instance_is_refused(stack):
    target, _ = stack
    env = dict(os.environ, AEGIS_MOCK_DIR=str(target.mock_dir))
    for binary in ("safety_supervisor", "shadow_controller"):
        r = subprocess.run([str(BIN / binary)], env=env, capture_output=True, text=True, timeout=5)
        assert r.returncode != 0 and "refusing to start" in r.stderr, (binary, r.stderr)
    assert target.status()["active_role"] == "PRIMARY"


def test_mujoco_backend_failover_zero_violations():
    pytest.importorskip("mujoco")
    r = subprocess.run([sys.executable, str(ROOT / "host_sim" / "plant_bridge.py"),
                        "--target", "mock", "--start-mock", "--scenario", "failover", "--backend", "mujoco", "--assert"],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
    assert "ALL INVARIANTS HOLD" in r.stdout


def test_respawn_retries_when_new_primary_dies_immediately(stack, tmp_path):
    """A respawned primary that exits before taking over must not wedge the shadow:
    it keeps the arm safe and re-arms the respawn after its backoff."""
    target, bridge = stack
    # The shadow opens <dir of -P>/primary.log for the child; /bin is not writable by
    # non-root users, so use a copy of false in a writable directory.
    dying_primary = tmp_path / "false"
    shutil.copy2(shutil.which("false"), dying_primary)
    target._pkill("shadow_controller")
    time.sleep(0.25)                                   # registered shadow heartbeat goes stale
    target._spawn("shadow_retry", ["shadow_controller", "-H", "300", "-P", str(dying_primary)])
    assert wait_for(lambda: target.status()["shadow_alive"] and
                    target.status()["shadow_pid"] > 0, timeout=3)
    time.sleep(0.2)
    target.slay_primary()
    assert wait_for(lambda: target.status()["active_role"] == "SHADOW", timeout=2)
    assert wait_for(lambda: target.status()["respawn_count"] >= 2, timeout=6), target.status()
    st = target.status()
    assert st["active_role"] == "SHADOW"                 # still safely driving
    assert bridge.metrics()["qnx_violation_steps"] == 0
    assert bridge.metrics()["drive_fallback_ticks"] == 0


# ---------------------------------------------------------------------------------------------- protocol v2
V2_BIN = Path(os.environ.get("AEGIS_MOCK_V2_BIN", str(ROOT / "qnx_target" / "build" / "v2" / "linux-mock")))
HAVE_V2 = all((V2_BIN / b).exists() for b in ("mock_resmgr2", "aegis_primary", "aegis_shadow"))


@pytest.mark.skipif(not HAVE_V2, reason="qnx-core v2 LINUX MOCK binaries not built (make -C qnx_target v2-host)")
def test_plantd_v2_against_qnx_core_mock(tmp_path):
    """plantd + the TEST-DOUBLE policy server against qnx-core's real v2 mock binaries (NOT QNX): corrupt, spoof,
    tamper and a kill -9 of the primary inside the rogue window, checked by plant_bridge.check_v2."""
    pytest.importorskip("world.scenarios.testing.doubles").menagerie_dir()
    out = tmp_path / "mockv2"
    r = subprocess.run([sys.executable, "-W", "ignore", "-m", "world.scenarios.testing.run_mock_v2", "--mock-bin",
                        str(V2_BIN), "--out", str(out), "--duration", "24", "--port", "8175"],
                       cwd=ROOT / "host_sim", capture_output=True, text=True, timeout=600)
    print(r.stdout[-6000:])
    assert r.returncode == 0, r.stderr[-3000:]
    v = json.loads((out / "verdict.json").read_text())
    rows = {x["id"]: x["result"] for x in v["rows"]}
    for rid in ("I2", "I9", "I10", "I11", "I19"):
        assert rows[rid] in ("PASS", "INCONCLUSIVE"), (rid, rows[rid])
