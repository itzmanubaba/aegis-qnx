"""brain-serve measurement campaign -> codelab/evidence/brain-serve/<run_id>/ (contract §7, kind "bench").

    python -m brain.serve.bench --model expert|<registry name> --robot gen3 --key-dir DIR [--gpu-model NAME]
           [--models-dir DIR] [--extra-pythonpath DIR] [--chromium-python PY] [--quick]

Every number in the output comes from this run: real supervisor + worker processes, real UDP on loopback
(ephemeral ports), real SIGSTOP/SIGKILL/CUDA faults, real GPU hog processes and a real headless Chromium WebGL
load.  The run directory is written as `.tmp_<run_id>` and renamed to `<run_id>` (PASS) or `<run_id>_FAILED`;
`latest` moves only on PASS.  `--extra-pythonpath` lets the caller supply world.robot / brain.train doubles; the
manifest records it and labels results accordingly.  Run it under
`flock /tmp/aegis-net.lock` and `flock -s /tmp/aegis-evidence.lock` (it binds ports and loads the GPU).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

from .client import BrainClient, ctl_request

HOST_SIM = Path(__file__).resolve().parents[2]
REPO = HOST_SIM.parent
EVID = REPO / "codelab" / "evidence" / "brain-serve"


def sh(cmd, timeout=30):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"ERROR: {e}"


def git_info():
    sha = sh(["git", "-C", str(REPO), "rev-parse", "HEAD"])
    dirty = bool(sh(["git", "-C", str(REPO), "status", "--porcelain", "--", "host_sim/brain/serve"]))
    return sha, dirty


class Run:
    """One supervisor with its own run dir; ports discovered from brain.ctl stats."""

    def __init__(self, a, model, device, standby="on", cpus="4,6", extra=()):
        self.dir = Path(tempfile.mkdtemp(prefix="brainbench_"))
        env = dict(os.environ)
        if a.extra_pythonpath:
            env["PYTHONPATH"] = a.extra_pythonpath
        args = [sys.executable, "-m", "brain.serve.supervisor", "--model", model, "--device", device,
                "--ports", "0,0", "--key-dir", a.key_dir, "--run-dir", str(self.dir), "--standby", standby,
                "--cpus", cpus] + (["--robot", a.robot] if a.robot else []) + \
               (["--models-dir", a.models_dir] if a.models_dir else []) + list(extra)
        self.log = open(self.dir / "supervisor.log", "wb")
        self.p = subprocess.Popen(args, cwd=str(HOST_SIM), env=env, stdout=self.log, stderr=subprocess.STDOUT,
                                  start_new_session=True)
        self.keys = {n: (Path(a.key_dir) / f).read_bytes() for n, f in (("obs", "obs.key"),
                                                                        ("policy_u", "policy_u.key"))}

    def ctl(self, op, **kw):
        return ctl_request(str(self.dir / "brain.ctl"), {"op": op, **kw}, timeout=15)

    def wait(self, n=2, timeout=180):
        t_end = time.monotonic() + timeout
        while time.monotonic() < t_end:
            if self.p.poll() is not None:
                raise RuntimeError("supervisor exited: " + (self.dir / "supervisor.log").read_text()[-2000:])
            if (self.dir / "brain.ctl").exists():
                try:
                    st = self.ctl("stats")
                    if len(st["ports"]) >= n and st["active_pid"]:
                        return st
                except (OSError, TimeoutError):
                    pass
            time.sleep(0.1)
        raise RuntimeError("workers not ready: " + "\n".join(
            f.read_text()[-1500:] for f in self.dir.glob("brain_worker_*.log")))

    def client(self, n, ps):
        return BrainClient(self.ctl("stats")["ports"], self.keys, ps, n_joints=n)

    def stop(self):
        try:
            self.ctl("stop")
            self.p.wait(timeout=10)
        except Exception:  # noqa: BLE001
            pass
        try:
            os.killpg(self.p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.p.wait()
        self.log.close()
        ev = (self.dir / "brain_events.jsonl").read_text() if (self.dir / "brain_events.jsonl").exists() else ""
        shutil.rmtree(self.dir, ignore_errors=True)
        return [json.loads(x) for x in ev.splitlines()]


def obs_for(n, t):
    q = [0.3 * np.sin(t + j) for j in range(n)]
    dq = [0.3 * np.cos(t + j) for j in range(n)]
    return q + dq + [x + 0.02 for x in q] + dq + [0.0] * 8 + [1.0, 0.0, 0.0, 0.0]


def drive(c, n, seconds, hz=100.0, twins=("P", "U"), on_tick=None, seq0=1):
    recs, seq, t0 = [], seq0, time.monotonic()
    nxt = t0
    while time.monotonic() - t0 < seconds:
        t = time.monotonic() - t0
        for tw in twins:
            c.send_obs(tw, obs_for(n, t), seq, int(t * 1e9), plant_step=seq)
        recs += c.poll()
        if on_tick:
            on_tick(seq)
        seq += 1
        nxt += 1.0 / hz
        time.sleep(max(0.0, nxt - time.monotonic()))
    time.sleep(0.05)
    recs += c.poll()
    return recs, seq


def lat(st):
    return {k: st.get(k) for k in ("n", "p50_us", "p99_us", "max_us", "mean_us", "over_2ms", "over_25ms")}


def steady(a, label, model, device, seconds, hz=100.0, cpus="4,6", extra=(), out=None):
    r = Run(a, model, device, cpus=cpus, extra=extra)
    try:
        st0 = r.wait()
        c = r.client(a.n, 0x1000 + len(out))
        _, seq = drive(c, a.n, 1.0, hz)        # settle (excluded)
        r.ctl("stats", params={"reset": True})
        recs, _ = drive(c, a.n, seconds, hz, seq0=seq)
        st = r.ctl("stats")
        res = {"label": label, "model": model, "device": device, "cpus": cpus, "hz": hz, "seconds": seconds,
               "records": len(recs), "infer": lat(st), "e2e": lat(st["e2e"]), "client": c.stats(),
               "hist": st["hist"], "uses_cuda_graphs": [w["uses_cuda_graphs"] for w in st["workers"]],
               "worker_ready_s": [w["ready_s"] for w in st0["workers"]], "policy_label": st["label"],
               "gpu_name": st["gpu_name"], "nonfinite_tau": sum(1 for x in recs for v in x.rec.tau_ai if v != v)}
        c.close()
    finally:
        r.stop()
    out.append(res)
    print(f"[bench] {label}: infer p50/p99/max = {res['infer']['p50_us']}/{res['infer']['p99_us']}/"
          f"{res['infer']['max_us']} us", flush=True)
    return res


def kills(a, model, device, k, out, standby="on"):
    r = Run(a, model, device, standby=standby)
    res = {"label": f"policy_kill x{k} ({'hot standby' if standby == 'on' else 'cold respawn, no standby'})",
           "model": model, "device": device, "switches": [], "client_gaps_ms": []}
    try:
        r.wait(2 if standby == "on" else 1)
        for i in range(k):
            c = r.client(a.n, 0x2000 + i)
            st0 = r.ctl("stats")
            n_sw = len(st0["switches"])
            box = {}
            # one continuous OBS stream (no pauses of our own), kill at the 30th tick
            recs, seq = drive(c, a.n, 1.0 if standby == "on" else 2.0, on_tick=lambda s: s == 30 and box.update(
                r.ctl("inject", name="policy_kill", params={})))
            ts = sorted(x.t_recv_ns for x in recs if x.twin == "P")
            t_end = time.monotonic() + 120
            while time.monotonic() < t_end:          # cold respawn may need longer: keep feeding OBS
                st = r.ctl("stats")
                if len(st["switches"]) > n_sw:
                    break
                _, seq = drive(c, a.n, 0.5, seq0=seq)
            sw = st["switches"][-1]
            res["switches"].append(sw)
            res["client_gaps_ms"].append(round(float(np.max(np.diff(ts))) / 1e6, 3) if len(ts) > 1 else None)
            c.close()
            r.wait(2 if standby == "on" else 1)
        ev = []
    finally:
        ev = r.stop()
    res["events"] = [e for e in ev if e["kind"] in ("brain_switch", "policy_crash", "policy_session_new")]
    fr = [s["first_reply_ms"] for s in res["switches"]]
    res["first_reply_ms"] = {"min": min(fr), "median": float(np.median(fr)), "max": max(fr)}
    out.append(res)
    print(f"[bench] {res['label']}: first_reply_ms {res['first_reply_ms']} client gaps {res['client_gaps_ms']}",
          flush=True)


def fault_window(a, label, model, device, name, params, seconds, out, extra_load=None):
    r = Run(a, model, device)
    try:
        r.wait()
        c = r.client(a.n, 0x3000 + len(out))
        _, seq = drive(c, a.n, 1.0)
        r.ctl("stats", params={"reset": True})
        base, seq = drive(c, a.n, 3.0, seq0=seq)
        st_base = r.ctl("stats")
        box = {}
        if extra_load:
            box["extra"] = extra_load()
        elif name:
            box.update(r.ctl("inject", name=name, params=params))
        r.ctl("stats", params={"reset": True})
        recs, _ = drive(c, a.n, seconds, seq0=seq)
        st = r.ctl("stats")
        if extra_load:
            box["extra_result"] = box["extra"]()
        ts = sorted(x.t_recv_ns for x in recs if x.twin == "P")
        res = {"label": label, "fault": name, "params": params, "baseline_infer": lat(st_base),
               "during_infer": lat(st), "during_e2e": lat(st["e2e"]), "client_during": c.stats(),
               "max_record_gap_ms": round(float(np.max(np.diff(ts))) / 1e6, 3) if len(ts) > 1 else None,
               "ack": {k: v for k, v in box.items() if k not in ("extra",)}}
        c.close()
    finally:
        ev = r.stop()
    res["fault_events"] = [e for e in ev if e["kind"] in ("fault_start", "fault_end")]
    out.append(res)
    print(f"[bench] {label}: during p50/p99/max = {res['during_infer']['p50_us']}/{res['during_infer']['p99_us']}/"
          f"{res['during_infer']['max_us']} us; max record gap {res['max_record_gap_ms']} ms", flush=True)


def chromium_loader(a, seconds):
    def start():
        p = subprocess.Popen([a.chromium_python, str(Path(__file__).with_name("chromium_load.py")),
                              "--seconds", str(seconds)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, start_new_session=True)
        line = p.stdout.readline()     # wait until the page is loaded and rendering

        def finish():
            outp = p.communicate(timeout=seconds + 60)[0]
            lines = [json.loads(x) for x in (line + outp).splitlines() if x.startswith("{")]
            return lines[-1] if lines else {"error": (line + outp)[-500:]}
        return finish
    return start


def env_info(a):
    q = sh(["nvidia-smi", "--query-gpu=index,name,uuid,driver_version,persistence_mode,compute_mode,pci.bus_id",
            "--format=csv,noheader"])
    try:
        import torch  # noqa: PLC0415
        tv = {"torch": torch.__version__, "cuda": torch.version.cuda,
              "arch_list": torch.cuda.get_arch_list() if torch.cuda.is_available() else [],
              "capability0": list(torch.cuda.get_device_capability(0)) if torch.cuda.is_available() else None}
    except ImportError:
        tv = {"torch": None}
    return {"python": sys.version.split()[0], "executable": sys.executable, "platform": platform.platform(),
            "cpu_model": next((ln.split(":", 1)[1].strip() for ln in Path("/proc/cpuinfo").read_text().splitlines()
                               if ln.startswith("model name")), None), "cpus": os.cpu_count(),
            "numa": sh(["lscpu"]).count("NUMA node"), "gpus": q.splitlines(), "torch": tv,
            "nvidia_topo": sh(["nvidia-smi", "topo", "-m"]).splitlines()[:6],
            "gpu_util_at_start": sh(["nvidia-smi", "--query-gpu=index,utilization.gpu,memory.used",
                                     "--format=csv,noheader"]).splitlines(),
            "loadavg": Path("/proc/loadavg").read_text().strip()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="expert", help="CPU model for the CPU rows")
    ap.add_argument("--gpu-model", default=None, help="registry model for the GPU rows (omit to skip GPU)")
    ap.add_argument("--robot", default=os.environ.get("AEGIS_ROBOT", "gen3"))
    ap.add_argument("--n", type=int, default=None, help="joints (default from robot: gen3 7, planar2 2)")
    ap.add_argument("--key-dir", required=True)
    ap.add_argument("--models-dir", default=None)
    ap.add_argument("--extra-pythonpath", default=None)
    ap.add_argument("--doubles-note", default=None, help="text for the manifest when doubles are used")
    ap.add_argument("--chromium-python", default=None)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--out", default=str(EVID))
    a = ap.parse_args(argv)
    a.n = a.n or {"gen3": 7, "planar2": 2}[a.robot]
    sha, dirty = git_info()
    run_id = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + f"_{sha[:7]}{'-dirty' if dirty else ''}_" + \
        os.urandom(2).hex()
    out_root = Path(a.out)
    tmp = out_root / f".tmp_{run_id}"
    tmp.mkdir(parents=True)
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    S = 3.0 if a.quick else 10.0
    rows: list[dict] = []
    err = None
    try:
        steady(a, "cpu expert, 100 Hz P+U", a.model, "cpu", S, out=rows)
        fault_window(a, "policy_freeze 0.3 s (SIGSTOP)", a.model, "cpu", "policy_freeze", {"duration_s": 0.3},
                     2.0, rows)
        kills(a, a.model, "cpu", 3 if a.quick else 5, rows)
        kills(a, a.model, "cpu", 1 if a.quick else 2, rows, standby="off")
        g = a.gpu_model
        if g:
            steady(a, "gpu neural, CUDA graphs, node-0 CPUs 4,6, 100 Hz", g, "cuda:0", S, out=rows)
            steady(a, "gpu neural, eager (no CUDA graphs), node-0 CPUs 4,6, 100 Hz", g, "cuda:0", S,
                   extra=("--no-graphs",), out=rows)
            steady(a, "gpu neural, CUDA graphs, node-1 CPUs 5,7 (remote NUMA node), 100 Hz", g, "cuda:0", S,
                   cpus="5,7", out=rows)
            steady(a, "gpu neural, CUDA graphs, 500 Hz", g, "cuda:0", S, hz=500.0, out=rows)
            steady(a, "cpu neural (same weights), 100 Hz", g, "cpu", S, out=rows)
            for procs in ((1, 4) if a.quick else (1, 4, 8)):
                fault_window(a, f"gpu_contention procs={procs}", g, "cuda:0", "gpu_contention",
                             {"procs": procs, "seconds": 8.0}, 12.0, rows)
            kills(a, g, "cuda:0", 3 if a.quick else 5, rows)
            fault_window(a, "cuda_crash (device-side assert, exit 70)", g, "cuda:0", "cuda_crash", {}, 3.0, rows)
            if a.chromium_python:
                fault_window(a, "headless Chromium WebGL2 1080p load on the GPU (recorder proxy)", g, "cuda:0",
                             None, {}, 8.0, rows, extra_load=chromium_loader(a, 9.0))
    except Exception as e:  # noqa: BLE001  keep the partial results, mark FAILED
        import traceback
        err = traceback.format_exc()
        print(err, file=sys.stderr)
    result = "FAIL" if err else "PASS"
    res = {"schema": "aegis.brainserve.bench.v1", "run_id": run_id, "env": env_info(a), "rows": rows,
           "error": err, "doubles": a.doubles_note}
    (tmp / "bench.json").write_text(json.dumps(res, indent=1, allow_nan=False))
    outs = [{"path": "bench.json", "sha256": hashlib.sha256((tmp / "bench.json").read_bytes()).hexdigest(),
             "bytes": (tmp / "bench.json").stat().st_size}]
    manifest = {"schema": "aegis.evidence.v2", "run_id": run_id, "stream": "brain-serve", "kind": "bench",
                "started_utc": started, "ended_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "git_sha": sha, "git_dirty": dirty, "cmdline": [sys.executable, "-m", "brain.serve.bench"] +
                list(sys.argv[1:] if argv is None else argv),
                "host": {"cpus": os.cpu_count(), "gpus": [g.split(",")[1].strip() for g in res["env"]["gpus"]
                                                         if "," in g]},
                "target": "none", "robot": a.robot, "scenario": None, "seed": None,
                "model": {"name": a.gpu_model or a.model, "sha256": None, "scripted": a.gpu_model is None},
                "binary_sha256": {}, "params_hash": None, "key_fp": {}, "inputs": [], "outputs": outs,
                "result": result, "verdict": None, "notes": a.doubles_note or ""}
    (tmp / "manifest.json").write_text(json.dumps(manifest, indent=1))
    final = out_root / (run_id if result == "PASS" else run_id + "_FAILED")
    tmp.rename(final)
    if result == "PASS":
        (out_root / "latest").write_text(run_id + "\n")
    print(f"[bench] {result}: {final}")
    return 0 if result == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
