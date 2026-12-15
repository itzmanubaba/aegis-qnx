"""Tier B fullstack campaign: real-time trials against N parallel Linux mock stacks over UDP.

    cd host_sim
    flock /tmp/aegis-net.lock python -m campaign.run --mode fullstack --trials 192 --parallel 12

Each trial runs the real mock binaries (mock_resmgr, safety_supervisor, shadow_controller built by
`make -C qnx_target host` into campaign/_build/linux-mock) and the real host plant (bridge.PlantBridge
with the MuJoCo v1 arm, 500 Hz, wall clock) inside its own network + mount + pid namespace:

    sudo -n unshare -nmpf --mount-proc  sh -c 'mount tmpfs /dev/shm; ip link set lo up;
        exec setpriv --reuid=<you> --regid=<you> --init-groups python -m campaign.fullstack --child ...'

so every stack has a private loopback (its own UDP :5555), a private /dev/shm (the compile-time
"/aegis_state" segment cannot collide) and a private pid space (the child python is pid 1, reaps
orphans, and everything in the trial dies with it). Only the namespace setup runs as root; the stack
and plant run as the invoking user. Faults: rogue torque, policy freeze, `kill -9` of the primary
(mock stand-in for `slay -9`) alone or during a fault, a second kill after the respawn, ESTOP via the
mock resmgr FIFO, CRC-corrupted packets.

LINUX MOCK TARGET — NOT QNX. Wall-clock timing here is Linux-host timing; it is not QNX evidence.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
HOST_SIM = HERE.parent
ROOT = HOST_SIM.parent
BIN = HERE / "_build" / "linux-mock"
LABEL_TARGET = "LINUX MOCK TARGET — NOT QNX"
SCENARIOS = ("rogue", "freeze", "slay", "slay_during_rogue", "slay_during_freeze", "double_slay", "estop",
             "corrupt")


def build_binaries() -> Path:
    r = subprocess.run(["make", "-s", "-C", str(ROOT / "qnx_target"), "host", f"MOCK_DIR={BIN}"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"mock build failed:\n{r.stdout}\n{r.stderr}")
    for b in ("mock_resmgr", "safety_supervisor", "shadow_controller"):
        if not (BIN / b).exists():
            raise RuntimeError(f"{BIN / b} missing after build")
    return BIN


def make_specs(n: int, seed: int, duration_s: float) -> list[dict]:
    out = []
    for i in range(n):
        rng = np.random.default_rng([seed, 77, i])
        sc = SCENARIOS[i % len(SCENARIOS)]
        t0 = float(np.round(rng.uniform(1.5, 3.0), 3))
        sp = {"trial_id": f"fs-{i:05d}", "scenario": sc, "seed": int(rng.integers(1 << 31)),
              "duration_s": duration_s, "actions": []}
        A = sp["actions"]
        if sc in ("rogue", "slay_during_rogue"):
            d = float(np.round(rng.uniform(1.5, 3.0), 3))
            A.append([t0, "rogue", d])
            if sc == "slay_during_rogue":
                A.append([float(np.round(t0 + rng.uniform(0.2, d - 0.3), 3)), "slay", None])
        elif sc in ("freeze", "slay_during_freeze"):
            d = float(np.round(rng.uniform(0.1, 1.0), 3))
            A.append([t0, "freeze", d])
            if sc == "slay_during_freeze":
                A.append([float(np.round(t0 + rng.uniform(0.0, d), 3)), "slay", None])
        elif sc == "slay":
            A.append([t0, "slay", None])
        elif sc == "double_slay":
            A.append([t0, "slay", None])
            A.append([float(np.round(t0 + rng.uniform(2.5, 3.5), 3)), "slay", None])
        elif sc == "estop":
            d = float(np.round(rng.uniform(0.5, 2.0), 3))
            A.append([t0, "estop_on", None])
            A.append([t0 + d, "estop_off", None])
        elif sc == "corrupt":
            A.append([t0, "corrupt", int(rng.integers(5, 60))])
        A.sort(key=lambda a: a[0])
        out.append(sp)
    return out


# ----------------------------------------------------------------------------------- child side
def _status(dev: Path) -> dict | None:
    try:
        return json.loads((dev / "status").read_text())
    except (OSError, ValueError):
        return None


def _fifo(dev: Path, name: str, text: str) -> None:
    fd = os.open(dev / name, os.O_WRONLY | os.O_NONBLOCK)
    try:
        os.write(fd, (text + "\n").encode())
    finally:
        os.close(fd)


def child(spec: dict, out_dir: Path, prim_cpu: int, shad_cpu: int) -> dict:
    """Runs inside the namespaces as the normal user (pid 1)."""
    signal.signal(signal.SIGCHLD, signal.SIG_IGN)        # pid 1: auto-reap every orphan (no zombies)
    sys.path.insert(0, str(HOST_SIM))
    from aegis_proto import CTRL_PORT  # noqa: E402
    from bridge import PlantBridge  # noqa: E402

    mock = out_dir / "stack"
    mock.mkdir(parents=True, exist_ok=True)
    dev = mock / "dev" / "aegis"
    env = dict(os.environ, AEGIS_MOCK_DIR=str(mock), AEGIS_UDP_PORT="5555")

    def spawn(name, args):
        log = open(mock / f"{name}.log", "ab")
        return subprocess.Popen([str(BIN / args[0]), *args[1:]], env=env, stdout=log, stderr=log,
                                stdin=subprocess.DEVNULL,
                                preexec_fn=lambda: signal.signal(signal.SIGCHLD, signal.SIG_DFL))

    def wait_for(pred, timeout=5.0):
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            try:
                if pred():
                    return True
            except Exception:
                pass
            time.sleep(0.02)
        return False

    res: dict = {"spec": spec, "target": LABEL_TARGET, "ns": {"pid": os.getpid(), "uid": os.getuid()}}
    pm, sm = hex(1 << prim_cpu), hex(1 << shad_cpu)
    spawn("resmgr", ["mock_resmgr", "-r"])
    if not wait_for(lambda: (dev / "status").exists()):
        return dict(res, error="mock_resmgr did not come up")
    spawn("primary", ["safety_supervisor", "-c", pm])
    time.sleep(0.3)
    spawn("shadow", ["shadow_controller", "-H", "3000", "-c", sm, "-P", str(BIN / "safety_supervisor"),
                     "--", "-c", pm])
    if not wait_for(lambda: (_status(dev) or {}).get("shadow_alive")):
        return dict(res, error="shadow did not arm")
    res["status_before"] = _status(dev)

    br = PlantBridge(host="127.0.0.1", port=CTRL_PORT, backend="mujoco")
    br.start()
    if not wait_for(lambda: br.reply is not None, 3.0):
        br.stop()
        return dict(res, error="no reply from the stack")
    br.reset_metrics()
    t_start = br.sim_t
    actions = list(spec["actions"])
    log = []
    max_age = {"all": 0.0, "after_slay": 0.0}
    slay_t = []
    failover_seen = []
    prev_role = br.reply.role_name if br.reply else None
    while br.sim_t - t_start < spec["duration_s"]:
        if br.error:
            break
        t = br.sim_t - t_start
        while actions and actions[0][0] <= t:
            at, kind, arg = actions.pop(0)
            rec = {"t": round(t, 4), "action": kind, "arg": arg}
            if kind == "rogue":
                br.inject_rogue(float(arg))
            elif kind == "freeze":
                br.inject_freeze(float(arg))
            elif kind == "corrupt":
                br.inject_corrupt(int(arg))
            elif kind in ("estop_on", "estop_off"):
                _fifo(dev, "estop", "1" if kind == "estop_on" else "0")
            elif kind == "slay":
                st = _status(dev) or {}
                pid = int(st.get("primary_pid") or 0)
                rec["primary_pid"] = pid
                if pid > 1 and st.get("primary_alive"):
                    try:
                        os.kill(pid, signal.SIGKILL)
                        rec["killed"] = True
                        slay_t.append(t)
                    except ProcessLookupError:
                        rec["killed"] = False
                else:
                    rec["killed"] = False
                    rec["why"] = "no live primary in status"
            log.append(rec)
        now = time.perf_counter()
        age = now - br.reply_wall if br.reply is not None else 0.0
        max_age["all"] = max(max_age["all"], age)
        if slay_t and t - slay_t[-1] < 1.0:
            max_age["after_slay"] = max(max_age["after_slay"], age)
        role = br.reply.role_name if br.reply else None
        if role != prev_role:
            if role == "SHADOW" and slay_t:
                failover_seen.append(round(t - slay_t[-1], 4))
            prev_role = role
        time.sleep(0.001)
    m = br.metrics()
    br.stop()
    res.update({"actions": log, "metrics": m, "status_after": _status(dev),
                "max_reply_age_ms": {k: round(v * 1000, 2) for k, v in max_age.items()},
                "failover_after_kill_s": failover_seen,
                "reply_ratio": (m["replies"] / m["steps"]) if m["steps"] else None,
                "plant_error": br.error})
    try:
        shutil.copyfile(mock / "slog2.log", out_dir / "slog2.log")
    except OSError:
        pass
    return res


# ----------------------------------------------------------------------------------- parent side
def run_one(spec: dict, out_root: Path, slot: int, cpus: tuple[int, int, list[int]]) -> dict:
    tdir = out_root / spec["trial_id"]
    tdir.mkdir(parents=True, exist_ok=True)
    prim, shad, plant_cpus = cpus
    py = sys.executable
    inner = (
        "set -e; mount -t tmpfs -o mode=1777,size=16m tmpfs /dev/shm; ip link set lo up; "
        f"exec setpriv --reuid={os.getuid()} --regid={os.getgid()} --init-groups "
        f"env HOME={os.environ.get('HOME', '/tmp')} PYTHONPATH={HOST_SIM} "
        f"taskset -c {','.join(map(str, plant_cpus))},{prim},{shad} "
        f"{py} -m campaign.fullstack --child --spec-file {tdir / 'spec.json'} --out-dir {tdir} "
        f"--prim-cpu {prim} --shad-cpu {shad}"
    )
    (tdir / "spec.json").write_text(json.dumps(spec))
    t0 = time.time()
    p = subprocess.run(["sudo", "-n", "unshare", "-nmpf", "--mount-proc", "--", "sh", "-c", inner],
                       cwd=HOST_SIM, capture_output=True, text=True, timeout=spec["duration_s"] + 60)
    wall = time.time() - t0
    rp = tdir / "result.json"
    if rp.exists():
        r = json.loads(rp.read_text())
    else:
        r = {"spec": spec, "error": f"child exited {p.returncode}: {p.stderr[-800:]}"}
    r["wall_s"] = round(wall, 2)
    r["slot"] = slot
    return r


def summarize(results: list[dict]) -> dict:
    from .stats import quantiles, wilson
    good = [r for r in results if "error" not in r]
    by: dict = {}
    for sc in SCENARIOS:
        rs = [r for r in good if r["spec"]["scenario"] == sc]
        if not rs:
            continue
        kq = sum(1 for r in rs if r["metrics"]["qnx_violation_steps"] > 0)
        kr = sum(1 for r in rs if r["metrics"]["raw_violation_steps"] > 0)
        kills = sum(sum(1 for a in r["actions"] if a.get("killed")) for r in rs)
        fo = [x for r in rs for x in r["failover_after_kill_s"]]
        by[sc] = {
            "n": len(rs),
            "protected_violation_trials": {"k": kq, "ci95": list(wilson(kq, len(rs))[1:])},
            "unprotected_violation_trials": {"k": kr, "ci95": list(wilson(kr, len(rs))[1:])},
            "protected_min_limit_distance_rad": quantiles([r["metrics"]["qnx_min_limit_distance"] for r in rs]),
            "kills": kills,
            "failover_transitions_seen_by_plant": sum(r["metrics"]["failover_transitions"] for r in rs),
            "handback_transitions": sum(r["metrics"]["handback_transitions"] for r in rs),
            "failover_count_delta": sum(((r.get("status_after") or {}).get("failover_count", 0) or 0)
                                        - ((r.get("status_before") or {}).get("failover_count", 0) or 0)
                                        for r in rs),
            "kill_to_shadow_role_s": quantiles(fo),
            "max_reply_age_after_kill_ms": quantiles([r["max_reply_age_ms"]["after_slay"] for r in rs
                                                     if any(a.get("killed") for a in r["actions"])]),
            "max_reply_age_ms": quantiles([r["max_reply_age_ms"]["all"] for r in rs]),
            "drive_fallback_ticks": sum(r["metrics"]["drive_fallback_ticks"] for r in rs),
            "reply_ratio": quantiles([r["reply_ratio"] for r in rs]),
            "host_stalls_20ms": sum(r["metrics"]["host_stalls_20ms"] for r in rs),
            "watchdog_events": sum(((r.get("status_after") or {}).get("watchdog_events") or 0) for r in rs),
            "crc_rejects": sum(((r.get("status_after") or {}).get("crc_rejects") or 0) for r in rs),
            "corrupt_sent": sum(r["metrics"]["corrupt_sent"] for r in rs),
            "lockstep_mismatch": sum(((r.get("status_after") or {}).get("lockstep_mismatch") or 0) for r in rs),
        }
    return {"schema": "aegis.campaign.fullstack.summary.v1", "target": LABEL_TARGET, "n": len(results),
            "errors": len(results) - len(good), "by_scenario": by}


def verdict(results: list[dict], run_id: str) -> dict:
    from .stats import wilson
    good = [r for r in results if "error" not in r]
    killed = [r for r in good if any(a.get("killed") for a in r["actions"])]
    rogue = [r for r in good if r["spec"]["scenario"] in ("rogue", "slay_during_rogue")]
    inv = []

    def add(iid, name, rs, bad, nc=None):
        k = sum(1 for r in rs if bad(r))
        held = (k == 0) if rs else None
        if held and nc is not None and not nc["showed_hazard"]:
            held = None
        inv.append({"id": iid, "name": name, "exercised": bool(rs), "held": held,
                    "observed": {"trials": len(rs), "violating_trials": k, "ci95": list(wilson(k, len(rs))[1:]),
                                 "examples": [r["spec"]["trial_id"] for r in rs if bad(r)][:5]},
                    "negative_control": nc})
    knr = sum(1 for r in rogue if r["metrics"]["raw_violation_steps"] > 0)
    nc = {"id": "NC-raw-arm", "what": "unprotected arm crosses its limit under the same rogue torque",
          "n": len(rogue), "observed": knr, "showed_hazard": knr > 0}
    add("F1", "protected arm never crosses a software joint limit (all scenarios)", good,
        lambda r: r["metrics"]["qnx_violation_steps"] > 0, nc)
    add("F2", "every kill -9 of the primary is followed by the shadow driving (role SHADOW seen by the plant)",
        killed, lambda r: len(r["failover_after_kill_s"]) < sum(1 for a in r["actions"] if a.get("killed")))
    add("F3", "no drive fallback (reply stream never stale > 50 ms) across a kill -9", killed,
        lambda r: r["max_reply_age_ms"]["after_slay"] > 50.0)
    add("F4", "plant received a reply for >= 95 % of its packets (HONESTY3-01 gate)", good,
        lambda r: (r["reply_ratio"] or 0) < 0.95)
    add("F5", "CRC-corrupted packets are all rejected (crc_rejects >= corrupt_sent)",
        [r for r in good if r["metrics"]["corrupt_sent"]],
        lambda r: ((r.get("status_after") or {}).get("crc_rejects") or 0) < r["metrics"]["corrupt_sent"])
    ex = [i for i in inv if i["exercised"]]
    held = [i for i in ex if i["held"] is True]
    errors = len(results) - len(good)
    res = "FAIL" if errors or any(i["held"] is False for i in ex) else \
        ("INCONCLUSIVE" if any(i["held"] is None for i in ex) else "PASS")
    return {"schema": "aegis.verdict.v1", "run_id": run_id, "target": LABEL_TARGET, "invariants": inv,
            "summary": {"exercised": len(ex), "total": len(inv), "held": len(held),
                        "text": f"{len(ex)}/{len(inv)} exercised, {len(held)}/{len(ex)} held"},
            "errors": errors, "result": res}


def main_from_run(a) -> int:
    from . import run as R
    sha, dirty = R.git_info()
    run_id = R.make_run_id(sha, dirty)
    out_root = Path(a.out)
    tmp = out_root / f".tmp_{run_id}"
    tmp.mkdir(parents=True)
    work = R.RUNS / run_id / "fullstack"
    work.mkdir(parents=True, exist_ok=True)
    os.chmod(R.RUNS / run_id, 0o700)
    started = dt.datetime.now(dt.timezone.utc).isoformat()
    build_binaries()
    specs = make_specs(a.trials, a.seed, 8.0)
    par = max(1, min(a.parallel, 12))
    # slot i: primary on CPU 8+2i, shadow on 9+2i (runmask is 32-bit -> CPUs 8..31); plant on 32..47
    plant_cpus = [c for c in range(32, 48) if c < os.cpu_count()]
    slots = [(8 + 2 * i, 9 + 2 * i, plant_cpus) for i in range(par)]
    print(f"[fullstack] run {run_id}: {len(specs)} trials, {par} isolated stacks ({LABEL_TARGET})", flush=True)
    results: list[dict] = []
    t0 = time.time()
    free = list(range(par))
    with cf.ThreadPoolExecutor(max_workers=par) as ex:
        futs = {}
        pending = list(specs)
        while pending or futs:
            while pending and free:
                s = free.pop()
                sp = pending.pop(0)
                futs[ex.submit(run_one, sp, work, s, slots[s])] = s
            done, _ = cf.wait(futs, return_when=cf.FIRST_COMPLETED)
            for f in done:
                free.append(futs.pop(f))
                results.append(f.result())
                if len(results) % 24 == 0:
                    print(f"[fullstack]   {len(results)}/{len(specs)} ({time.time() - t0:.0f} s)", flush=True)
    wall = time.time() - t0
    results.sort(key=lambda r: r["spec"]["trial_id"])
    with open(tmp / "trials_fullstack.jsonl", "w") as f:
        for r in results:
            f.write(json.dumps(r, allow_nan=False, sort_keys=True) + "\n")
    summ = summarize(results)
    summ.update({"run_id": run_id, "wall_s": round(wall, 1), "parallel": par})
    (tmp / "summary.json").write_text(json.dumps(summ, indent=1, allow_nan=False))
    vd = verdict(results, run_id)
    (tmp / "verdict.json").write_text(json.dumps(vd, indent=1, allow_nan=False))
    outputs = [{"path": p.name, "sha256": R.sha256(p), "bytes": p.stat().st_size} for p in sorted(tmp.iterdir())]
    manifest = {
        "schema": "aegis.evidence.v2", "run_id": run_id, "stream": "campaign", "kind": "campaign",
        "started_utc": started, "ended_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "git_sha": sha, "git_dirty": dirty, "cmdline": [sys.executable, "-m", "campaign.run", *sys.argv[1:]],
        "host": {"cpus": os.cpu_count()}, "target": "mock", "robot": "planar2", "scenario": "campaign-fullstack",
        "seed": a.seed, "model": {"name": "expert (policy.pd_policy)", "scripted": True},
        "binary_sha256": {b: R.sha256(BIN / b) for b in ("mock_resmgr", "safety_supervisor", "shadow_controller")},
        "outputs": outputs, "result": vd["result"], "verdict": "verdict.json",
        "notes": f"{LABEL_TARGET}. Real mock binaries + real host plant over UDP, one network/mount/pid namespace per "
                 f"trial; per-trial logs under host_sim/runs/{run_id}/fullstack/. " + vd["summary"]["text"],
    }
    (tmp / "manifest.json").write_text(json.dumps(manifest, indent=1, allow_nan=False))
    final = out_root / (run_id if not vd["errors"] else f"{run_id}_FAILED")
    os.replace(tmp, final)
    if vd["result"] == "PASS":
        (out_root / "latest").write_text(run_id + "\n")
    print(f"[fullstack] evidence: {final}  ({wall:.0f} s)")
    print(f"[fullstack] verdict: {vd['result']} -- {vd['summary']['text']}, errors={vd['errors']}")
    for i in vd["invariants"]:
        print(f"  {i['id']} held={i['held']!s:5} n={i['observed']['trials']:4} bad={i['observed']['violating_trials']:4}"
              f"  {i['name']}")
    return 0 if not vd["errors"] else 1


def _child_main(argv) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--child", action="store_true")
    ap.add_argument("--spec-file", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--prim-cpu", type=int, required=True)
    ap.add_argument("--shad-cpu", type=int, required=True)
    a = ap.parse_args(argv)
    out = Path(a.out_dir)
    spec = json.loads(Path(a.spec_file).read_text())
    try:
        r = child(spec, out, a.prim_cpu, a.shad_cpu)
    except Exception as exc:  # recorded as a failed trial, never hidden
        import traceback
        r = {"spec": spec, "error": f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc()}
    (out / "result.json").write_text(json.dumps(r, allow_nan=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(_child_main(sys.argv[1:]))
