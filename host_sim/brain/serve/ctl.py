"""Tiny CLI for brain.ctl:  python -m brain.serve.ctl RUN_DIR stats | inject NAME [JSON_PARAMS] | set_active | stop"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from .client import ctl_request


def main(argv=None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    if len(a) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    path = str(Path(a[0]) / "brain.ctl")
    op = a[1]
    req = {"op": op}
    if op == "inject":
        req["name"] = a[2]
        req["params"] = json.loads(a[3]) if len(a) > 3 else {}
    elif len(a) > 2:
        req["params"] = json.loads(a[2])
    r = ctl_request(path, req)
    if op in ("stats", "status"):
        r.get("hist", {}).pop("counts", None) if "--full" not in a else None
    print(json.dumps(r, indent=1))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
