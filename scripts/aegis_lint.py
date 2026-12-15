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
# Walked recursively (new v2 trees); vendored and generated content is skipped.
TREE_DIRS = ("host_sim/world", "host_sim/brain", "host_sim/render", "host_sim/campaign", "host_sim/static",
             "qnx_target/src", "qnx_target/fuzz", "qnx_target/tests", "moonshot", "demo", "codelab", "docs")
SKIP_PARTS = {".venv", ".venv-gpu", "node_modules", "vendor", "__pycache__", "evidence", "runs", "out", "mega",
              "history"}
SUFFIXES = (".c", ".h", ".py", ".sh", ".js", ".mjs", ".html", ".css", ".md")
ROOT_DOCS = ("README.md",)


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
            "(\"safety_supervisor\" never matches). Kill what you started by pid / process group "
            "(and on QNX by the pid from a fresh status read), never by name.")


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
            # Integrator: Python string literals also hold prose ("PATIENT & NURSE") and ASS colour codes
            # ("&H00FFFFFF"); a shell background '&' is never followed by an upper-case word or a hex code.
            if path.endswith(".py") and (re.match(r"&[A-Z0-9]", code[m.start():])
                                         or re.match(r"\s&\s+[A-Z]", code[max(0, m.start() - 1):])):
                continue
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


# ------------------------------------------------------------------------- v2 rules (harden)
STATIC_DIR = "host_sim/static/"
CDN = re.compile(r"https?://(?:[\w-]+\.)*(?:jsdelivr\.net|unpkg\.com|cdnjs\.cloudflare\.com|googleapis\.com|"
                 r"gstatic\.com|cloudflare\.com|skypack\.dev|esm\.sh|esm\.run|jspm\.io|bootstrapcdn\.com|"
                 r"jquery\.com|threejs\.org|cdn\.[\w.-]+)", re.I)


def no_unsafe_dom(path: str, text: str) -> Iterator[tuple[int, str]]:
    if not path.startswith(STATIC_DIR) and not path.startswith(("demo/", "moonshot/web/")):
        return
    if path.endswith((".js", ".mjs", ".html")):
        for m in re.finditer(r"\.(innerHTML|outerHTML)\s*[+]?=|\binsertAdjacentHTML\s*\(|\bdocument\.write(ln)?\s*\(",
                             text):
            yield line_of(text, m.start()), (
                f"{m.group(0).strip()}: HTML sinks turn server/user text into markup (XSS from telemetry, slog "
                "or fault names). Build nodes with createElement + textContent (contract §0.6).")


def no_inline_script(path: str, text: str) -> Iterator[tuple[int, str]]:
    if path.startswith(STATIC_DIR):
        for m in re.finditer(r"<script\b(?![^>]*\bsrc=)[^>]*>\s*\S", text, re.I):
            yield line_of(text, m.start()), ("inline <script>: the dashboard CSP is default-src 'self' (no "
                                              "'unsafe-inline'); move the code into a module under /static/js/.")
        for m in re.finditer(r"<[a-z][^>]*\s(on[a-z]+|style)\s*=", text, re.I):
            yield line_of(text, m.start()), (f"inline {m.group(1)}= attribute: blocked by the CSP and a script "
                                              "injection surface; use addEventListener / CSS classes.")


def no_cdn(path: str, text: str) -> Iterator[tuple[int, str]]:
    for n, line in enumerate(text.splitlines(), 1):
        m = CDN.search(line)
        if m:
            yield n, (f"CDN URL {m.group(0)!r}: the demo must run offline and the CSP allows only 'self'. Vendor "
                      "the file under host_sim/static/js/**/vendor/ with its licence notice.")


def _code_only(path: str, text: str) -> str:
    """Comments blanked (line numbers kept) so a comment that states the rule is not a violation."""
    if path.endswith((".c", ".h")):          # comments only: string literals (key file names) are code here
        def blank(m: re.Match) -> str:
            return re.sub(r"[^\n]", " ", m.group(0))
        return re.sub(r"//[^\n]*", blank, re.sub(r"/\*.*?\*/", blank, text, flags=re.S))
    out = []
    for line in text.splitlines(keepends=True):
        out.append(re.sub(r"#.*", "", line) if path.endswith(".py") else line)
    return "".join(out)


HOST_SIDE_QNX_TARGET = ("qnx_target/fuzz/", "qnx_target/tests/")


