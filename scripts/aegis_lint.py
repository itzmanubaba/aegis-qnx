#!/usr/bin/env python3
"""AEGIS-QNX project lint: every rule is a past defect turned into a deterministic check.

Each rule names the failure it prevents and how to fix the root cause. Rules carry a
known-bad sample; `--self-test` proves each one fires, so none can pass vacuously.

    python3 scripts/aegis_lint.py              lint the repository (exit 1 on findings)
    python3 scripts/aegis_lint.py --self-test  prove every rule catches its bad sample
"""
from __future__ import annotations

import io
import re
import shutil
import subprocess
import sys
import tokenize
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

SELF = Path(__file__).resolve()
ROOT = SELF.parent.parent
LINT_FIXTURES = {SELF, ROOT / "host_sim" / "tests" / "test_lint.py"}
C_DIRS = ("qnx_target/src", "qnx_target/compat", "qnx_target/linux_mock", "qnx_target/tests", "shared")
PY_DIRS = ("host_sim", "host_sim/tests", "scripts", "demo")
SH_DIRS = ("scripts", "formal")


@dataclass(frozen=True)
class Finding:
    rule: str
    path: str
    line: int
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: [{self.rule}] {self.message}"


@dataclass(frozen=True)
class Rule:
    name: str
    suffixes: tuple[str, ...]
    check: Callable[[str, str], Iterator[tuple[int, str]]]
    bad_sample: tuple[str, str]


def strip_c(text: str) -> str:
    """Blank C comments and literals while keeping line numbers stable."""
    def blank(m: re.Match) -> str:
        return re.sub(r"[^\n]", " ", m.group(0))
    text = re.sub(r"/\*.*?\*/", blank, text, flags=re.S)
    text = re.sub(r"//[^\n]*", blank, text)
    text = re.sub(r'"(\\.|[^"\\\n])*"', blank, text)
    return re.sub(r"'(\\.|[^'\\\n])'", blank, text)


def comments(text: str, suffix: str) -> Iterator[tuple[int, str]]:
    if suffix in (".c", ".h"):
        for m in re.finditer(r"/\*.*?\*/|//[^\n]*", text, flags=re.S):
            yield text.count("\n", 0, m.start()) + 1, m.group(0)
    elif suffix == ".py":
        try:
            for tok in tokenize.generate_tokens(io.StringIO(text).readline):
                if tok.type == tokenize.COMMENT:
                    yield tok.start[0], tok.string
        except (tokenize.TokenError, IndentationError):
            return
    else:
        for n, line in enumerate(text.splitlines(), 1):
            if "#" in line and not line.lstrip().startswith("#!"):
                yield n, line[line.index("#"):]


def line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


# ------------------------------------------------------------------------------- rules
def include_order(path: str, text: str) -> Iterator[tuple[int, str]]:
    io_pos = text.find("#include <sys/iofunc.h>")
    disp_pos = text.find("#include <sys/dispatch.h>")
    if io_pos >= 0 and disp_pos >= 0 and disp_pos < io_pos:
        yield line_of(text, disp_pos), (
            "<sys/dispatch.h> is included before <sys/iofunc.h>. On QNX 8.0 dispatch.h then defines "
            "RESMGR_OCB_T as void*, so every io_* handler signature mismatches under qcc (host gcc "
            "never sees it). Include <sys/iofunc.h> first.")


def exclusive_ctrl_port(path: str, text: str) -> Iterator[tuple[int, str]]:
    code = strip_c(text)
    for m in re.finditer(r"\bSO_REUSE(ADDR|PORT)\b", code):
        yield line_of(text, m.start()), (
            "SO_REUSEADDR/SO_REUSEPORT on the control socket lets a second controller bind UDP "
            ":5555 while the first still drives the plant (split brain). The exclusive bind IS the "
            "right-to-drive lock; resolve contention with the handover protocol in shm instead.")
    if path.endswith("aegis_ctrl.h") and "FD_CLOEXEC" not in code:
        yield 1, ("aegis_ctrl_bind() must set FD_CLOEXEC: otherwise posix_spawn() hands the shadow's "
                  ":5555 socket to the respawned primary and the port is never released.")


def no_pkill_exact(path: str, text: str) -> Iterator[tuple[int, str]]:
    for m in re.finditer(r"\bp(kill|grep)\b[^\n]*\s-[a-zA-Z0-9]*x\b", text):
        yield line_of(text, m.start()), (
            "pkill/pgrep -x matches /proc comm, which Linux truncates to 15 chars "
            "(\"safety_supervisor\" never matches). Use -f with an anchored pattern, e.g. "
            "pkill -f '(^|/)safety_supervisor( |$)'.")


