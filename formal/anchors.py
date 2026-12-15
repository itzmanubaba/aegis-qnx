#!/usr/bin/env python3
"""Check formal/anchors.tsv: every 'live' refinement anchor must still match the code (L-32).

Exit 1 if a live anchor's file is missing or its regex no longer matches; 'pending' anchors
(v2 code not on this branch yet) and 'retired' anchors are listed, never counted as matched.
"""
import argparse
import pathlib
import re
import sys


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=str(pathlib.Path(__file__).resolve().parent.parent))
    args = ap.parse_args()
    repo = pathlib.Path(args.repo)
    rows = []
    for line in (pathlib.Path(__file__).parent / "anchors.tsv").read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        model, action, status, path, pattern = line.split("\t")
        rows.append((model, action, status, path, pattern))
    bad, live, pending = [], 0, 0
    for model, action, status, path, pattern in rows:
        if status == "retired":
            print(f"retired  {model}.{action}: {path} (code removed on purpose; model kept as history)")
            continue
        if status == "pending":
            pending += 1
            print(f"pending  {model}.{action}: {pattern}")
            continue
        if status != "live":
            bad.append(f"{model}.{action}: unknown status {status!r}")
            continue
        live += 1
        f = repo / path
        if not f.is_file():
            bad.append(f"{model}.{action}: {path} is missing")
            continue
        text = f.read_text(errors="replace")
        m = re.search(pattern, text)
        if not m:
            bad.append(f"{model}.{action}: /{pattern}/ not found in {path}")
            continue
        lineno = text.count("\n", 0, m.start()) + 1
        print(f"ok       {model}.{action}: {path}:{lineno}")
    for b in bad:
        print(f"DRIFT    {b}")
    print(f"{live - len(bad)}/{live} live anchors match, {pending} pending (v2 code not on this branch)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
