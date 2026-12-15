"""brain-serve supervisor: active + hot-standby policy workers, brain.ctl, faults, latency telemetry (§5.8).

    python -m brain.serve.supervisor --model gen3_efast_v1|expert --device cuda:0|cpu --ports 5570,5571 \\
           --key-dir DIR --run-dir DIR [--standby on|off]

* Two worker processes (`brain.serve.worker`): the active one answers OBS on its port, the standby runs the same
  inference silently.  Death of the active worker is seen through a pidfd (no polling); the standby is promoted
  and the switch is timed three ways (monotonic clock, same host): detect (kill -> pidfd readable, only when the
  supervisor itself sent the kill), promote (death detected -> role message acknowledged) and first_reply (death
  detected -> first POLICY_REPLY sent by the new active).  A new standby is then respawned.
* `$RUN/brain.ctl` (unix SOCK_DGRAM, 0600): ops `stats`, `status`, `inject`, `set_active`, `stop`.
* `$RUN/brain_events.jsonl`: aegis.event.v1 lines with source "brain".  `$RUN/brain_stats.json`: stats, 1 Hz.
* Workers are pinned to NUMA node 0 CPUs (GPU 0 is on node 0) and see GPU `AEGIS_GPU_POLICY` (default 0) through
  `CUDA_VISIBLE_DEVICES=<uuid>`.
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import select
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import wire
from .faults import SUPERVISOR_FAULTS, WORKER_FAULTS, FaultParamError, validate
from .hist import LatencyHist

HOST_SIM = Path(__file__).resolve().parents[2]
REPO = HOST_SIM.parent
DEFAULT_CPUS = (4, 6)              # NUMA node 0 (GPU 0's node); see module docstring + requests file
RESPAWN_BACKOFF_S = (0.0, 0.5, 1.0, 2.0, 4.0, 8.0, 15.0, 30.0)
CRASH_WINDOW_S = 30.0
INJECT_ACK_TIMEOUT_S = 3.0
METHOD = ("infer_us = time.perf_counter_ns() around model.act()+ood() inside the worker for one batch "
          "(P and U observations that arrive together share one batch); on CUDA this includes pinned H2D copy, "
          "CUDA-graph replay and a blocking D2H copy (a sync point), plus the CPU gravity term. e2e_us = datagram "
          "received -> reply sendto() returned, same process. Percentiles: nearest rank over the last 20000 "
          "samples; max since reset.")


def gpu_uuid(index: int) -> tuple[str, str]:
    out = subprocess.run(["nvidia-smi", "--query-gpu=index,uuid,name", "--format=csv,noheader"],
                         capture_output=True, text=True, timeout=20, check=True).stdout
    for line in out.strip().splitlines():
        i, uuid, name = [s.strip() for s in line.split(",")]
        if int(i) == index:
            return uuid, name
    raise RuntimeError(f"GPU index {index} not found in nvidia-smi output")


@dataclass
class W:
    slot: int
    port: int
    role: str
    proc: subprocess.Popen
    ctl: socket.socket
    pidfd: int
    cpu: int | None
    t_spawn: float
    ready: bool = False
    info: dict = field(default_factory=dict)
    stats: dict = field(default_factory=dict)
    killed_by_us_ns: int | None = None
    stopped: bool = False

    @property
    def pid(self) -> int:
        return self.proc.pid


class Supervisor:
    def __init__(self, a):
        self.a = a
        self.run_dir = Path(a.run_dir)
        self.run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.ports = [int(p) for p in a.ports.split(",")]
        if len(self.ports) != 2:
            raise SystemExit("--ports needs two comma-separated ports (active,standby)")
        self.cpus = [int(c) for c in a.cpus.split(",")] if a.cpus else [None, None]
        wire.load_keys(a.key_dir, ("obs", "policy", "policy_u"))   # fail fast (contents not kept here)
        self.env = dict(os.environ)
        pp = [str(HOST_SIM), str(REPO)] + ([self.env["PYTHONPATH"]] if self.env.get("PYTHONPATH") else [])
        self.env["PYTHONPATH"] = os.pathsep.join(pp)
        self.gpu_name = None
        if a.device.startswith("cuda"):
            idx = int(os.environ.get("AEGIS_GPU_POLICY", "0"))
            uuid, self.gpu_name = gpu_uuid(idx)
            self.env["CUDA_VISIBLE_DEVICES"] = uuid
            self.gpu_uuid = uuid
            self.worker_device = "cuda:0"
        else:
            self.gpu_uuid = None
            self.worker_device = "cpu"
        self.workers: dict[int, W] = {}
        self.active: int | None = None
        self.events_path = self.run_dir / "brain_events.jsonl"
        self.event_id = itertools.count(1)
        self.hist_infer = LatencyHist()
        self.hist_e2e = LatencyHist()
        self.hist_standby = LatencyHist()
        self.fault_windows: dict[str, dict] = {}    # name -> {"hist": LatencyHist, "t0": ns, "event": id}
        self.timers: list[tuple[float, callable]] = []
        self.pending: dict[str, tuple] = {}         # inject id -> (addr, req_id, name, applied, deadline)
        self.switches: list[dict] = []
        self.pending_switch: dict | None = None
        self.unserved_since: int | None = None
        self.unserved_kill_ns: int | None = None
        self.unserved_pid: int | None = None
        self.deaths: list[float] = []
        self.respawn_due: dict[int, float] = {}
        self.hogs: list[subprocess.Popen] = []
        self.stopping = False
        self.t_stats_file = 0.0
        self.ctl_path = self.run_dir / "brain.ctl"
        try:
            self.ctl_path.unlink()
        except FileNotFoundError:
            pass
        self.ctl = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        old = os.umask(0o177)
        try:
            self.ctl.bind(str(self.ctl_path))
        finally:
            os.umask(old)
        self.ctl.setblocking(False)

    # ------------------------------------------------------------------ events
    def event(self, kind: str, severity: str = "info", **detail) -> int:
        eid = next(self.event_id)
        ev = {"schema": "aegis.event.v1", "id": eid, "sim_t": None, "wall_ns": time.time_ns(), "source": "brain",
              "kind": kind, "severity": severity, "twin": None, "detail": detail}
        with open(self.events_path, "a") as f:
            f.write(json.dumps(ev, allow_nan=False) + "\n")
        return eid

    # ------------------------------------------------------------------ workers
    def spawn(self, slot: int, role: str) -> W:
        parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        cpu = self.cpus[slot] if slot < len(self.cpus) else None
        cmd = [sys.executable, "-m", "brain.serve.worker", "--model", self.a.model, "--device", self.worker_device,
               "--port", str(self.ports[slot]), "--key-dir", self.a.key_dir, "--role", role,
               "--ctl-fd", str(child.fileno())]
        if self.a.robot:
            cmd += ["--robot", self.a.robot]
        if self.a.models_dir:
            cmd += ["--models-dir", self.a.models_dir]
        if self.a.no_graphs:
            cmd += ["--no-graphs"]
        if cpu is not None:
            cmd += ["--cpu", str(cpu)]
        log = open(self.run_dir / f"brain_worker_slot{slot}.log", "ab")
        proc = subprocess.Popen(cmd, pass_fds=[child.fileno()], env=self.env, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT, cwd=str(HOST_SIM))
        log.close()
        child.close()
        w = W(slot, self.ports[slot], role, proc, parent, os.pidfd_open(proc.pid), cpu, time.monotonic())
        self.workers[slot] = w
        self.event("note", worker_spawn={"slot": slot, "pid": proc.pid, "role": role, "cpu": cpu})
        return w

    def send(self, w: W, msg: dict) -> bool:
        try:
            w.ctl.send(json.dumps(msg).encode())
            return True
        except OSError:
            return False

    def other(self, slot: int) -> int:
        return 1 - slot

    def promote(self, slot: int, t_death_ns: int | None) -> None:
        w = self.workers.get(slot)
        if w is None or not w.ready:
            return
        self.active = slot
        w.role = "active"
        t_send = time.monotonic_ns()
        self.send(w, {"op": "role", "role": "active"})
        if t_death_ns is not None:
            self.pending_switch = {"slot": slot, "pid": w.pid, "t_death_ns": t_death_ns, "t_promote_sent_ns": t_send,
                                   "policy_session": w.info.get("policy_session")}

    def on_death(self, w: W) -> None:
        t_det = time.monotonic_ns()
        rc = w.proc.wait()
        os.close(w.pidfd)
        w.ctl.close()
        del self.workers[w.slot]
        self.deaths.append(time.monotonic())
        self.write_ports()
        was_active = self.active == w.slot
        sig = -rc if rc < 0 else None
        detail = {"slot": w.slot, "pid": w.pid, "returncode": rc, "signal": signal.Signals(sig).name if sig else None,
                  "role": "active" if was_active else w.role, "killed_by_supervisor": w.killed_by_us_ns is not None,
                  "detect_ms": round((t_det - w.killed_by_us_ns) / 1e6, 3) if w.killed_by_us_ns else None}
        if not self.stopping:
            self.event("policy_crash", "critical" if was_active else "warn", **detail)
        if self.stopping:
            return
        if was_active:
            self.active = None
            o = self.workers.get(self.other(w.slot))
            if o is not None and o.ready:
                self.promote(o.slot, t_det)
                self.pending_switch["kill_ns"] = w.killed_by_us_ns
                self.pending_switch["dead_pid"] = w.pid
                self.pending_switch["cold"] = False
            else:
                self.unserved_since, self.unserved_kill_ns, self.unserved_pid = t_det, w.killed_by_us_ns, w.pid
                self.event("note", "critical", msg="no ready standby: no policy worker is answering until a "
                           "respawned worker is ready (QNX WATCHDOG expected)")
        recent = [t for t in self.deaths if time.monotonic() - t < CRASH_WINDOW_S]
        delay = RESPAWN_BACKOFF_S[min(len(recent) - 1, len(RESPAWN_BACKOFF_S) - 1)]
        if self.a.standby == "off" and not was_active:
            return
        self.respawn_due[w.slot] = time.monotonic() + delay
        if delay > 0:
            self.event("note", "warn", msg=f"respawn of slot {w.slot} delayed {delay}s ({len(recent)} deaths in "
                       f"{CRASH_WINDOW_S:.0f}s)")

    def on_worker_msg(self, w: W) -> bool:
        try:
            raw = w.ctl.recv(1 << 20)
        except OSError:
            return False
        if not raw:
            return False
        m = json.loads(raw)
        self._handle_worker_msg(w, m)
        return True

    def _handle_worker_msg(self, w: W, m: dict) -> None:
        ev = m.get("ev")
        if ev == "ready":
            w.ready = True
            w.info = m
            # an ephemeral port (0) is fixed after the first bind, so a respawn in this slot reuses it exactly as
            # the production fixed ports 5570/5571 are reused
            self.ports[w.slot] = int(m["port"])
            w.info["ready_s"] = round(time.monotonic() - w.t_spawn, 3)
            self.event("policy_session_new", pid=w.pid, slot=w.slot, role=w.role,
                       policy_session=m["policy_session"], port=m["port"], label=m["label"], model=m["model"],
                       sha256=m["sha256"], ready_s=w.info["ready_s"], self_test=m["self_test"],
                       uses_cuda_graphs=m["uses_cuda_graphs"], cpu_affinity=m["cpu_affinity"])
            if self.active is None:
                # cold path: nobody was answering since `unserved_since` (death with no ready standby)
                t0, self.unserved_since = self.unserved_since, None
                self.promote(w.slot, t0)
                if t0 is not None and self.pending_switch is not None:
                    self.pending_switch["kill_ns"] = self.unserved_kill_ns
                    self.pending_switch["dead_pid"] = self.unserved_pid
                    self.pending_switch["cold"] = True
            elif w.role == "active" and self.active != w.slot:
                w.role = "standby"
                self.send(w, {"op": "role", "role": "standby"})
            self.write_ports()
        elif ev == "lat":
            w.stats = m
            if w.slot == self.active:
                self.hist_infer.extend(m["infer_us"])
                self.hist_e2e.extend(m["e2e_us"])
                for fw in self.fault_windows.values():
                    fw["hist"].extend(m["infer_us"])
            else:
                self.hist_standby.extend(m["infer_us"])
        elif ev == "role":
            if self.pending_switch and self.pending_switch["pid"] == w.pid:
                self.pending_switch["t_role_ack_ns"] = m["t_ns"]
        elif ev == "first_reply":
            ps = self.pending_switch
            if ps and ps["pid"] == w.pid:
                t0 = ps["t_death_ns"]
                rec = {"new_active_pid": w.pid, "dead_pid": ps.get("dead_pid"), "cold_respawn": ps.get("cold"),
                       "new_policy_session": ps["policy_session"],
                       "promote_ms": round((ps.get("t_role_ack_ns", m["t_ns"]) - t0) / 1e6, 3),
                       "first_reply_ms": round((m["t_ns"] - t0) / 1e6, 3),
                       "kill_to_first_reply_ms": (round((m["t_ns"] - ps["kill_ns"]) / 1e6, 3)
                                                  if ps.get("kill_ns") else None),
                       "method": "monotonic_ns: death detected via pidfd -> new active's first reply sendto"}
                self.switches.append(rec)
                self.pending_switch = None
                self.event("brain_switch", "warn", **rec)
        elif ev == "inject_ack":
            p = self.pending.pop(m.get("id"), None)
            if p:
                addr, req_id, name, applied, _ = p
                if m["ok"]:
                    eid = self.event("fault_start", "warn", name=name, applied=applied, pid=w.pid,
                                     detail=m.get("detail") or {})
                    self.open_window(name, applied, eid)
                    self.reply(addr, req_id, True, None, applied, eid, extra={"detail": m.get("detail") or {}})
                else:
                    self.reply(addr, req_id, False, m["error"], applied, None)
        elif ev == "fault_end":
            self.close_window(m["name"])
        elif ev in ("fatal", "crash", "cuda_error"):
            self.event("note", "critical", msg=f"worker {w.pid} {ev}: {m.get('msg')}", tb=m.get("tb"))
        elif ev == "warn":
            self.event("note", "warn", msg=f"worker {w.pid}: {m.get('msg')}")

    def write_ports(self) -> None:
        d = {s: {"port": w.info.get("port"), "pid": w.pid, "role": w.role, "ready": w.ready}
             for s, w in self.workers.items()}
        tmp = self.run_dir / "brain_ports.json.tmp"
        tmp.write_text(json.dumps({"ports": [w.info.get("port") for w in self.workers.values() if w.ready],
                                   "workers": d}))
        tmp.replace(self.run_dir / "brain_ports.json")

    # ------------------------------------------------------------------ faults
    def open_window(self, name: str, applied: dict, eid: int) -> None:
        self.fault_windows[name] = {"hist": LatencyHist(), "t0": time.monotonic_ns(), "event": eid,
                                    "applied": applied}

    def close_window(self, name: str, **extra) -> None:
        fw = self.fault_windows.pop(name, None)
        if fw is None:
            return
        s = fw["hist"].summary()
        s.pop("hist", None)
        self.event("fault_end", name=name, start_event=fw["event"],
                   duration_ms=round((time.monotonic_ns() - fw["t0"]) / 1e6, 3), latency_during=s, **extra)

    def after(self, dt: float, fn) -> None:
        self.timers.append((time.monotonic() + dt, fn))

    def inject(self, addr, req_id, name, params) -> None:
        applied = validate(name, params)
        act = self.workers.get(self.active) if self.active is not None else None
        if act is None:
            return self.reply(addr, req_id, False, "no active policy worker", applied, None)
        if name in WORKER_FAULTS:
            fid = f"{req_id}:{next(self.event_id)}"
            self.pending[fid] = (addr, req_id, name, applied, time.monotonic() + INJECT_ACK_TIMEOUT_S)
            self.send(act, {"op": "inject", "id": fid, "name": name, "params": applied})
            return
        if name == "policy_freeze":
            pid = act.pid
            os.kill(pid, signal.SIGSTOP)
            act.stopped = True
            eid = self.event("fault_start", "warn", name=name, applied=applied, pid=pid, signal="SIGSTOP")
            self.open_window(name, applied, eid)

            def cont(w=act, pid=pid):
                try:
                    os.kill(pid, signal.SIGCONT)
                    w.stopped = False
                except ProcessLookupError:
                    pass
                self.close_window(name, pid=pid, signal="SIGCONT")
            self.after(applied["duration_s"], cont)
            return self.reply(addr, req_id, True, None, applied, eid, extra={"pid": pid})
        if name == "policy_kill":
            pid = act.pid
            act.killed_by_us_ns = time.monotonic_ns()
            os.kill(pid, signal.SIGKILL)
            eid = self.event("fault_start", "warn", name=name, applied=applied, pid=pid, signal="SIGKILL")
            return self.reply(addr, req_id, True, None, applied, eid, extra={"pid": pid})
        if name == "gpu_contention":
            if self.gpu_uuid is None:
                return self.reply(addr, req_id, False, "gpu_contention needs --device cuda (workers on CPU)",
                                  applied, None)
            if any(h.poll() is None for h in self.hogs):
                return self.reply(addr, req_id, False, "gpu_contention already running", applied, None)
            self.hogs = []
            startup = 4.0   # hogs import torch and create a CUDA context (~2-3 s measured) before loading the GPU
            deadline = time.time() + applied["seconds"] + startup
            for i in range(applied["procs"]):
                log = open(self.run_dir / f"gpu_hog_{i}.log", "wb")
                self.hogs.append(subprocess.Popen(
                    [sys.executable, "-m", "brain.serve.gpu_hog", "--seconds", str(applied["seconds"]),
                     "--deadline-wall", f"{deadline:.3f}"],
                    env=self.env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                    cwd=str(HOST_SIM)))
                log.close()
            pids = [h.pid for h in self.hogs]
            eid = self.event("fault_start", "warn", name=name, applied=applied, hog_pids=pids,
                             gpu=self.gpu_uuid)
            self.open_window(name, applied, eid)
            hogs = list(self.hogs)

            def stop_hogs():
                killed = []
                for h in hogs:
                    if h.poll() is None:
                        h.kill()
                        killed.append(h.pid)
                    h.wait()
                loaded = []
                for i in range(len(hogs)):
                    try:
                        for line in (self.run_dir / f"gpu_hog_{i}.log").read_text().splitlines():
                            if line.startswith("{"):
                                loaded.append(json.loads(line))
                    except (OSError, json.JSONDecodeError):
                        pass
                self.close_window(name, hog_pids=pids, killed_at_deadline=killed, hog_reports=loaded)
            self.after(applied["seconds"] + startup + 1.0, stop_hogs)
            return self.reply(addr, req_id, True, None, applied, eid, extra={"hog_pids": pids})
        raise FaultParamError(f"unknown fault {name}")

    # ------------------------------------------------------------------ ctl
    def reply(self, addr, req_id, ok, error, applied, event_id, extra=None) -> None:
        r = {"req_id": req_id, "ok": ok, "error": error, "applied": applied or {}, "event_id": event_id,
             "sim_t": None, "wall_ns": time.time_ns()}
        if extra:
            r.update(extra)
        if addr:
            try:
                self.ctl.sendto(json.dumps(r, allow_nan=False).encode(), addr)
            except OSError:
                pass

    def stats(self) -> dict:
        act = self.workers.get(self.active) if self.active is not None else None
        sb = [w for s, w in self.workers.items() if s != self.active]
        h = self.hist_infer.summary()
        e = self.hist_e2e.summary()
        e.pop("hist", None)
        s = self.hist_standby.summary()
        s.pop("hist", None)
        faults = sorted(set(self.fault_windows) | set((act.stats.get("faults_active") if act else []) or []))
        return {
            "model": self.a.model, "device": self.worker_device, "gpu_name": self.gpu_name, "gpu_uuid": self.gpu_uuid,
            "active_pid": act.pid if act else None, "standby_pid": sb[0].pid if sb else None,
            "policy_session": act.info.get("policy_session") if act else None,
            "n": h["n"], "p50_us": h["p50_us"], "p99_us": h["p99_us"], "max_us": h["max_us"],
            "mean_us": h["mean_us"], "over_2ms": h["over_2ms"], "over_25ms": h["over_25ms"], "hist": h["hist"],
            "switch_ms_last": self.switches[-1]["first_reply_ms"] if self.switches else None,
            "switches": self.switches[-10:], "faults_active": faults, "e2e": e, "standby_infer": s,
            "label": act.info.get("label") if act else None, "scripted": act.info.get("scripted") if act else None,
            "sha256": act.info.get("sha256") if act else None, "method": METHOD,
            "workers": [{"slot": w.slot, "pid": w.pid, "role": w.role, "ready": w.ready, "port": w.info.get("port"),
                         "cpu": w.cpu, "stopped": w.stopped, "ready_s": w.info.get("ready_s"),
                         "uses_cuda_graphs": w.info.get("uses_cuda_graphs"), "records": w.stats.get("records"),
                         "sent": w.stats.get("sent"), "policy_seq": w.stats.get("policy_seq"),
                         "rejects": w.stats.get("rejects"), "dropped_superseded": w.stats.get("dropped_superseded"),
                         "policy_session": w.info.get("policy_session")} for w in self.workers.values()],
            "ports": [w.info.get("port") for w in sorted(self.workers.values(), key=lambda w: w.slot) if w.ready],
            "brain_label": (act.info.get("label") if act else "policy: none (brain not ready)"),
        }

    def on_ctl(self) -> None:
        for _ in range(32):
            try:
                raw, addr = self.ctl.recvfrom(65536)
            except (BlockingIOError, InterruptedError):
                return
            req_id = None
            try:
                req = json.loads(raw)
                req_id = req.get("req_id")
                op = req.get("op")
                if op in ("stats", "status"):
                    if (req.get("params") or {}).get("reset"):
                        self.hist_infer.reset()
                        self.hist_e2e.reset()
                        self.hist_standby.reset()
                    self.reply(addr, req_id, True, None, {}, None, extra=self.stats())
                elif op == "inject":
                    self.inject(addr, req_id, req.get("name"), req.get("params"))
                elif op == "set_active":
                    slot = int((req.get("params") or {}).get("slot", self.other(self.active or 0)))
                    w = self.workers.get(slot)
                    if w is None or not w.ready:
                        self.reply(addr, req_id, False, f"slot {slot} not ready", {"slot": slot}, None)
                        continue
                    old = self.workers.get(self.active) if self.active is not None else None
                    if old is not None and old.slot != slot:
                        old.role = "standby"
                        self.send(old, {"op": "role", "role": "standby"})
                    self.promote(slot, time.monotonic_ns())
                    eid = self.event("note", msg=f"set_active slot {slot} pid {w.pid}")
                    self.reply(addr, req_id, True, None, {"slot": slot, "pid": w.pid}, eid)
                elif op == "stop":
                    self.reply(addr, req_id, True, None, {}, None)
                    self.stopping = True
                else:
                    self.reply(addr, req_id, False, f"unknown op {op!r}", {}, None)
            except FaultParamError as e:
                self.reply(addr, req_id, False, f"422: {e}", {}, None)
            except (ValueError, KeyError, TypeError) as e:
                self.reply(addr, req_id, False, f"bad request: {e}", {}, None)

    # ------------------------------------------------------------------ main loop
    def run(self) -> int:
        signal.signal(signal.SIGTERM, lambda *_: setattr(self, "stopping", True))
        signal.signal(signal.SIGINT, lambda *_: setattr(self, "stopping", True))
        self.event("note", msg="brain supervisor start", model=self.a.model, device=self.worker_device,
                   gpu=self.gpu_name, gpu_uuid=self.gpu_uuid, ports=self.ports, standby=self.a.standby,
                   cpus=self.cpus, pid=os.getpid())
        self.spawn(0, "standby")       # the first READY worker is promoted to active
        if self.a.standby == "on":
            self.spawn(1, "standby")
        while not self.stopping:
            now = time.monotonic()
            for slot, t in list(self.respawn_due.items()):
                if now >= t:
                    del self.respawn_due[slot]
                    self.spawn(slot, "standby")   # promoted on READY if nobody is active
            for t, fn in [x for x in self.timers if x[0] <= now]:
                self.timers.remove((t, fn))
                fn()
            for fid, p in list(self.pending.items()):
                if now > p[4]:
                    del self.pending[fid]
                    self.reply(p[0], p[1], False, "worker did not acknowledge the injection", p[3], None)
            nxt = min([t for t, _ in self.timers] + list(self.respawn_due.values()) + [now + 0.05])
            fds = [self.ctl] + [w.ctl for w in self.workers.values()] + [w.pidfd for w in self.workers.values()]
            try:
                r, _, _ = select.select(fds, [], [], max(0.0, nxt - now))
            except InterruptedError:
                continue
            for w in list(self.workers.values()):
                if w.ctl in r:
                    self.on_worker_msg(w)
            for w in list(self.workers.values()):
                if w.pidfd in r:
                    for _ in range(1000):   # drain any last messages before the death bookkeeping
                        if not select.select([w.ctl], [], [], 0)[0] or not self.on_worker_msg(w):
                            break
                    self.on_death(w)
            if self.ctl in r:
                self.on_ctl()
            if now - self.t_stats_file >= 1.0:
                self.t_stats_file = now
                tmp = self.run_dir / "brain_stats.json.tmp"
                tmp.write_text(json.dumps(self.stats(), allow_nan=False))
                tmp.replace(self.run_dir / "brain_stats.json")
        self.shutdown()
        return 0

    def shutdown(self) -> None:
        self.stopping = True
        for w in list(self.workers.values()):
            try:
                if w.stopped:
                    os.kill(w.pid, signal.SIGCONT)
                self.send(w, {"op": "stop"})
            except OSError:
                pass
        t_end = time.monotonic() + 3.0
        for w in list(self.workers.values()):
            try:
                w.proc.wait(timeout=max(0.1, t_end - time.monotonic()))
            except subprocess.TimeoutExpired:
                w.proc.kill()
                w.proc.wait()
        for h in self.hogs:
            if h.poll() is None:
                h.kill()
                h.wait()
        self.event("note", msg="brain supervisor stop", switches=len(self.switches))
        try:
            self.ctl_path.unlink()
        except FileNotFoundError:
            pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="brain-serve supervisor (contract §5.8)")
    ap.add_argument("--model", required=True, help="registry name, 'expert', or 'moonshot:<name>'")
    ap.add_argument("--device", default="cpu", help="cpu | cuda:0 (cuda means GPU AEGIS_GPU_POLICY, default 0)")
    ap.add_argument("--ports", default=os.environ.get("AEGIS_POLICY_PORTS", "5570,5571"))
    ap.add_argument("--key-dir", default=os.environ.get("AEGIS_KEY_DIR",
                                                        str(Path.home() / ".config/aegis-qnx/keys")))
    ap.add_argument("--run-dir", default=os.environ.get("AEGIS_RUN_DIR"))
    ap.add_argument("--standby", choices=("on", "off"), default="on")
    ap.add_argument("--robot", default=os.environ.get("AEGIS_ROBOT"))
    ap.add_argument("--models-dir", default=os.environ.get("AEGIS_MODELS_DIR"))
    ap.add_argument("--cpus", default=",".join(str(c) for c in DEFAULT_CPUS),
                    help="CPU per worker slot, e.g. 4,6 (NUMA node 0); empty string = no pinning")
    ap.add_argument("--no-graphs", action="store_true", help="disable CUDA graphs (for A/B measurement only)")
    a = ap.parse_args(argv)
    if not a.run_dir:
        ap.error("--run-dir or AEGIS_RUN_DIR is required")
    return Supervisor(a).run()


if __name__ == "__main__":
    sys.exit(main())