def key_isolation(path: str, text: str) -> Iterator[tuple[int, str]]:
    code = _code_only(path, text)
    if path.startswith("host_sim/world/") and re.search(r"policy\.key\b|['\"]policy['\"]\s*\)?\s*\]?\s*#?\s*k2",
                                                         code):
        for m in re.finditer(r"policy\.key\b", code):
            if re.search(r"\bnever\b[^\n]{0,40}$", code[max(0, m.start() - 60):m.start()]):
                continue          # e.g. a docstring stating "plantd never opens policy.key"
            yield line_of(text, m.start()), (
                "plantd/world code references policy.key (k2): the protected AI record is signed with k2 so "
                "that the plant cannot forge it (contract §3.2). plantd must never hold k2.")
    if path.startswith(("qnx_target/", "shared/")) and not path.startswith(HOST_SIDE_QNX_TARGET):
        for m in re.finditer(r"policy_u", code):
            yield line_of(text, m.start()), (
                "QNX code references policy_u (k6, the unprotected twin's key). The shield must never be able "
                "to read or produce unprotected-arm records (contract §3.2).")


def no_tracked_keys(path: str, text: str) -> Iterator[tuple[int, str]]:
    yield 1, ("a *.key file is tracked in git. AEGIS keys live outside the repo ($AEGIS_KEY_DIR, 0600); "
              "remove it from history and rotate it (scripts/aegis_keys.sh gen --force).")


USER_FACING = ("README.md", "codelab/", "demo/", "host_sim/static/index.html", "host_sim/static/js/",
               "docs/HAZARDS.md", "moonshot/web/")
CLAIM_OS = re.compile(
    r"\b(?:QNX|Linux|Windows|RTOS|PREEMPT[_-]RT|monolithic)\b[^.\n]{0,60}?\b(?:faster|slower|outperform\w*|beats?|"
    r"lower[- ]latency|more deterministic|less jitter|better (?:latency|jitter|real-?time))\b|"
    r"\b(?:faster|slower|outperform\w*|lower[- ]latency|more deterministic)\b[^.\n]{0,40}?\bthan\s+(?:a\s+|stock\s+|"
    r"vanilla\s+|standard\s+)?(?:Linux|Windows|QNX|a general[- ]purpose OS|monolithic)\b|"
    r"\b\d+(?:\.\d+)?\s*(?:x|×|times)\s+(?:faster|lower|better|less)\b|"
    r"\bunlike\s+(?:Linux|Windows|a general[- ]purpose OS)\b|\bwhy monolithic OS\b", re.I)
CLAIM_ABS = re.compile(r"\b(?:prove[sdn]?|proving|proof|guarantee[sd]?|guaranteeing|certified|certifiable|"
                       r"medical device)\b", re.I)
CLAIM_OK = ("not certified. not a medical device.",)
NEGATION = re.compile(r"\b(?:not|no|never|nor|without|n't|cannot)\b[^.\n]{0,25}$", re.I)


def no_overclaims(path: str, text: str) -> Iterator[tuple[int, str]]:
    if not path.startswith(USER_FACING):
        return
    for n, line in enumerate(text.splitlines(), 1):
        m = CLAIM_OS.search(line)
        if m:
            yield n, (f"comparative OS-performance claim {m.group(0)!r}: not allowed under the QNX non-commercial "
                      "licence (contract §0.6). Report this system's own measured invariants instead.")
        low = line.lower()
        for c in CLAIM_OK:
            low = low.replace(c, " " * len(c))
        for m in CLAIM_ABS.finditer(low):
            if NEGATION.search(low[:m.start()]):
                continue
            yield n, (f"absolute claim {line[m.start():m.end()]!r} in a user-facing file: say what was measured "
                      "(\"held in N runs\", \"model-checked within <bounds>\") (contract §0.6, DEMO3-05).")


def recv_msg_trunc(path: str, text: str) -> Iterator[tuple[int, str]]:
    if not path.startswith("qnx_target/src/"):
        return
    code = strip_c(text)
    for m in re.finditer(r"\brecv(?:from|msg)?\s*\(", code):
        depth, i = 0, m.end() - 1
        while i < len(code):
            depth += {"(": 1, ")": -1}.get(code[i], 0)
            if depth == 0:
                break
            i += 1
        tail = code[i + 1:i + 400]
        if m.group(0).startswith("recvmsg") and re.search(r"msg_flags\s*&\s*MSG_TRUNC", tail):
            continue      # recvmsg reports truncation in msghdr.msg_flags, which the caller checks
        if "MSG_TRUNC" not in code[m.start():i + 1]:
            yield line_of(text, m.start()), (
                "recv without MSG_TRUNC: an oversized datagram is silently truncated to the buffer and its real "
                "length is lost, so the exact-length check (contract §3.11) cannot reject it. Pass MSG_TRUNC "
                "and compare the returned length with the expected size.")


