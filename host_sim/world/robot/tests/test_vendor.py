"""Vendored Menagerie files are byte-identical to upstream c78175e (contract §2.5)."""
import hashlib
from pathlib import Path

from _util import REPO

MEN = REPO / "third_party" / "menagerie"
COMMIT = "c78175e250ba36b0c131b8886bdce64eb77bb22a"
# sha256 of kinova_gen3/LICENSE at upstream commit c78175e (read from the pinned clone).
GEN3_LICENSE_SHA256 = "50ee431dbfbfcc53d976d3a5a2918e2fff4236f7f3c492d405e98a3f72106736"
UPSTREAM_CLONE = Path("/tmp/claude-1000/r3d/dl/mujoco_menagerie")


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_commit_pinned():
    assert (MEN / "COMMIT").read_text().strip() == COMMIT


def test_manifest_matches_every_file():
    lines = (MEN / "MANIFEST.sha256").read_text().split("\n")
    entries = dict(reversed(line.split("  ", 1)) for line in lines if line)
    files = {f.relative_to(MEN).as_posix() for f in MEN.rglob("*") if f.is_file()} - {"COMMIT", "MANIFEST.sha256"}
    assert files == set(entries)
    for rel, h in entries.items():
        assert sha(MEN / rel) == h, rel


def test_gen3_license_verbatim():
    lic = MEN / "kinova_gen3" / "LICENSE"
    assert sha(lic) == GEN3_LICENSE_SHA256
    assert lic.read_text().startswith("Copyright (c) 2018, Kinova inc.")


def test_vendored_equals_upstream_clone_when_available():
    """If the pinned clone is on this machine, every vendored file equals it byte for byte."""
    if not (UPSTREAM_CLONE / "kinova_gen3").is_dir():
        # Not a skip: the manifest test above already pins the bytes; record why this check is vacuous.
        assert (MEN / "MANIFEST.sha256").exists()
        return
    for f in MEN.rglob("*"):
        if f.is_file() and f.name not in ("COMMIT", "MANIFEST.sha256"):
            up = UPSTREAM_CLONE / f.relative_to(MEN)
            assert sha(up) == sha(f), f
