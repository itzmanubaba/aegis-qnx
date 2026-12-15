#!/usr/bin/env python3
"""The shared network lock (/tmp/aegis-net.lock) without self-deadlock.

Anything that binds ports or runs the mock target must hold `flock /tmp/aegis-net.lock` (ground
rules, L-30). People and agents wrap whole commands in `flock`, and the Makefile/pytest also take
the lock themselves; a nested `flock` on a fresh file description would wait forever for the lock
our own ancestor holds. This helper reads /proc/locks: if the holder of the lock file is one of our
ancestors, we already have it and run directly; otherwise we take it.

    net_lock.py run -- CMD ARGS...   run CMD while holding the lock (or under an ancestor's hold)
    net_lock.py status               who holds it (pid, whether it is our ancestor)
Library: held_by_ancestor(path) -> bool, hold(path) -> context manager.
"""
from __future__ import annotations

import contextlib
import fcntl
import os
import sys
from pathlib import Path

LOCK = Path(os.environ.get("AEGIS_NET_LOCK", "/tmp/aegis-net.lock"))


def _ancestors(pid: int | None = None) -> list[int]:
    pid = os.getpid() if pid is None else pid
    chain = []
    while pid > 1:
        chain.append(pid)
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            break
        pid = int(stat.rsplit(")", 1)[1].split()[1])
    return chain


def holders(path: Path = LOCK) -> list[int]:
    """Pids holding a lock on `path` according to /proc/locks."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return []
    want = (os.major(st.st_dev), os.minor(st.st_dev), st.st_ino)
    pids = []
    for line in Path("/proc/locks").read_text().splitlines():
        parts = line.split()
        if "->" in parts:            # a blocked waiter, not a holder
            continue
        try:
            pid = int(parts[4])
            maj, mnr, ino = parts[5].split(":")
            if (int(maj, 16), int(mnr, 16), int(ino)) == want:
                pids.append(pid)
        except (IndexError, ValueError):
            continue
    return pids


def held_by_ancestor(path: Path = LOCK) -> bool:
    anc = set(_ancestors())
    return any(p in anc for p in holders(path))


@contextlib.contextmanager
def hold(path: Path = LOCK):
    if held_by_ancestor(path):
        yield "inherited"
        return
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield "acquired"
    finally:
        os.close(fd)


def main(argv: list[str]) -> int:
    if argv[:1] == ["status"]:
        h = holders()
        anc = set(_ancestors())
        print(f"{LOCK}: holders {h or 'none'}; ancestor holds it: {any(p in anc for p in h)}")
        return 0
    if argv[:2] == ["run", "--"] and len(argv) > 2:
        if held_by_ancestor():
            print(f"[net_lock] {LOCK} held by an ancestor: running directly", file=sys.stderr, flush=True)
        else:
            fd = os.open(LOCK, os.O_RDWR | os.O_CREAT, 0o666)
            fcntl.flock(fd, fcntl.LOCK_EX)
            print(f"[net_lock] {LOCK} acquired", file=sys.stderr, flush=True)
            # The fd survives exec, so the command (and its children) hold the lock until it exits.
            os.set_inheritable(fd, True)
        os.execvp(argv[2], argv[2:])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