def no_pkill_f(path: str, text: str) -> Iterator[tuple[int, str]]:
    msg = ("pkill/pgrep -f matches any process whose command line contains the pattern (other users' runs, "
           "editors, this agent's own shell). Kill what you started by pid / process group (contract §0.2).")
    if path.endswith(".py"):
        for n, line in enumerate(_code_only(path, text).splitlines(), 1):
            if re.search(r"\bnever\b[^\n]{0,10}`?p(kill|grep)", line):
                continue          # prose stating the rule ("never `pkill -f <name>`")
            if re.search(r"['\"]p(kill|grep)['\"]", line) and re.search(r"['\"]-[a-zA-Z0-9]*f[a-zA-Z0-9]*['\"]", line):
                yield n, msg
            elif re.search(r"\bp(kill|grep)\s+(-\S+\s+)*-[a-zA-Z0-9]*f", line.split("#", 1)[0]):
                yield n, msg
    else:
        for n, line in enumerate(text.splitlines(), 1):
            if re.search(r"\bp(kill|grep)\s+(-\S+\s+)*-[a-zA-Z0-9]*f", line.split("#", 1)[0]):
                yield n, msg


def no_insecure_ssh(path: str, text: str) -> Iterator[tuple[int, str]]:
    for m in re.finditer(r"StrictHostKeyChecking\s*[= ]\s*['\"]?(no|accept-new|off)\b|UserKnownHostsFile\s*[= ]\s*"
                         r"['\"]?/dev/null", text, re.I):
        if re.match(r"['\"]?\s+not\s+in\b", text[m.end():m.end() + 12]):
            continue      # a test asserting the insecure option is absent
        yield line_of(text, m.start()), (
            f"{m.group(0)!r}: accepts any host key, so anything that answers on the forwarded port gets the "
            "operator's commands (slay, estop). Pin the guest key: scripts/qnx_known_hosts via "
            "scripts/aegis_known_hosts.sh pin (SCRIPTS1-04).")


FULL_LOG = re.compile(r"full log:\s*\[?`?([\w./-]+)`?\]?(?:\(([\w./-]+)\))?")
COUNT_LINE = re.compile(r"\b\d+ (?:checks )?(?:passed|failed)\b|\bviolations=\d+")


def quoted_output(path: str, text: str) -> Iterator[tuple[int, str]]:
    """'Real output ... (full log: <file>)' excerpts must be lines of that file (HONESTY1-05)."""
    if not path.startswith(("README.md", "codelab/")):
        return
    lines = text.splitlines()
    base = (ROOT / path).parent
    for i, line in enumerate(lines):
        m = FULL_LOG.search(line)
        if not m:
            continue
        cited = base / (m.group(2) or m.group(1))
        j = i
        while j < len(lines) and j < i + 6 and not lines[j].startswith("```"):
            j += 1
        if j >= len(lines) or not lines[j].startswith("```"):
            continue
        try:
            log = " ".join(cited.read_text(errors="replace").split())
        except OSError:
            yield i + 1, f"excerpt cites {m.group(2) or m.group(1)}, which does not exist"
            continue
        k = j + 1
        while k < len(lines) and not lines[k].startswith("```"):
            q = lines[k].strip(" =")
            if COUNT_LINE.search(q) and " ".join(q.split()) not in log:
                yield k + 1, (f"excerpt line {q!r} is not in the log it cites ({m.group(2) or m.group(1)}): "
                              "regenerate the excerpt from the cited file (HONESTY1-05).")
            k += 1


# --- cross-file rule: test doubles stay in their own stream's tests (contract §10.3)
TEST_DOUBLE = "# TEST DOUBLE"


def ownership() -> list[tuple[str, str]]:
    """(glob, stream) rows of contract §8, most specific first."""
    rows = []
    try:
        text = (ROOT / "docs/mega/CONTRACT.md").read_text()
    except OSError:
        return rows
    for line in text.splitlines():
        m = re.match(r"\|\s*([a-z][\w-]*)\s*\|(.+)\|\s*$", line)
        if not m or "`" not in m.group(2):
            continue
        for g in re.findall(r"`([^`]+)`", m.group(2)):
            if "/" in g or "." in g:
                rows.append((g.split(" ")[0], m.group(1)))
    return sorted(rows, key=lambda r: -len(r[0]))


