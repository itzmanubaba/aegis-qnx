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
