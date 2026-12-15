"""The resmgr's NO ACTIVE CONTROLLER threshold follows the timing profile, like the shadow's hang fence.

Under QEMU TCG the shadow tolerates heartbeat gaps up to 250 ms. A resmgr that kept its own fixed
50 ms limit raised CRITICAL "NO ACTIVE CONTROLLER" alarms for gaps the shadow (correctly) treated
as a live primary: 329 of them in 32 h on the development guest.
"""
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = (ROOT / "scripts" / "deploy_and_run.sh").read_text()


def profile_hang_ms(profile: str) -> int:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AEGIS_", "QNX_"))}
    env.update(AEGIS_TIMING_PROFILE=profile, QNX_VM_DIR="/nonexistent")  # no aegis_ports.env override
    out = subprocess.run(["bash", "-c", 'source scripts/qnx_env.sh && echo "$AEGIS_HANG_MS"'],
                         cwd=ROOT, env=env, capture_output=True, text=True, check=True)
    return int(out.stdout.strip())


@pytest.mark.parametrize("profile,expected", [("kvm", 50), ("tcg", 250)])
def test_profile_sets_hang_threshold(profile, expected):
    assert profile_hang_ms(profile) == expected


def test_resmgr_and_shadow_get_the_same_hang_threshold():
    resmgr = re.search(r"aegis_resmgr -r -T (\$AEGIS_HANG_MS)\b", DEPLOY)
    shadow = re.search(r'SHADOW_ARGS="\$\{AEGIS_SHADOW_ARGS:-[^"]*-T (\$AEGIS_HANG_MS)\b', DEPLOY)
    assert resmgr, "deploy_and_run.sh must start aegis_resmgr with -T $AEGIS_HANG_MS"
    assert shadow, "deploy_and_run.sh must start shadow_controller with -T $AEGIS_HANG_MS"


# ===================================================================================== v2 timing relations
# The v2 timing constants (contract §3.9/§4) live once in aegis_params.V2_FLOATS / V2_COUNTS. These tests pin the
# *relations* between them that the safety argument relies on, and check each value against the contract text,
# so a change to one number that silently breaks another relation fails here.
import aegis_params as P  # noqa: E402

CONTRACT = (ROOT / "docs" / "mega" / "CONTRACT.md").read_text()
F, N = P.V2_FLOATS, P.V2_COUNTS


@pytest.mark.parametrize("key,text", [
    ("DT", "`dt` = 2 ms"), ("LATENCY", "`L = 8 ms`"), ("T_EFF", "`T_eff = max(2·dt, 1.5·L)`"),
    ("WATCHDOG", "> **25 ms** → WATCHDOG (policy period 10 ms ⇒ 2.5 periods"),
    ("SESSION_SWITCH", "only after **500 ms** with no valid packet"),
    ("SENSOR_NO_STATE", "no accepted state for 10 ms while driving"), ("SAFE_CMD_FRESH", "Fresh if received ≤ 20 ms"),
    ("HANG", "`hang_ms` = 20 ms"), ("BIND_FAIL_EXIT", "cannot bind/send for 50 ms"),
    ("DEADLINE_MISS", "later than 0.5 ms past the period"), ("RECOVERY_RAMP", "0→1 over **300 ms**"),
    ("STO_TIMEOUT", "`|dq| < 0.02` or 500 ms"), ("ESTOP_RESET_WINDOW", "`ENABLE` (within 10 s)"),
    ("POLICY_FAULT_CLEAR", "new policy_session or ≥ 1 s"), ("T_S", "`T_s = 0.15 s`"),
    ("LOCKSTEP_TOL", "tolerance 1e-4 Nm"),
])
def test_v2_timing_values_are_the_contract_values(key, text):
    assert text in CONTRACT, f"contract text for {key} changed: {text!r}"
    want = {"DT": .002, "LATENCY": .008, "T_EFF": max(2 * .002, 1.5 * .008), "WATCHDOG": .025,
            "SESSION_SWITCH": .5, "SENSOR_NO_STATE": .01, "SAFE_CMD_FRESH": .02, "HANG": .02, "BIND_FAIL_EXIT": .05,
            "DEADLINE_MISS": .0005, "RECOVERY_RAMP": .3, "STO_TIMEOUT": .5, "ESTOP_RESET_WINDOW": 10.0,
            "POLICY_FAULT_CLEAR": 1.0, "T_S": .15, "LOCKSTEP_TOL": 1e-4}[key]
    assert F[key] == pytest.approx(want, rel=0, abs=1e-12)