def _glob_match(path: str, pattern: str) -> bool:
    rx = re.escape(pattern).replace(r"\*\*", ".*").replace(r"\*", "[^/]*")
    return re.fullmatch(rx, path) is not None


def owner_of(path: str, rows: list[tuple[str, str]]) -> str | None:
    for g, stream in rows:
        if _glob_match(path, g):
            return stream
    return None


def test_double_scope(files: dict[str, str], rows: list[tuple[str, str]] | None = None) -> Iterator[Finding]:
    rows = ownership() if rows is None else rows
    doubles = {Path(p).stem: p for p, t in files.items() if p.endswith(".py") and TEST_DOUBLE in t}
    for p, stem in ((p, Path(p).stem) for p in doubles.values()):
        if "/tests/" not in f"/{p}":
            yield Finding("test-double-scope", p, 1, "a TEST DOUBLE module must live in a tests/ directory")
    if not doubles:
        return
    imp = re.compile(r"^\s*(?:from\s+([\w.]+)\s+import|import\s+([\w.]+))", re.M)
    for p, text in files.items():
        if not p.endswith(".py"):
            continue
        for m in imp.finditer(text):
            mod = (m.group(1) or m.group(2)).split(".")[-1]
            if mod in doubles and doubles[mod] != p:
                src = doubles[mod]
                same = owner_of(p, rows) == owner_of(src, rows) and "/tests/" in f"/{p}"
                if not same:
                    yield Finding("test-double-scope", p, line_of(text, m.start()),
                                  f"imports TEST DOUBLE {src} (owner {owner_of(src, rows)}) from outside that "
                                  "stream's tests: stand-ins never leak into other streams or shipped code "
                                  "(contract §10.3). Use the real module after merge.")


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
    Rule("no-unsafe-dom", (".js", ".mjs", ".html"), no_unsafe_dom,
         ("host_sim/static/js/x.js", "row.innerHTML = `<td>${ev.text}</td>`;\n")),
    Rule("no-inline-script", (".html",), no_inline_script,
         ("host_sim/static/index.html", '<button onclick="go()">x</button>\n<script>boot()</script>\n')),
    Rule("no-cdn", (".js", ".mjs", ".html", ".css", ".py"), no_cdn,
         ("host_sim/static/index.html", '<script src="https://unpkg.com/three@0.160.0/build/three.module.js">\n')),
    Rule("key-isolation", (".py", ".c", ".h"), key_isolation,
         ("host_sim/world/scenarios/plantd.py", 'k2 = (key_dir / "policy.key").read_bytes()\n')),
    Rule("no-tracked-keys", (".key",), no_tracked_keys, ("host_sim/runs/x/plant.key", "")),
    Rule("no-overclaims", (".md", ".html", ".js", ".py"), no_overclaims,
         ("README.md", "QNX is 3x faster than Linux and the barrier guarantees safety.\n")),
    Rule("recv-msg-trunc", (".c", ".h"), recv_msg_trunc,
         ("qnx_target/src/x.h", "n = recvfrom(s, &rx, sizeof rx, 0, (struct sockaddr *)&a, &al);\n")),
    Rule("no-pkill-f", (".py", ".sh", "Makefile"), no_pkill_f,
         ("host_sim/x.py", 'subprocess.run(["pkill", "-9", "-f", name])\n')),
    Rule("quoted-output", (".md",), quoted_output,
         ("codelab/CODELAB.md", "Real output (full log: [`x`](evidence/host/c_build_and_tests.txt)):\n\n```\n"
                                "999 checks passed, 0 failed\n```\n")),
    Rule("no-insecure-ssh", (".py", ".sh"), no_insecure_ssh,
         ("scripts/x.sh", "ssh -o StrictHostKeyChecking=no root@127.0.0.1 true\n")),
)
REPO_RULES = {"test-double-scope": (
    test_double_scope,
    {"host_sim/tests/test_world_x.py": "# TEST DOUBLE (contract §10.3)\ndef reply(): ...\n",
     "host_sim/dashboard_server.py": "from test_world_x import reply\n"},
    [("host_sim/tests/test_world*.py", "scenarios"), ("host_sim/dashboard_server.py", "ui-back")])}

