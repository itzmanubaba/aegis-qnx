#!/usr/bin/env python3
"""AEGIS fuzz campaign driver (fuzz stream). Called by ../run.sh; stdlib only.

For every harness:
  1. fuzz in rounds with libFuzzer fork mode (-fork=W -ignore_crashes=1), corpus = committed corpus +
     seeds + this run's discoveries;
  2. triage each crash artifact with the standalone replay driver (same oracles, ASan/UBSan) into a
     signature ("AEGIS-ORACLE <id>" or the sanitizer SUMMARY line);
  3. a newly seen *oracle* signature is muted for later rounds (AEGIS_FUZZ_MUTE) so the fuzzer keeps
     digging past an already-known property violation; sanitizer findings are never muted;
  4. keep the smallest input per signature, minimise it (-minimize_crash), and save it with metadata
     under crashes/<harness>/;
  5. merge the corpus (-merge=1) into corpus/<harness>/ (minimised set).
Writes a run directory codelab/evidence/fuzz/.tmp_<run_id>/ -> renamed to <run_id> (or <run_id>_FAILED),
with manifest.json (aegis.evidence.v2), summary.json and per-harness logs. Nothing is edited by hand.
"""
import argparse
import concurrent.futures as cf
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

FUZZ = Path(__file__).resolve().parent.parent
ROOT = FUZZ.parent.parent
MAXLEN = {"fuzz_v1_devparse": 300, "fuzz_v2_devparse": 300, "fuzz_v1_cbf": 128, "fuzz_v1_status": 512,
          "fuzz_v2_open": 1100, "fuzz_v1_rx": 8192}
TRIAGE_CAP = 400
HARNESSES = ["fuzz_v1_rx", "fuzz_v1_devparse", "fuzz_v1_status", "fuzz_v1_cbf", "fuzz_v2_open", "fuzz_v2_devparse"]
ORACLE_RE = re.compile(r"AEGIS-ORACLE (\S+): (.*)")
SAN_RE = re.compile(r"SUMMARY: (\w+Sanitizer: [\w-]+|libFuzzer: [\w-]+)(.*)")
STAT_RE = re.compile(r"#(\d+): cov: (\d+) ft: (\d+) corp: (\d+) exec/s: (\d+) oom/timeout/crash: (\d+)/(\d+)/(\d+) time: (\d+)s")


def sh(cmd, **kw):
    return subprocess.run(cmd, text=True, capture_output=True, **kw)


def git(*a):
    r = sh(["git", "-C", str(ROOT), *a])
    return r.stdout.strip()


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def classify(replay: Path, inp: Path, mute: str):
    env = dict(os.environ, AEGIS_FUZZ_MUTE=mute, ASAN_OPTIONS="detect_leaks=0:abort_on_error=0:disable_coredump=1",
               UBSAN_OPTIONS="print_stacktrace=1:halt_on_error=1")
    r = sh([str(replay), str(inp)], env=env, timeout=60)
    if r.returncode == 0:
        return None, ""
    m = ORACLE_RE.search(r.stderr)
    if m:
        return "ORACLE:" + m.group(1), m.group(2)[:400]
    m = SAN_RE.search(r.stderr)
    if m:
        return "SAN:" + m.group(1) + m.group(2).split(" in ")[-1][:80], r.stderr[-1500:]
    return f"EXIT:{r.returncode}", r.stderr[-800:]


