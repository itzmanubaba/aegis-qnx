#!/usr/bin/env python3
"""Vendor MuJoCo Menagerie models into third_party/menagerie/ (contract v2 §2.5).

Copies files byte-for-byte (unmodified) from a local clone pinned at COMMIT, then
writes third_party/menagerie/MANIFEST.sha256 so tests can prove nothing was edited.

    python third_party/vendor_menagerie.py --src /tmp/claude-1000/r3d/dl/mujoco_menagerie [--model ms_human_700]

The clone's HEAD must equal COMMIT, otherwise the script refuses (no silent drift).
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
from pathlib import Path

COMMIT = "c78175e250ba36b0c131b8886bdce64eb77bb22a"
HERE = Path(__file__).resolve().parent
DEST = HERE / "menagerie"

# Which files of each model are vendored (contract §2.5 lists exactly these for gen3).
MODELS = {
    "kinova_gen3": ["gen3.xml", "scene.xml", "LICENSE", "README.md", "CHANGELOG.md", "assets/*"],
    # Tier B: visual-only x-ray skeleton for human/render streams.
    "ms_human_700": ["MS-Human-700.xml", "scene.xml", "LICENSE", "README.md", "CHANGELOG.md",
                     "assets/**/*"],
}


def clone_head(src: Path) -> str:
    head = (src / ".git" / "HEAD").read_text().strip()
    if head.startswith("ref: "):
        ref = head[5:]
        p = src / ".git" / ref
        if p.exists():
            return p.read_text().strip()
        for line in (src / ".git" / "packed-refs").read_text().splitlines():
            if line.endswith(" " + ref):
                return line.split()[0]
        raise SystemExit(f"cannot resolve {ref} in {src}")
    return head


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, type=Path)
    ap.add_argument("--model", action="append", choices=sorted(MODELS), default=None)
    a = ap.parse_args()
    head = clone_head(a.src)
    if head != COMMIT:
        print(f"refusing: clone HEAD {head} != pinned {COMMIT}", file=sys.stderr)
        return 1
    models = a.model or ["kinova_gen3"]
    DEST.mkdir(parents=True, exist_ok=True)
    (DEST / "COMMIT").write_text(COMMIT + "\n")
    for m in models:
        for pat in MODELS[m]:
            for f in sorted((a.src / m).glob(pat)):
                if not f.is_file():
                    continue
                rel = f.relative_to(a.src)
                out = DEST / rel
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(f, out)
    # Manifest over every vendored file (path relative to third_party/menagerie).
    lines = []
    for f in sorted(DEST.rglob("*")):
        if f.is_file() and f.name not in ("MANIFEST.sha256", "COMMIT"):
            lines.append(f"{sha256(f)}  {f.relative_to(DEST).as_posix()}")
    (DEST / "MANIFEST.sha256").write_text("\n".join(lines) + "\n")
    print(f"vendored {models} at {COMMIT}: {len(lines)} files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
