"""The project lint (scripts/aegis_lint.py) is part of the test gate."""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("aegis_lint", ROOT / "scripts" / "aegis_lint.py")
lint = importlib.util.module_from_spec(_spec)
sys.modules["aegis_lint"] = lint
_spec.loader.exec_module(lint)


def rules_hit(path: str, text: str) -> set[str]:
    return {f.rule for f in lint.run_rules(path, text)}


def test_repository_is_lint_clean():
    findings = lint.lint_repo()
    assert not findings, "\n".join(map(str, findings))


def test_every_rule_fires_on_its_bad_sample():
    assert lint.self_test() == []


def test_background_rule_reads_python_fstrings_not_bitwise_and():
    bad = 'run(f"cd {d} && {d}/safety_supervisor &")\n'
    good = 'run(f"sh -c \'{d}/chaos_hog 4 10 {s} </dev/null >/dev/null 2>&1 &\'")\nmask = flags & 0xFFFF\n'
    assert "remote-background-redirects" in rules_hit("host_sim/t.py", bad)
    assert "remote-background-redirects" not in rules_hit("host_sim/t.py", good)


def test_c_rules_ignore_comments_and_strings():
    text = '/* never SO_REUSEADDR here */\nconst char *m = "SO_REUSEPORT";\nint port = 5555;\n'
    hits = rules_hit("qnx_target/src/x.c", text)
    assert "exclusive-ctrl-port" not in hits
    assert "ctrl-port-literal" in hits
    assert "ctrl-port-literal" not in rules_hit("qnx_target/src/x.c", "/* UDP :5555 */\n")


def test_tcg_rule_accepts_the_fixed_launcher_line():
    ok = 'ACCEL="-accel tcg -cpu max,-avx2"\n-drive file=$DISK,if=ide,id=drv0\n'
    assert not rules_hit("scripts/bootstrap_qnx_qemu.sh", ok)


# ------------------------------------------------------------------------ v2 lint rules (harden)
import hashlib  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import socket  # noqa: E402
import subprocess  # noqa: E402

import pytest  # noqa: E402

SCRIPTS = ROOT / "scripts"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_known_debt_only_covers_other_streams_files():
    rows = lint.ownership()
    assert rows, "contract §8 ownership table not parsed"
    for (rule, path), why in lint.KNOWN_DEBT.items():
        owner = lint.owner_of(path, rows)
        assert owner not in (None, "harden"), f"{path} is harden's own file: fix it instead of listing it"
        assert why.split(":")[0] in (owner, "integrator"), f"{path}: entry names {why!r}, owner is {owner}"


def test_dom_rules():
    assert "no-unsafe-dom" in rules_hit("host_sim/static/js/app.js", "el.insertAdjacentHTML('beforeend', s)\n")
    assert "no-unsafe-dom" not in rules_hit("host_sim/static/js/app.js", "el.textContent = s\n")
    ok_html = '<script type="module" src="/static/js/app.js"></script>\n<button data-action="estop">E</button>\n'
    assert not rules_hit("host_sim/static/index.html", ok_html)
    assert "no-cdn" in rules_hit("host_sim/static/js/x.js", "import x from 'https://cdn.jsdelivr.net/npm/x'\n")


def test_key_isolation_and_tracked_keys():
    assert "key-isolation" in rules_hit("qnx_target/src/aegis_keys.h", 'static const char *k6 = "policy_u.key";\n')
    assert "key-isolation" not in rules_hit("host_sim/brain/serve/policyd.py", 'k = load("policy.key")\n')
    assert lint.tracked_keys() == [], "a *.key file is tracked in git"


def test_overclaim_rule_allows_the_disclaimer_and_negations():
    ok = "Not certified. Not a medical device. The model does not prove liveness beyond its bounds.\n"
    assert "no-overclaims" not in rules_hit("README.md", ok)
    assert "no-overclaims" in rules_hit("codelab/X.md", "QNX gives lower latency than Linux here.\n")
    assert "no-overclaims" in rules_hit("demo/NARRATION.md", "The barrier guarantees the arm stops.\n")
    assert "no-overclaims" not in rules_hit("docs/mega/CONTRACT.md", "guarantees\n")


def test_recv_rule_needs_msg_trunc_in_the_same_call():
    good = "n = recvfrom(s, buf, sizeof buf, MSG_TRUNC | MSG_DONTWAIT, (struct sockaddr *)&a, &al);\n"
    assert "recv-msg-trunc" not in rules_hit("qnx_target/src/x.c", good)
    assert "recv-msg-trunc" not in rules_hit("qnx_target/tests/x.c", "recv(s, b, 4, 0);\n")


def test_pkill_and_ssh_rules():
    assert "no-pkill-f" in rules_hit("scripts/x.sh", "pkill -9 -f safety_supervisor\n")
    assert "no-pkill-f" not in rules_hit("scripts/x.sh", 'kill -9 -- "-$pgid"\n')
    assert "no-insecure-ssh" in rules_hit("host_sim/x.py", '"-o", "UserKnownHostsFile=/dev/null",\n')


