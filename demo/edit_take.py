#!/usr/bin/env python3
"""Final cut of an archived take (see aegisdemo/edit.py).

    python demo/edit_take.py demo/out/takes/<run_id>_GOOD [--no-replay] [--no-voice] [--allow-rejected]

A REJECTED take is never cut for publication; --allow-rejected exists only to inspect one, and the
output is then stamped REJECTED in edit.json.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "demo"))

from aegisdemo import edit  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("take", type=Path)
    ap.add_argument("--no-replay", action="store_true")
    ap.add_argument("--no-voice", action="store_true")
    ap.add_argument("--allow-rejected", action="store_true")
    a = ap.parse_args()
    v = json.loads((a.take / "verdict.json").read_text())
    if v["result"] != "PASS" and not a.allow_rejected:
        print(f"{a.take.name}: verdict {v['result']} — not cutting a rejected take", file=sys.stderr)
        return 2
    if v["storyboard"].startswith("v1"):
        from aegisdemo.storyboard_v1 import storyboard
    else:
        from aegisdemo.storyboard_v2 import storyboard
    info = edit.edit(a.take, storyboard(), replay=not a.no_replay, voice=not a.no_voice)
    if v["result"] != "PASS":
        info["REJECTED_TAKE"] = True
        (a.take / "edit.json").write_text(json.dumps(info, indent=2) + "\n")
    print(json.dumps({k: info[k] for k in ("final", "final_duration_s", "runtime_ok", "final_sha256",
                                           "master_sha256", "voice", "captions")}, indent=1))
    return 0 if info["runtime_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
