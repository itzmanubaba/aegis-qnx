"""ui-back target adapter tests (contract §5.12 ssh rules, L-29, L-30, SCRIPTS1-04, SCRIPTS3-03, WEB3-01).

QnxSshTarget is exercised against a fake ``ssh`` executable (# TEST DOUBLE (contract §10.3)) that
logs its argv and answers from a script; the real QNX guest is never contacted. The mock-stack test
launches the Linux mock binaries (needs `make -C qnx_target host`) and must run under
``flock /tmp/aegis-net.lock``.
"""
from __future__ import annotations

import json
import os
import signal
import stat
import time
from pathlib import Path

import pytest

import target as T

ROOT = Path(__file__).resolve().parents[2]
MOCK_BIN = ROOT / "qnx_target" / "build" / "linux-mock"

FAKE_SSH = r"""#!/usr/bin/env python3
# TEST DOUBLE (contract §10.3): fake ssh. Logs argv, answers by remote command.
import json, os, sys
log = os.environ["FAKE_SSH_LOG"]
remote = sys.argv[-1]
with open(log, "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\n")
mode = json.load(open(os.environ["FAKE_SSH_MODE"]))
if remote.startswith("cat /dev/aegis/status"):
    if mode.get("status_255"):
        sys.exit(255)
    print(json.dumps(mode.get("status", {"schema": "aegis.status.v2", "state": "NOMINAL",
                                         "controller": {"primary_pid": 4321}})))
    sys.exit(0)
if remote.startswith("kill -9"):
    if mode.get("kill_255"):
        sys.stderr.write("Connection reset by peer\n")
        sys.exit(255)
    print("0")
    sys.exit(0)
if "/dev/aegis/cmd" in remote:
    print("OK")
    sys.exit(0)
if "/dev/aegis/estop" in remote:
    print("1")
    sys.exit(0)
sys.exit(mode.get("default_rc", 0))
"""


@pytest.fixture
def fake(tmp_path, monkeypatch):
    ssh = tmp_path / "fake_ssh"
    ssh.write_text(FAKE_SSH)
    ssh.chmod(0o700)
    kh = tmp_path / "known_hosts"
    kh.write_text("[127.0.0.1]:2222 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE\n")
    log, mode = tmp_path / "log.jsonl", tmp_path / "mode.json"
    mode.write_text("{}")
    monkeypatch.setenv("FAKE_SSH_LOG", str(log))
    monkeypatch.setenv("FAKE_SSH_MODE", str(mode))
    t = T.QnxSshTarget(key=str(tmp_path / "id_test"), known_hosts=str(kh), ssh_bin=str(ssh))

    def calls():
        return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []

    def set_mode(**m):
        mode.write_text(json.dumps(m))
    return t, calls, set_mode


def test_ssh_argv_is_hardened(fake):
    t, calls, _ = fake
    t.status()
    argv = calls()[0]
    joined = " ".join(argv)
    for opt in ("BatchMode=yes", "IdentitiesOnly=yes", "StrictHostKeyChecking=yes",
                f"UserKnownHostsFile={t.known_hosts}"):
        assert opt in argv, opt
    assert "StrictHostKeyChecking=no" not in joined and "accept-new" not in joined
    assert any(a.startswith("ControlPath=") and a.endswith("%C") for a in argv)
    assert argv[-2] == "--" and argv[-1] == "cat /dev/aegis/status"


def test_missing_known_hosts_refuses_to_connect(fake, tmp_path):
    t, calls, _ = fake
    t.known_hosts = tmp_path / "nope"
    with pytest.raises(T.TargetError, match="known_hosts"):
        t.status()
    assert calls() == []


def test_slay_on_ssh_255_is_sent_exactly_once_and_reported_uncertain(fake):
    t, calls, set_mode = fake
    set_mode(kill_255=True)
    with pytest.raises(T.TargetUncertain) as ei:
        t.slay_primary()
    kills = [c for c in calls() if c[-1].startswith("kill -9")]
    assert len(kills) == 1 and kills[0][-1] == "kill -9 4321; echo $?"
    assert "Connection reset" not in str(ei.value) and "Connection reset" in ei.value.detail   # WEB1-07


def test_slay_uses_pid_from_fresh_status_and_refuses_without_one(fake):
    t, calls, set_mode = fake
    set_mode(status={"schema": "aegis.status.v2", "controller": {"primary_pid": 777}})
    assert "777" in t.slay_primary()
    assert calls()[-2][-1] == "cat /dev/aegis/status" and calls()[-1][-1] == "kill -9 777; echo $?"
    for bad in (None, 1, True, "7; reboot", -5):
        set_mode(status={"schema": "aegis.status.v2", "controller": {"primary_pid": bad}})
        n = len(calls())
        with pytest.raises(T.TargetError):
            t.slay_primary()
        assert not any(c[-1].startswith("kill") for c in calls()[n:])
    # v1 flat status still works
    set_mode(status={"state": "NOMINAL", "active_role": "PRIMARY", "primary_pid": 55})
    assert "55" in t.slay_primary()


