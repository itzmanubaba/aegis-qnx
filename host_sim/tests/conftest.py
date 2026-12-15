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