# Existing violations in files owned by other streams (contract §8: harden may not edit them). Each entry names
# the owner and the request filed in docs/mega/requests/harden.md. Listed findings are reported as KNOWN and do
# not fail the lint; an entry that no longer matches anything fails it (so fixed debt is removed, not hidden).
KNOWN_DEBT: dict[tuple[str, str], str] = {
    ("recv-msg-trunc", "qnx_target/src/aegis_ctrl.h"): "qnx-core: v2 drain uses MSG_TRUNC + exact length (§3.11)",
}


def repo_files() -> Iterator[Path]:
    seen: set[Path] = set()

    def ok(p: Path) -> bool:
        rel = p.relative_to(ROOT).parts
        return (p.is_file() and p not in LINT_FIXTURES and p not in seen and p.suffix in SUFFIXES
                and not SKIP_PARTS.intersection(rel[:-1]))
    for d in (*C_DIRS, *PY_DIRS, *SH_DIRS):
        for p in sorted((ROOT / d).glob("*")):
            if ok(p) and p.suffix in (".c", ".h", ".py", ".sh"):
                seen.add(p)
                yield p
    for d in TREE_DIRS:
        for p in sorted((ROOT / d).rglob("*")):
            if ok(p):
                seen.add(p)
                yield p
    for extra in (*(ROOT / f for f in ROOT_DOCS), ROOT / "Makefile", ROOT / "qnx_target" / "Makefile"):
        if extra.is_file() and extra not in seen:
            seen.add(extra)
            yield extra


def applies(rule: Rule, path: str) -> bool:
    return any(path.endswith(s) for s in rule.suffixes)


def run_rules(path: str, text: str) -> list[Finding]:
    return [Finding(r.name, path, n, msg) for r in RULES if applies(r, path) for n, msg in r.check(path, text)]


def tracked_keys() -> list[str]:
    try:
        out = subprocess.run(["git", "ls-files", "-z", "--", "*.key"], cwd=ROOT, capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        return []
    return [p for p in out.stdout.decode().split("\0") if p]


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


def lint_repo_all() -> list[Finding]:
    findings: list[Finding] = []
    files: dict[str, str] = {}
    for p in repo_files():
        rel = str(p.relative_to(ROOT))
        files[rel] = p.read_text(errors="replace")
        findings += run_rules(rel, files[rel])
    for k in tracked_keys():
        findings += run_rules(k, "")
    for name, (fn, _, _) in REPO_RULES.items():
        findings += list(fn(files))
    return findings + shellcheck()


def split_known(findings: list[Finding]) -> tuple[list[Finding], list[Finding], list[str]]:
    known = [f for f in findings if (f.rule, f.path) in KNOWN_DEBT]
    new = [f for f in findings if (f.rule, f.path) not in KNOWN_DEBT]
    hit = {(f.rule, f.path) for f in known}
    stale = [f"KNOWN_DEBT entry {k} no longer matches: remove it" for k in KNOWN_DEBT if k not in hit]
    return new, known, stale


def lint_repo() -> list[Finding]:
    """Findings that fail the lint: new ones plus stale KNOWN_DEBT entries."""
    new, _, stale = split_known(lint_repo_all())
    return new + [Finding("known-debt", "scripts/aegis_lint.py", 1, s) for s in stale]


def self_test() -> list[str]:
    failures = []
    for r in RULES:
        path, text = r.bad_sample
        if not any(f.rule == r.name for f in run_rules(path, text)):
            failures.append(f"rule {r.name} did not fire on its bad sample")
    for name, (fn, files, rows) in REPO_RULES.items():
        if not any(f.rule == name for f in fn(files, rows)):
            failures.append(f"rule {name} did not fire on its bad sample")
    return failures


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        failures = self_test()
        for f in failures:
            print(f)
        total = len(RULES) + len(REPO_RULES)
        print(f"aegis_lint self-test: {total - len(failures)}/{total} rules fire on their bad sample")
        return 1 if failures else 0
    new, known, stale = split_known(lint_repo_all())
    for f in new:
        print(f)
    for s in stale:
        print(f"scripts/aegis_lint.py:1: [known-debt] {s}")
    for f in known:
        print(f"KNOWN ({KNOWN_DEBT[(f.rule, f.path)]}): {f}")
    print(f"aegis_lint: {len(new) + len(stale)} finding(s), {len(known)} known debt in other streams' files, "
          f"{len(RULES) + len(REPO_RULES)} rules + shellcheck")
    return 1 if new or stale else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