def tcg_cpu_model(path: str, text: str) -> Iterator[tuple[int, str]]:
    if not path.endswith("bootstrap_qnx_qemu.sh"):
        return
    for m in re.finditer(r"-cpu\s+max\b(,[-+\w,]*)?", text):
        if "-avx2" not in (m.group(1) or ""):
            yield line_of(text, m.start()), (
                "-cpu max under TCG exposes AVX2 that QEMU emulates incorrectly for OpenSSL, so QNX "
                "sshd dies with 'Memory fault'. Use -cpu max,-avx2 (KVM keeps -cpu host).")
    for m in re.finditer(r"-drive\s+[^\n]*?\bif=(\w+)", text):
        if m.group(1) != "ide":
            yield line_of(text, m.start()), (
                f"disk attached with if={m.group(1)}: the mkqnximage x86_64 image boots from IDE "
                "(as its runimage does). Use if=ide.")


EXCUSE = re.compile(r"\b(TODO|FIXME|XXX|HACK|KLUDGE)\b|\bwork-?around\b|\bhack(y|ish)?\b", re.I)


def no_excuse_comments(path: str, text: str) -> Iterator[tuple[int, str]]:
    for n, c in comments(text, Path(path).suffix or ".sh"):
        m = EXCUSE.search(c)
        if m:
            yield n, (f"comment contains {m.group(0)!r}. Fix the root cause in the owning "
                      "abstraction instead of annotating a workaround; record open work as an issue.")


PROTOCOL_H = "shared/protocol.h"


def ctrl_port_literal(path: str, text: str) -> Iterator[tuple[int, str]]:
    port = re.search(r"#define\s+AEGIS_UDP_CTRL_PORT\s+(\d+)", (ROOT / PROTOCOL_H).read_text()).group(1)
    msg = (f"literal control port {port}: the single source of truth is AEGIS_UDP_CTRL_PORT in "
           f"{PROTOCOL_H} (C) / aegis_proto.CTRL_PORT (Python) / GUEST_UDP_PORT (QEMU forward).")
    if path.endswith(".py") and not path.endswith("aegis_proto.py"):
        try:
            for tok in tokenize.generate_tokens(io.StringIO(text).readline):
                if tok.type == tokenize.NUMBER and tok.string == port:
                    yield tok.start[0], msg
        except (tokenize.TokenError, IndentationError):
            return
    elif path.endswith((".c", ".h")) and not path.endswith("protocol.h"):
        for m in re.finditer(r"\b" + port + r"\b", strip_c(text)):
            yield line_of(text, m.start()), msg
    elif path.endswith(".sh"):
        for m in re.finditer(r"^GUEST_UDP_PORT=(\d+)", text, flags=re.M):
            if m.group(1) != port:
                yield line_of(text, m.start()), f"GUEST_UDP_PORT={m.group(1)} disagrees with {PROTOCOL_H} ({port})."


BACKGROUND = re.compile(r"(?<![&>|])&(?![&>\d])")


def python_strings(text: str) -> Iterator[tuple[int, str]]:
    """Yield (line, value) for every string literal; f-string pieces are joined."""
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, IndentationError):
        return
    fstr: list[str] = []
    fline = 0
    for tok in toks:
        name = tokenize.tok_name[tok.type]
        if name == "STRING":
            yield tok.start[0], tok.string
        elif name == "FSTRING_START":
            fstr, fline = [], tok.start[0]
        elif name == "FSTRING_MIDDLE":
            fstr.append(tok.string)
        elif name == "OP" and tok.string in "{}":
            fstr.append("X")
        elif name == "FSTRING_END":
            yield fline, "".join(fstr)


def shell_commands(path: str, text: str) -> Iterator[tuple[int, str]]:
    if path.endswith(".py"):
        for n, s in python_strings(text):
            if not s.lstrip("rbfuRBFU").startswith(('"""', "'''")):
                yield n, s
    else:
        for n, line in enumerate(text.splitlines(), 1):
            yield n, line.split("#", 1)[0]


def remote_background_redirects(path: str, text: str) -> Iterator[tuple[int, str]]:
    for n, code in shell_commands(path, text):
        for m in BACKGROUND.finditer(code):
            seg = re.split(r"[;\n]|&&|\|\||(?<![&>|])&(?![&>\d])", code[:m.start()])[-1]
            if not seg.strip():
                continue
            if "</dev/null" not in seg or ">" not in seg.replace("</dev/null", ""):
                yield n, ("backgrounded command without '</dev/null >log 2>&1': a child that still holds "
                          "ssh's stdin/stdout keeps the session open, so deploy hangs. Redirect all "
                          "three streams for every '&' command (and never background 'cd X && cmd').")


SSH_CMD = re.compile(r"(^|[;&|(]|\$\()\s*(ssh|scp)\s+[-\"$]")
SSH_HELPERS = {"scripts/qnx_env.sh": "qnx_ssh()", "host_sim/target.py": "class QnxSshTarget"}


