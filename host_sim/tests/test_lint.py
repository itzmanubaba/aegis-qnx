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