def test_test_double_rule_allows_same_stream_tests():
    rows = [("host_sim/tests/test_world*.py", "scenarios"), ("host_sim/tests/test_brain_serve*.py", "brain-serve")]
    files = {"host_sim/tests/test_world_double.py": "# TEST DOUBLE (contract §10.3)\n",
             "host_sim/tests/test_world_plantd.py": "from test_world_double import reply\n"}
    assert not list(lint.test_double_scope(files, rows))
    files["host_sim/tests/test_brain_serve_x.py"] = "import test_world_double\n"
    assert [f.path for f in lint.test_double_scope(files, rows)] == ["host_sim/tests/test_brain_serve_x.py"]


# ------------------------------------------------------------------------ harden tools
VECTOR_FP = {"plant": "72dbb733", "policy": "ca2a4fe7", "cmd": "4d8d274f", "estop": "82d86408",
             "obs": "00e98867", "policy_u": "ec071e0a"}  # contract §3.10


def test_estop_sender_reproduces_the_golden_frame():
    est = _load("aegis_estop")
    key = bytes((32 * 4 + j) & 0xFF for j in range(32))
    frame = est.seal(key, "gen3", 0x0BADC0DE, 1, est.REASONS["dashboard"], 1_700_000_000_000_000_000)
    assert frame.hex() == est.GOLDEN_FRAME and len(frame) == 64
    assert hashlib.sha256(frame).hexdigest() == "78baa8cf6ab7f5db2501c838e8ecb0acd6ddc0409c5e8b82a0592d65b27a2c7b"
    assert est.self_test() == 0


def test_estop_sender_refuses_loose_key_files(tmp_path):
    est = _load("aegis_estop")
    d = tmp_path / "k"
    d.mkdir(mode=0o700)
    p = d / "estop.key"
    p.write_bytes(os.urandom(32))
    p.chmod(0o644)
    with pytest.raises(SystemExit):
        est.load_key(d)
    p.chmod(0o600)
    assert len(est.load_key(d)) == 32