def shared_ssh_channel(path: str, text: str) -> Iterator[tuple[int, str]]:
    msg = ("raw ssh/scp: every guest command must go through qnx_ssh (shell) or QnxSshTarget (Python), "
           "which share one ControlMaster channel. Fresh key exchanges are slow on an emulated guest "
           "and abandoned ones pile up as pre-auth sshd children that starve the guest's sshd.")
    if path in SSH_HELPERS:
        if "ControlMaster=auto" not in text or "aegis-cm-" not in text:
            yield 1, f"{SSH_HELPERS[path]} must use ControlMaster=auto with the shared aegis-cm-<port> ControlPath."
        return
    if path.endswith(".py"):
        for n, s in python_strings(text):
            if s.strip("\"'") in ("ssh", "scp"):
                yield n, msg
    else:
        for n, line in enumerate(text.splitlines(), 1):
            code = line.split("#", 1)[0]
            if not code.lstrip().startswith(("echo", "printf")) and SSH_CMD.search(code):
                yield n, msg


RULES: tuple[Rule, ...] = (
    Rule("include-order", (".c", ".h"), include_order,
         ("qnx_target/src/x.c", "#include <sys/dispatch.h>\n#include <sys/iofunc.h>\n")),
    Rule("exclusive-ctrl-port", (".c", ".h"), exclusive_ctrl_port,
         ("qnx_target/src/x.c", "setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);\n")),
    Rule("no-pkill-exact", (".py", ".sh", "Makefile"), no_pkill_exact,
         ("scripts/x.sh", "pkill -9 -x safety_supervisor\n")),
    Rule("tcg-cpu-model", (".sh",), tcg_cpu_model,
         ("scripts/bootstrap_qnx_qemu.sh", 'ACCEL="-accel tcg -cpu max"\n-drive file=d,if=virtio\n')),
    Rule("no-excuse-comments", (".c", ".h", ".py", ".sh"), no_excuse_comments,
         ("host_sim/x.py", "x = 1  # hacky workaround until the bridge is fixed\n")),
    Rule("ctrl-port-literal", (".c", ".h", ".py", ".sh"), ctrl_port_literal,
         ("host_sim/x.py", "port = getattr(t, 'udp_port', 5555)\n")),
    Rule("remote-background-redirects", (".py", ".sh"), remote_background_redirects,
         ("scripts/x.sh", 'qnx_ssh "cd /data/aegis && ./safety_supervisor &"\n')),
    Rule("shared-ssh-channel", (".py", ".sh"), shared_ssh_channel,
         ("scripts/x.sh", 'out=$(ssh -p "$QNX_SSH_PORT" root@127.0.0.1 uname)\n')),
)


def repo_files() -> Iterator[Path]:
    seen: set[Path] = set()
    for d in (*C_DIRS, *PY_DIRS, *SH_DIRS):
        for p in sorted((ROOT / d).glob("*")):
            if p in LINT_FIXTURES or not p.is_file() or p in seen or p.suffix not in (".c", ".h", ".py", ".sh"):
                continue
            seen.add(p)
            yield p
    for extra in (ROOT / "Makefile", ROOT / "qnx_target" / "Makefile"):
        yield extra


def applies(rule: Rule, path: str) -> bool:
    return any(path.endswith(s) for s in rule.suffixes)


def run_rules(path: str, text: str) -> list[Finding]:
    return [Finding(r.name, path, n, msg) for r in RULES if applies(r, path) for n, msg in r.check(path, text)]


def shellcheck() -> list[Finding]:
    if not shutil.which("shellcheck"):
        return [Finding("shellcheck", "scripts", 0, "shellcheck not installed (apt-get install shellcheck)")]
    scripts = sorted(str(p) for d in SH_DIRS for p in (ROOT / d).glob("*.sh"))
    out = subprocess.run(["shellcheck", "-x", "-S", "warning", "-f", "gcc", *scripts],
                         capture_output=True, text=True, cwd=ROOT / "scripts")
    found = []
    for ln in out.stdout.splitlines():
        m = re.match(r"(.+?):(\d+):\d+: (.*)", ln)
        if m:
            found.append(Finding("shellcheck", str(Path(m.group(1)).resolve().relative_to(ROOT)),
                                 int(m.group(2)), m.group(3)))
    return found


def lint_repo() -> list[Finding]:
    findings: list[Finding] = []
    for p in repo_files():
        findings += run_rules(str(p.relative_to(ROOT)), p.read_text())
    return findings + shellcheck()


def self_test() -> list[str]:
    failures = []
    for r in RULES:
        path, text = r.bad_sample
        if not any(f.rule == r.name for f in run_rules(path, text)):
            failures.append(f"rule {r.name} did not fire on its bad sample")
    return failures


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        failures = self_test()
        for f in failures:
            print(f)
        print(f"aegis_lint self-test: {len(RULES) - len(failures)}/{len(RULES)} rules fire on their bad sample")
        return 1 if failures else 0
    findings = lint_repo()
    for f in findings:
        print(f)
    print(f"aegis_lint: {len(findings)} finding(s), {len(RULES)} rules + shellcheck")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
