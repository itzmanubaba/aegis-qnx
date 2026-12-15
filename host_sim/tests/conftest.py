"""Shared pytest fixtures and gates (contract §10.4; owned by harden).

Fixtures: keyring, free_udp_port, free_http_port, run_dir, net_lock.
Markers:  gpu, qnx, slow.
Gate:     a test that is SKIPPED fails the session unless it is marked gpu or qnx (contract §0.6:
          "skip a test to make CI pass" is forbidden). Deselect GPU/QNX tests with -m instead.
"""
from __future__ import annotations

import hashlib
import os
import socket
import sys
from pathlib import Path

import pytest

HOST_SIM = Path(__file__).resolve().parent.parent
ROOT = HOST_SIM.parent
sys.path.insert(0, str(HOST_SIM))

KEY_NAMES = ("plant", "policy", "cmd", "estop", "obs", "policy_u")
ALLOWED_SKIP_MARKERS = ("gpu", "qnx")


def pytest_configure(config):
    # Integrator: decide ONCE, at session start, whether our caller (flock/make) holds the net lock, and export
    # AEGIS_NET_LOCK_HELD=1 so code that takes the lock itself (moonshot.v1.stack.net_lock, demo) inherits it.
    # A per-call /proc ancestor check inside a long session was seen to miss and self-deadlock (full-suite run
    # 2026-12-15: test_moonshot_stack waited 20 min on the lock its own parent flock held).
    try:
        sys.path.insert(0, str(ROOT / "scripts"))
        import net_lock as _nl
        if _nl.held_by_ancestor():
            os.environ["AEGIS_NET_LOCK_HELD"] = "1"
    except Exception:  # noqa: BLE001 - fall back to per-call checks
        pass
    # Integrator: render-3d and the scenario fixtures are merged into this tree, so the UI integration tests that
    # used to need cross-stream env hooks run by default against the in-tree module + fixture (the skip gate made
    # them fail the session otherwise). Callers can still point them elsewhere.
    # The fixture is render-3d's SYNTHETIC one (WS envelope frames), generated from the vendored Menagerie Gen3 by
    # render-3d's own tool (~8 s) into host_sim/runs/ (gitignored); the scenarios recording has another format.
    fx = HOST_SIM / "runs" / "render3d_fixture" / "fixture.jsonl"
    men = ROOT / "third_party" / "menagerie"
    if not fx.exists() and (men / "kinova_gen3" / "gen3.xml").exists() and "AEGIS_UI_RENDER_FIXTURE" not in os.environ:
        import subprocess
        fx.parent.mkdir(parents=True, exist_ok=True)
        tmp = fx.with_suffix(".tmp")
        r = subprocess.run([sys.executable, str(HOST_SIM / "static" / "assets" / "tools" / "make_fixture.py"),
                            "--menagerie", str(men), "--out", str(tmp)], capture_output=True, text=True, timeout=300)
        if r.returncode == 0:
            tmp.replace(fx)
    if (HOST_SIM / "static" / "js" / "scene3d" / "index.js").exists() and fx.exists():
        os.environ.setdefault("AEGIS_UI_SCENE3D_STATIC", str(HOST_SIM / "static"))
        os.environ.setdefault("AEGIS_UI_RENDER_FIXTURE", str(fx))
    os.environ.setdefault("AEGIS_UI_EVIDENCE", str(HOST_SIM / "runs" / "ui_front_test_screens"))   # gitignored
    config.addinivalue_line("markers", "gpu: needs a CUDA GPU (run with -m gpu; may skip without one)")
    config.addinivalue_line("markers", "qnx: needs the live QNX guest (integrator only; may skip without it)")
    config.addinivalue_line("markers", "slow: takes more than ~30 s")


_BAD_SKIPS: list[str] = []


def pytest_runtest_logreport(report):
    if report.skipped and not hasattr(report, "wasxfail"):
        kw = report.keywords
        if not any(m in kw for m in ALLOWED_SKIP_MARKERS):
            reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else str(report.longrepr)
            _BAD_SKIPS.append(f"{report.nodeid}: {reason}")


def pytest_sessionfinish(session, exitstatus):
    if _BAD_SKIPS and os.environ.get("AEGIS_ALLOW_SKIPS") != "1":
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    bad = _BAD_SKIPS
    if bad:
        verdict = "ignored (AEGIS_ALLOW_SKIPS=1)" if os.environ.get("AEGIS_ALLOW_SKIPS") == "1" else "FAILS the run"
        terminalreporter.section("AEGIS skip gate")
        terminalreporter.write_line(f"{len(bad)} skipped test(s) without a gpu/qnx marker -> {verdict}:")
        for b in bad:
            terminalreporter.write_line(f"  {b}")


def _free_port(kind: int) -> int:
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def free_udp_port() -> int:
    """An ephemeral loopback UDP port (bind it promptly: another process may take it)."""
    return _free_port(socket.SOCK_DGRAM)


@pytest.fixture
def free_http_port() -> int:
    """An ephemeral loopback TCP port for a test HTTP server."""
    return _free_port(socket.SOCK_STREAM)


class Keyring(dict):
    """{name: 32 random bytes} for the six §3.2 keys, written 0600 into `dir` (0700)."""

    def __init__(self, directory: Path):
        super().__init__()
        self.dir = directory
        directory.mkdir(mode=0o700)
        for n in KEY_NAMES:
            k = os.urandom(32)
            p = directory / f"{n}.key"
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(k)
            self[n] = k

    def fp(self, name: str) -> str:
        return hashlib.sha256(self[name]).hexdigest()[:8]


@pytest.fixture
def keyring(tmp_path, monkeypatch) -> Keyring:
    """Fresh keys per test (never the operator's keys); AEGIS_KEY_DIR points at them."""
    kr = Keyring(tmp_path / "keys")
    monkeypatch.setenv("AEGIS_KEY_DIR", str(kr.dir))
    return kr


@pytest.fixture
def run_dir(tmp_path, monkeypatch) -> Path:
    """A private 0700 AEGIS_RUN_DIR per test, plus a private shm name for the mock."""
    d = tmp_path / "run"
    d.mkdir(mode=0o700)
    monkeypatch.setenv("AEGIS_RUN_DIR", str(d))
    monkeypatch.setenv("AEGIS_SHM_NAME", f"/aegis_state_{os.getuid()}_{os.getpid()}_{tmp_path.name[-12:]}")
    return d


@pytest.fixture
def net_lock():
    """Hold /tmp/aegis-net.lock for the test (inherited if `flock`/make already holds it)."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import net_lock as nl  # scripts/net_lock.py
    with nl.hold() as how:
        yield how