def test_estop_sender_over_udp(keyring, free_udp_port, net_lock):
    est = _load("aegis_estop")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as rx:
        rx.bind(("127.0.0.1", free_udp_port))
        rx.settimeout(5)
        r = subprocess.run([sys.executable, str(SCRIPTS / "aegis_estop.py"), "--key-dir", str(keyring.dir),
                            "--to", f"127.0.0.1:{free_udp_port}", "--repeat", "2"], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        frames = [rx.recv(256) for _ in range(2)]
    import hmac as _h
    for i, f in enumerate(frames, 1):
        assert len(f) == 64
        assert _h.compare_digest(_h.new(keyring["estop"], f[:48], hashlib.sha256).digest()[:16], f[48:])
        assert int.from_bytes(f[24:32], "little") == i  # seq


def test_keys_tool_fingerprints_match_contract_vectors(tmp_path):
    d = tmp_path / "vk"
    d.mkdir(mode=0o700)
    for i, n in enumerate(("plant", "policy", "cmd", "estop", "obs", "policy_u"), 1):
        p = d / f"{n}.key"
        p.write_bytes(bytes((32 * i + j) & 0xFF for j in range(32)))
        p.chmod(0o600)
    out = subprocess.run([str(SCRIPTS / "aegis_keys.sh"), "fp", str(d)], capture_output=True, text=True, check=True)
    got = dict(ln.split()[:2] for ln in out.stdout.splitlines() if ln.strip())
    assert {k.removesuffix(".key").rstrip(":"): v for k, v in got.items()} == VECTOR_FP


def test_keys_tool_gen_and_refusals(tmp_path):
    d = tmp_path / "keys"
    tool = str(SCRIPTS / "aegis_keys.sh")
    subprocess.run([tool, "gen", str(d)], check=True, capture_output=True)
    assert oct(d.stat().st_mode)[-3:] == "700"
    assert sorted(p.name for p in d.iterdir()) == sorted(f"{n}.key" for n in VECTOR_FP)
    assert all(p.stat().st_size == 32 and oct(p.stat().st_mode)[-3:] == "600" for p in d.iterdir())
    assert subprocess.run([tool, "gen", str(d)], capture_output=True).returncode == 1      # no overwrite
    assert subprocess.run([tool, "gen", str(ROOT / "host_sim" / "k")], capture_output=True).returncode == 1
    assert subprocess.run([tool, "check", str(d)], capture_output=True).returncode == 0
    assert subprocess.run([tool, "bogus"], capture_output=True).returncode == 2


def test_evidence_manifest_lifecycle(tmp_path):
    em = _load("evidence_manifest")
    d = em.begin("verify", tmp_path)
    (d / "out.txt").write_text("hello\n")
    em.write_manifest(d, stream="verify", kind="verify", cmdline=["x"], started_utc=em.utc_now(), result="PASS")
    final = em.finalize(d, "PASS")
    assert (tmp_path / "verify" / "latest").read_text().strip() == final.name
    m = json.loads((final / "manifest.json").read_text())
    assert m["schema"] == "aegis.evidence.v2" and m["result"] == "PASS"
    assert em.check_manifest(final / "manifest.json") == []
    d2 = em.begin("verify", tmp_path)
    em.write_manifest(d2, stream="verify", kind="verify", cmdline=["x"], started_utc=em.utc_now(), result="FAIL")
    failed = em.finalize(d2, "FAIL")
    assert failed.name.endswith("_FAILED")
    assert (tmp_path / "verify" / "latest").read_text().strip() == final.name   # latest moves only on PASS
    (final / "out.txt").write_text("tampered\n")
    assert any("sha256" in e for e in em.check_manifest(final / "manifest.json"))


def test_committed_evidence_manifests_check_clean():
    em = _load("evidence_manifest")
    n, errs = em.check_tree()
    assert not errs, "\n".join(errs)


@pytest.mark.parametrize("script", ["verify_e2e.sh", "deploy_and_run.sh", "world_demo.sh"])
def test_scripts_have_help_and_reject_unknown_flags(script):
    h = subprocess.run([str(SCRIPTS / script), "--help"], capture_output=True, text=True, timeout=30)
    assert h.returncode == 0 and "--" in h.stdout
    bad = subprocess.run([str(SCRIPTS / script), "--no-such-flag"], capture_output=True, text=True, timeout=30)
    assert bad.returncode == 2 and "unknown argument" in bad.stderr


def test_verify_requires_a_target_and_a_known_scenario():
    v = str(SCRIPTS / "verify_e2e.sh")
    assert subprocess.run([v], capture_output=True).returncode == 2
    assert subprocess.run([v, "--target", "mock", "--scenario", "nope"], capture_output=True).returncode == 2
    assert subprocess.run([v, "--target", "mock", "--seed", "x"], capture_output=True).returncode == 2


def test_deploy_commands_are_quoted_and_share_the_hang_threshold():
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AEGIS_", "QNX_"))}
    env.update(QNX_VM_DIR="/nonexistent", QNX_BIN_DIR="/data/a b", AEGIS_TIMING_PROFILE="tcg")
    out = subprocess.run([str(SCRIPTS / "deploy_and_run.sh"), "--proto", "v1", "--print-commands"], env=env,
                         capture_output=True, text=True, check=True).stdout.splitlines()
    assert out[1].startswith(r"/data/a\ b/aegis_resmgr -r -T 250")
    assert " -T 250 " in out[3] and out[3].startswith(r"/data/a\ b/shadow_controller")
    v2 = subprocess.run([str(SCRIPTS / "deploy_and_run.sh", ), "--print-commands"], env=env,
                        capture_output=True, text=True, check=True).stdout.splitlines()
    assert "aegis_primary -R gen3 -k" in v2[2] and "-b 10.0.2.15" in v2[2]


def test_ports_env_is_parsed_as_data_not_sourced(tmp_path):
    vm = tmp_path / "vm"
    vm.mkdir()
    marker = tmp_path / "pwned"
    (vm / "aegis_ports.env").write_text(f"QNX_SSH_PORT=2299\nQNX_VM_CORES=$(touch {marker})\nEVIL=1\n"
                                        f"touch {marker}\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AEGIS_", "QNX_"))}
    env["QNX_VM_DIR"] = str(vm)
    out = subprocess.run(["bash", "-c", 'source scripts/qnx_env.sh; echo "$QNX_SSH_PORT ${EVIL:-unset}"'],
                         cwd=ROOT, env=env, capture_output=True, text=True)
    assert out.stdout.split() == ["2299", "unset"]
    assert not marker.exists()


def test_known_hosts_pin_is_strict():
    env_sh = (SCRIPTS / "qnx_env.sh").read_text()
    assert "StrictHostKeyChecking=yes" in env_sh and "IdentitiesOnly=yes" in env_sh
    pinned = [ln for ln in (SCRIPTS / "qnx_known_hosts").read_text().splitlines() if ln and not ln.startswith("#")]
    assert pinned and all(ln.startswith("[127.0.0.1]:2222 ssh-") for ln in pinned)


def test_net_lock_is_reentrant_for_descendants(tmp_path):
    # A private lock file: the session's real /tmp/aegis-net.lock is held by our own ancestor (make/flock).
    env = dict(os.environ, AEGIS_NET_LOCK=str(tmp_path / "net.lock"))
    nl = [sys.executable, str(SCRIPTS / "net_lock.py")]
    r = subprocess.run(["flock", str(tmp_path / "net.lock"), *nl, "run", "--", *nl, "run", "--", *nl, "status"],
                       env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "ancestor holds it: True" in r.stdout, r.stdout + r.stderr
    assert r.stderr.count("held by an ancestor") == 2


def test_quoted_output_accepts_lines_present_in_the_cited_log():
    good = ("Real output (full log: [`x`](evidence/host/c_build_and_tests.txt)):\n\n```\n"
            "60 checks passed, 0 failed\n```\n")
    assert "quoted-output" not in rules_hit("codelab/CODELAB.md", good)