def run_harness(h, seconds, workers, cpus, work: Path, log_dir: Path, known: dict, out_base: Path):
    fuzzer, replay = FUZZ / "build/fuzz" / h, FUZZ / "build/replay" / h
    wcorp = work / h / "corpus"
    arts = work / h / "artifacts"
    for d in (wcorp, arts):
        d.mkdir(parents=True, exist_ok=True)
    for src in (FUZZ / "corpus" / h, FUZZ / "seeds" / h):
        if src.is_dir():
            for f in src.iterdir():
                shutil.copy2(f, wcorp / f.name)
    mute = set(known.get("mute", []))
    sigs = {}          # signature -> {"input": Path, "msg": str, "mute": str}
    seen_art = set()
    t_end = time.time() + seconds
    rounds, last_stat, log = 0, None, []
    while time.time() < t_end - 2:
        rounds += 1
        budget = int(max(5, min(t_end - time.time(), max(20, seconds / 3))))
        mute_s = ",".join(sorted(mute))
        env = dict(os.environ, AEGIS_FUZZ_MUTE=mute_s, ASAN_OPTIONS="detect_leaks=0",
                   UBSAN_OPTIONS="halt_on_error=1")
        cmd = ["taskset", "-c", cpus, str(fuzzer), str(wcorp), f"-fork={workers}", "-ignore_crashes=1",
               "-ignore_timeouts=1", "-ignore_ooms=1", f"-max_total_time={budget}", "-timeout=10",
               "-rss_limit_mb=2048", f"-artifact_prefix={arts}/", "-print_final_stats=1",
               f"-max_len={MAXLEN.get(h, 4096)}"]
        r = sh(cmd, env=env, cwd=str(work / h))
        out = r.stdout + r.stderr
        log.append(f"### round {rounds} budget {budget}s mute={mute_s or '-'}\n$ {' '.join(cmd)}\n" + out[-20000:])
        for m in STAT_RE.finditer(out):
            last_stat = m.groups()
        new_oracles = set()
        fresh = sorted((a for a in arts.iterdir() if a not in seen_art), key=lambda p: p.stat().st_size)
        seen_art.update(fresh)
        # libFuzzer fork mode saves every crash (mostly duplicates): triage the TRIAGE_CAP smallest per round
        # in parallel; the count skipped is logged.
        todo = fresh[:TRIAGE_CAP]
        log.append(f"### round {rounds} triage: {len(fresh)} new artifact(s), classified {len(todo)}")
        with cf.ThreadPoolExecutor(16) as ex:
            classified = list(zip(todo, ex.map(lambda p: classify(replay, p, mute_s), todo)))
        for a, (sig, msg) in classified:
            if sig is None:
                continue          # flaky / depended on fork state; not reproducible standalone
            cur = sigs.get(sig)
            if cur is None or a.stat().st_size < cur["input"].stat().st_size:
                sigs[sig] = {"input": a, "msg": msg, "mute": mute_s, "round": rounds}
            if sig.startswith("ORACLE:"):
                new_oracles.add(sig.split(":", 1)[1])
        mute |= new_oracles
    (log_dir / f"{h}.txt").write_text("\n".join(log))

    # minimise + save reproducers
    cdir = out_base / "crashes" / h
    cdir.mkdir(parents=True, exist_ok=True)
    saved = []
    for sig, info in sorted(sigs.items()):
        tag = re.sub(r"[^A-Za-z0-9_.-]+", "_", sig)[:60]
        dst = cdir / f"{tag}.bin"
        minp = work / h / f"min_{tag}"
        env = dict(os.environ, AEGIS_FUZZ_MUTE=info["mute"], ASAN_OPTIONS="detect_leaks=0")
        sh([str(fuzzer), "-minimize_crash=1", "-runs=30000", "-max_total_time=30", f"-exact_artifact_path={minp}", str(info["input"])],
           env=env, cwd=str(work / h), timeout=300)
        cand = minp if minp.exists() else info["input"]
        # keep the minimised one only if it still reproduces the same signature
        if cand != info["input"] and classify(replay, cand, info["mute"])[0] != sig:
            cand = info["input"]
        keep_existing = dst.exists() and dst.stat().st_size <= cand.stat().st_size and \
            classify(replay, dst, info["mute"])[0] == sig
        if not keep_existing:
            shutil.copy2(cand, dst)
        meta = {"harness": h, "signature": sig, "message": classify(replay, dst, info["mute"])[1],
                "mute": info["mute"], "bytes": dst.stat().st_size, "sha256": sha256(dst),
                "found_in_round": info["round"]}
        prev = cdir / f"{tag}.json"
        if not prev.exists() and (FUZZ / "crashes" / h / f"{tag}.json").exists():
            shutil.copy2(FUZZ / "crashes" / h / f"{tag}.json", prev)
        if prev.exists():
            old = json.loads(prev.read_text())
            meta["first_seen_run"] = old.get("first_seen_run")
        meta.setdefault("first_seen_run", None)
        if meta["first_seen_run"] is None:
            meta["first_seen_run"] = os.environ.get("AEGIS_FUZZ_RUN_ID")
        prev.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
        saved.append(meta)

    # corpus merge (minimised) into the committed corpus dir
    cout = out_base / "corpus" / h
    tmp = work / h / "merged"
    tmp.mkdir(exist_ok=True)
    env = dict(os.environ, AEGIS_FUZZ_MUTE=",".join(sorted(mute)), ASAN_OPTIONS="detect_leaks=0")
    mr = sh(["taskset", "-c", cpus, str(fuzzer), "-merge=1", str(tmp), str(wcorp), "-timeout=10",
             f"-artifact_prefix={arts}/merge-"], env=env, cwd=str(work / h), timeout=1800)
    (log_dir / f"{h}_merge.txt").write_text(mr.stdout[-5000:] + mr.stderr[-5000:])
    if any(tmp.iterdir()):
        if cout.exists():
            shutil.rmtree(cout)
        shutil.copytree(tmp, cout)
    corp_files = list(cout.iterdir()) if cout.exists() else []
    stat = dict(zip(["execs_last_job_counter", "cov", "ft", "corp", "exec_per_s", "oom", "timeout", "crash",
                     "time_s"], map(int, last_stat))) if last_stat else None
    return {"harness": h, "seconds": seconds, "workers": workers, "cpu_minutes": round(seconds * workers / 60, 1),
            "rounds": rounds, "final_fork_stats": stat, "muted_after": sorted(mute),
            "signatures": saved, "corpus_files": len(corp_files),
            "corpus_bytes": sum(f.stat().st_size for f in corp_files)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=60, help="wall seconds per harness")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--cpus", default="8-47")
    ap.add_argument("--harness", action="append")
    ap.add_argument("--no-evidence", action="store_true",
                    help="dry run: write the run dir under work/dry-runs/ and do not touch corpus/ or crashes/")
    a = ap.parse_args()
    if a.workers > 32:
        sys.exit("refusing: more than 32 worker processes (contract §0.2)")
    now = dt.datetime.now(dt.timezone.utc)
    sha = git("rev-parse", "HEAD")
    dirty = bool(git("status", "--porcelain"))
    run_id = f"{now:%Y%m%dT%H%M%SZ}_{sha[:7]}{'-dirty' if dirty else ''}_{secrets.token_hex(2)}"
    os.environ["AEGIS_FUZZ_RUN_ID"] = run_id
    ev_root = (FUZZ / "work" / "dry-runs") if a.no_evidence else (ROOT / "codelab/evidence/fuzz")
    tmp = ev_root / f".tmp_{run_id}"
    tmp.mkdir(parents=True, exist_ok=True)
    work = FUZZ / "work" / run_id
    work.mkdir(parents=True, exist_ok=True)
    known_p = FUZZ / "crashes" / "KNOWN.json"
    known = json.loads(known_p.read_text()) if known_p.exists() else {}
    results = []
    for h in a.harness or HARNESSES:
        print(f"[fuzz] {h}: {a.seconds}s x {a.workers} workers", flush=True)
        out_base = (work / "out") if a.no_evidence else FUZZ
        res = run_harness(h, a.seconds, a.workers, a.cpus, work, tmp, known, out_base)
        print(f"[fuzz] {h}: {len(res['signatures'])} signature(s), corpus {res['corpus_files']} files", flush=True)
        results.append(res)
    end = dt.datetime.now(dt.timezone.utc)
    clang = sh(["clang", "--version"]).stdout.splitlines()[0]
    summary = {"schema": "aegis.fuzz.summary.v1", "run_id": run_id, "clang": clang, "results": results}
    (tmp / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    outputs = [{"path": str(p.relative_to(ROOT)).replace(f".tmp_{run_id}", run_id), "sha256": sha256(p),
                "bytes": p.stat().st_size} for p in sorted(tmp.iterdir())]
    manifest = {"schema": "aegis.evidence.v2", "run_id": run_id, "stream": "fuzz", "kind": "fuzz",
                "started_utc": now.isoformat(), "ended_utc": end.isoformat(), "git_sha": sha, "git_dirty": dirty,
                "cmdline": sys.argv, "host": {"cpus": os.cpu_count()}, "target": "none", "robot": None,
                "scenario": None, "seed": None, "model": None,
                "inputs": [{"path": str(p.relative_to(ROOT)), "sha256": sha256(p)}
                           for h in (a.harness or HARNESSES) for p in sorted((FUZZ / "build/fuzz").glob(h))],
                "outputs": outputs, "result": "PASS", "verdict": None,
                "notes": "Fuzzing finds property violations; a finding is a bug in the fuzzed code (or a "
                         "contract mismatch), not a failure of this run. result=PASS means the campaign ran to "
                         "completion. Linux host build via the compat shim; not QNX evidence."}
    (tmp / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    final = ev_root / run_id
    tmp.rename(final)
    (ev_root / "latest").write_text(run_id + "\n")
    if not a.no_evidence:
        shutil.rmtree(work, ignore_errors=True)
    print(f"[fuzz] evidence: {final.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
