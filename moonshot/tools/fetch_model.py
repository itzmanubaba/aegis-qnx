"""Fetch the moonshot language model weights from ModelScope and verify every file's sha256.

Default model: Qwen/Qwen2.5-1.5B-Instruct (Apache-2.0, Alibaba Cloud). Weights live OUTSIDE the repo
(default ~/.cache/aegis-moonshot/models/<name>), never in git. The per-file sha256 values come from the
ModelScope repository listing and are re-checked locally; a mismatch aborts.

    python moonshot/tools/fetch_model.py [--repo Qwen/Qwen2.5-1.5B-Instruct] [--dest DIR]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import urllib.request
from pathlib import Path

API = "https://www.modelscope.cn/api/v1/models/{repo}/repo/files?Revision=master"
RAW = "https://www.modelscope.cn/models/{repo}/resolve/master/{path}"
DEFAULT_REPO = "Qwen/Qwen2.5-1.5B-Instruct"
WANT = {"config.json", "generation_config.json", "LICENSE", "README.md", "merges.txt", "model.safetensors",
        "tokenizer.json", "tokenizer_config.json", "vocab.json"}


def default_dest(repo: str) -> Path:
    return Path(os.environ.get("AEGIS_MOONSHOT_MODELS", Path.home() / ".cache" / "aegis-moonshot" / "models")) / repo.split("/")[-1]


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _range(url: str, tmp: Path, lo: int, hi: int) -> None:
    for _attempt in range(5):
        try:
            req = urllib.request.Request(url, headers={"Range": f"bytes={lo}-{hi}"})
            got = 0
            with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "r+b") as f:
                f.seek(lo)
                while True:
                    b = r.read(1 << 20)
                    if not b:
                        break
                    f.write(b)
                    got += len(b)
            if got == hi - lo + 1:
                return
        except OSError:
            pass
    raise OSError(f"range {lo}-{hi} failed after 5 attempts")


def _download(url: str, tmp: Path, size: int, parts: int = 24) -> None:
    """Parallel HTTP range download (the server gives ~1 MB/s per connection)."""
    if size < (64 << 20):
        urllib.request.urlretrieve(url, tmp)
        return
    with open(tmp, "wb") as f:
        f.truncate(size)
    step = -(-size // parts)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(parts) as ex:
        list(ex.map(lambda i: _range(url, tmp, i * step, min(size, (i + 1) * step) - 1), range(parts)))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=DEFAULT_REPO)
    ap.add_argument("--dest", default=None)
    a = ap.parse_args(argv)
    dest = Path(a.dest) if a.dest else default_dest(a.repo)
    dest.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(API.format(repo=a.repo), timeout=60) as r:
        listing = json.load(r)["Data"]["Files"]
    files = {f["Path"]: f for f in listing if f["Path"] in WANT}
    missing = WANT - set(files)
    if missing:
        print(f"listing lacks {sorted(missing)}", file=sys.stderr)
        return 2
    manifest = {"repo": a.repo, "source": "modelscope.cn", "files": {}}
    for path, f in sorted(files.items()):
        out = dest / path
        if not (out.exists() and sha256(out) == f["Sha256"]):
            tmp = out.with_suffix(out.suffix + ".part")
            print(f"downloading {path} ({f['Size']} bytes)", flush=True)
            _download(RAW.format(repo=a.repo, path=path), tmp, int(f["Size"]))
            got = sha256(tmp)
            if got != f["Sha256"]:
                tmp.unlink()
                print(f"sha256 mismatch for {path}: {got} != {f['Sha256']}", file=sys.stderr)
                return 3
            tmp.rename(out)
        manifest["files"][path] = {"sha256": f["Sha256"], "bytes": f["Size"], "revision": f.get("Revision")}
    (dest / "aegis_fetch_manifest.json").write_text(json.dumps(manifest, indent=1, sort_keys=True))
    print(f"OK {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