def test_v2_watchdog_is_a_function_of_the_policy_period():
    """AI3-04: the watchdog is declared as 2.5 policy periods, not a free constant."""
    assert F["WATCHDOG"] == pytest.approx(2.5 * F["POLICY_PERIOD"])
    assert F["POLICY_PERIOD"] >= 5 * F["DT"]               # the policy runs slower than the plant loop


def test_v2_freshness_windows_are_ordered():
    dt = F["DT"]
    # a single dropped plant packet (or two) never trips anything: every freshness window spans several ticks
    assert F["SENSOR_NO_STATE"] >= 5 * dt
    assert F["SAFE_CMD_FRESH"] >= 10 * dt
    # the plant gives up on stale commands (STO + brakes) no later than QNX declares the policy dead
    assert F["SAFE_CMD_FRESH"] <= F["WATCHDOG"]
    # "no state" is detected before the policy watchdog (sensor loss is the more fundamental fault)
    assert F["SENSOR_NO_STATE"] < F["WATCHDOG"]
    # the ack window (ticks) covers at least the plant's own freshness window
    assert N["ACK_WINDOW"] * dt >= F["SAFE_CMD_FRESH"]
    # a record computed on the previous period's observation (plus transport) must not count as stale
    assert N["POLICY_STALE_MAX"] * dt >= F["POLICY_PERIOD"] + F["LATENCY"]
    # Observed, filed in docs/mega/requests/proto-py.md: the record staleness window (15 ticks = 30 ms) is LONGER
    # than the 25 ms watchdog, so the worst-case age of the observation behind an accepted tau_ai is not bounded
    # by the watchdog. Pinned here so a change to either number is a conscious decision.
    assert N["POLICY_STALE_MAX"] * dt == pytest.approx(0.030) and F["WATCHDOG"] == pytest.approx(0.025)
    # recovery needs RECOVERY_FRESH consecutive fresh records: at least two policy periods of evidence
    assert N["RECOVERY_FRESH"] * F["POLICY_PERIOD"] >= 2 * F["POLICY_PERIOD"]


def test_v2_liveness_and_failover_ordering():
    """L-04: hang detection (drive heartbeat) must fire before a controller that cannot send gives up by itself,
    and both must be well under the session-switch quiet time, so a failover never needs a session switch."""
    assert F["HANG"] >= 5 * F["DT"]
    assert F["HANG"] < F["BIND_FAIL_EXIT"] < F["SESSION_SWITCH"]
    assert F["DEADLINE_MISS"] < F["DT"]


def test_v2_latency_envelope():
    """T_eff covers the latency budget with margin and is a function of L (a different -L changes it)."""
    assert F["T_EFF"] == P.t_eff() >= 1.5 * F["LATENCY"] and F["T_EFF"] >= 2 * F["DT"]
    assert F["LATENCY"] < F["WATCHDOG"]
    assert P.t_eff(latency=0.02) == pytest.approx(0.03)


def test_v2_stop_timing():
    # SS1 decel time constant shorter than the STO fallback timeout; recovery ramp at least one SS1 constant
    assert F["T_S"] < F["STO_TIMEOUT"] <= F["ESTOP_RESET_WINDOW"]
    assert F["RECOVERY_RAMP"] >= F["T_S"]
    assert F["F_HARD_DWELL"] >= 5 * F["DT"]


def test_v1_profile_hang_still_bounds_v2_hang():
    """The v1 kvm profile hang (50 ms) is >= the v2 drive-heartbeat hang (20 ms): adopting v2 tightens it."""
    assert profile_hang_ms("kvm") / 1000 >= F["HANG"]
