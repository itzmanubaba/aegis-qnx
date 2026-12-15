"""Replay of the fuzz stream's committed artefacts as regression tests (no clang needed: gcc + ASan/UBSan).

* golden: the v2 reference (TEST DOUBLE, contract §10.3) passes FIPS 180-4 / RFC 4231 vectors and
  reproduces every CONTRACT §3.10 golden tag and sha256.
* corpus: every committed corpus/seed input of every harness runs clean (no sanitizer report, no new
  oracle), with the oracles of already-filed findings muted -- any *new* property violation or memory
  error on those inputs fails the build.
* reproducers: every qnx_target/fuzz/crashes/<harness>/<sig>.bin is a strict-xfail test that raises
  ``StillReproduces`` while the bug is present. When the owner fixes it the test XPASSes and the strict
  marker turns the run red, so the marker (and the reproducer) get retired deliberately. Any *other*
  failure (wrong signature, build error) is a real test failure.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FUZZ = ROOT / "qnx_target" / "fuzz"
HARNESSES = ["fuzz_v1_rx", "fuzz_v1_devparse", "fuzz_v1_status", "fuzz_v1_cbf", "fuzz_v2_open",
             "fuzz_v2_devparse"]
ORACLE_RE = re.compile(r"AEGIS-ORACLE (\S+):")
FINDINGS = json.loads((FUZZ / "crashes" / "FINDINGS.json").read_text())


class StillReproduces(AssertionError):
    """The filed bug is still present (expected until its owner fixes it)."""


@pytest.fixture(scope="session")
def replay_bins():
    assert shutil.which("gcc"), "gcc is required to build the fuzz replay drivers"
    r = subprocess.run(["make", "-s", "-C", str(FUZZ), "-k", "replay"], capture_output=True, text=True)
    missing = [h for h in HARNESSES if not (FUZZ / "build" / "replay" / h).exists()]
    assert r.returncode == 0 and not missing, (
        f"fuzz replay build failed (harnesses {missing}); if qnx-core changed the v1 sources, port or retire "
        f"the v1 harnesses in qnx_target/fuzz/v1/:\n{r.stdout[-3000:]}{r.stderr[-3000:]}")
    return FUZZ / "build" / "replay"


def _run(binary: Path, inputs: list[Path], mute: str):
    env = dict(os.environ, AEGIS_FUZZ_MUTE=mute, ASAN_OPTIONS="detect_leaks=0:abort_on_error=1",
               UBSAN_OPTIONS="print_stacktrace=1:halt_on_error=1")
    return subprocess.run([str(binary), *map(str, inputs)], capture_output=True, text=True, env=env, timeout=600)


def _known_oracles(h: str) -> list[str]:
    out = []
    for meta in sorted((FUZZ / "crashes" / h).glob("*.json")):
        sig = json.loads(meta.read_text())["signature"]
        if sig.startswith("ORACLE:"):
            out.append(sig.split(":", 1)[1])
    return out


def test_v2_reference_matches_contract_golden_vectors():
    r = subprocess.run(["make", "-s", "-C", str(FUZZ), "golden"], capture_output=True, text=True)
    assert r.returncode == 0 and "ALL PASS" in r.stdout, r.stdout[-3000:] + r.stderr[-2000:]


@pytest.mark.parametrize("harness", HARNESSES)
def test_corpus_replays_clean(replay_bins, harness):
    inputs = [d for d in (FUZZ / "corpus" / harness, FUZZ / "seeds" / harness) if d.is_dir()]
    assert inputs, f"no corpus or seeds committed for {harness}"
    r = _run(replay_bins / harness, inputs, ",".join(_known_oracles(harness)))
    assert r.returncode == 0, f"{harness}: corpus replay failed\n{r.stderr[-4000:]}"


def _repro_params():
    params = []
    for meta_p in sorted((FUZZ / "crashes").glob("*/*.json")):
        meta = json.loads(meta_p.read_text())
        sig = meta["signature"]
        f = FINDINGS.get(sig.split(":", 1)[1] if sig.startswith("ORACLE:") else sig, {})
        reason = f"{sig} -> {', '.join(f.get('findings', ['UNTRIAGED']))} (owner {f.get('owner', '?')})"
        params.append(pytest.param(meta_p, id=f"{meta['harness']}:{sig}",
                                   marks=pytest.mark.xfail(strict=True, raises=StillReproduces, reason=reason)))
    return params


@pytest.mark.parametrize("meta_path", _repro_params())
def test_crash_reproducer(replay_bins, meta_path):
    meta = json.loads(meta_path.read_text())
    sig = meta["signature"]
    sig_key = sig.split(":", 1)[1] if sig.startswith("ORACLE:") else sig
    assert sig_key in FINDINGS, f"{sig} has no triage entry in crashes/FINDINGS.json"
    r = _run(replay_bins / meta["harness"], [meta_path.with_suffix(".bin")], meta["mute"])
    if r.returncode == 0:
        return                                            # fixed -> XPASS -> strict marker trips
    if sig.startswith("ORACLE:"):
        m = ORACLE_RE.search(r.stderr)
        assert m and m.group(1) == sig_key, f"expected {sig}, got:\n{r.stderr[-2000:]}"
    else:
        assert "Sanitizer" in r.stderr or "SUMMARY" in r.stderr, r.stderr[-2000:]
    raise StillReproduces(f"{sig} still reproduces: {meta['message'][:200]}")