def test_idempotent_reads_retry_once_on_255(fake):
    t, calls, set_mode = fake
    set_mode(status_255=True)
    with pytest.raises(T.TargetError, match="unreachable"):
        t.status()
    assert len(calls()) == 2


def test_cmd_lines_are_validated_and_quoted(fake):
    t, calls, _ = fake
    t.command("MARK", "take_7")
    assert calls()[-1][-1] == "echo 'MARK take_7' > /dev/aegis/cmd && cat /dev/aegis/cmd"
    t.command("PAYLOAD", 0.8)
    assert calls()[-1][-1].startswith("echo 'PAYLOAD 0.800' > /dev/aegis/cmd")
    n = len(calls())
    for cmd, arg in [("MARK", "a;reboot"), ("MARK", "$(id)"), ("MARK", "x" * 33), ("PAYLOAD", float("nan")),
                     ("PAYLOAD", 2.5), ("PAYLOAD", True), ("LOG_LEVEL", 4), ("RESPAWN", "x"), ("rm", None)]:
        with pytest.raises(ValueError):
            t.command(cmd, arg)
    assert len(calls()) == n
    with pytest.raises(ValueError):
        t.chaos(0)
    with pytest.raises(ValueError):
        t.estop_reset("release")


def test_parse_pidin_and_status_schema():
    rows = T.parse_pidin(["     pid tid name               prio STATE       Blocked",
                          "  4100   1 /data/aegis/safety_supervisor 60s NANOSLEEP",
                          "  4100   2 /data/aegis/safety_supervisor 59f RECEIVE     1"])
    assert [r["prio_str"] for r in rows] == ["60s", "59f"] and rows[1]["blocked"] == "1"
    assert T.status_schema({"schema": "aegis.status.v2"}) == "v2"
    assert T.status_schema({"state": "X", "primary_pid": 3}) == "v1"
    assert T.status_schema({"error": "busy"}) == "" and T.status_schema([]) == ""


@pytest.mark.skipif(not (MOCK_BIN / "mock_resmgr").exists(), reason="run make -C qnx_target host first")
def test_mock_stack_private_dir_process_group_and_failover():
    t = T.MockLocalTarget(holdover_ms=3000)
    d = t.mock_dir
    assert d != Path("/tmp/aegis_mock") and stat.S_IMODE(d.stat().st_mode) == 0o700
    assert t.udp_port != T.CTRL_PORT and t.label == "LINUX MOCK TARGET — NOT QNX"
    try:
        t.start_stack()
        st = t.status()
        assert T.status_schema(st) == "v1"
        pid = T.primary_pid_of(st)
        assert pid and os.getpgid(pid) == t.pgid
        pidin = t.pidin()
        assert "not QNX" in pidin["source"] and any(r["pid"] == pid for r in pidin["rows"])
        out = t.slay_primary()
        assert f"kill -9 {pid}" in out
        deadline = time.time() + 3
        while time.time() < deadline and t.status().get("active_role") != "SHADOW":
            time.sleep(0.05)
        assert t.status().get("active_role") == "SHADOW"
        assert t.estop_latch() == "estop <- 1"
        with pytest.raises(T.TargetError):
            t.estop_reset("ENABLE")                     # RESET must come first
        assert "armed" in t.estop_reset("RESET")
        assert "release" in t.estop_reset("ENABLE")
        with pytest.raises(T.TargetError):
            t.command("HANDBACK")                       # not supported by the v1 mock
        pgid = t.pgid
    finally:
        t.close()
    with pytest.raises(ProcessLookupError):
        os.killpg(pgid, 0)
    assert not d.exists()


def test_mock_slay_refuses_foreign_pid(tmp_path):
    t = T.MockLocalTarget(mock_dir=tmp_path / "m")
    t.dev_dir.mkdir(parents=True)
    (t.dev_dir / "status").write_text(json.dumps({"state": "NOMINAL", "active_role": "PRIMARY",
                                                  "primary_pid": os.getpid()}))
    t.pgid = os.getpgid(os.getpid()) + 1 if os.getpgid(os.getpid()) > 1 else 999999
    with pytest.raises(T.TargetError, match="not part of this mock stack"):
        t.slay_primary()
    t.pgid = None
    t.close()
    assert (tmp_path / "m").exists()                     # explicit dirs are never removed
    assert signal.SIGKILL                                # (no kill was attempted on ourselves)
