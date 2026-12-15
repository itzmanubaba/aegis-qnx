"""policyd worker process (contract §5.8).  Started by `brain.serve.supervisor`, never by hand.

One worker = one OS process = one `policy_session`.  It binds a loopback UDP port, verifies every OBS (k5),
runs the model and builds a policy record per observation: protected twin -> record P signed with k2, unprotected
twin -> record U signed with k6, both wrapped in a POLICY_REPLY with an outer k6 MAC.  Only the **active**
worker sends replies; the hot standby receives the same OBS, runs the same inference (stays warm) and stays
silent.  Role changes arrive from the supervisor over an inherited SOCK_SEQPACKET fd (JSON messages).

Startup order (AI3-01/AI1-09): load keys -> load model (CUDA graphs captured) -> 50 warm-up inferences ->
golden-input self test -> bind the UDP port -> announce READY.  The first 20 records after that still carry
rflags.WARMING (contract §5.8), so QNX does not count them towards RECOVERY.

Fail-fast (AI2-05): any CUDA error -> exit 70; any other exception in the inference path -> exit 71.  A dead
worker is replaced by the supervisor; nothing in here catches an error and keeps serving.
"""
from __future__ import annotations

# Integrator (mega merge): one BLAS/OpenMP thread. The 500 Hz loop does only tiny matrix ops; with the default
# (one thread per core, 48 here) every np.linalg call fanned out across a loaded host and the loop ran ~10x
# slower than real time (host_stalls_20ms on 40% of ticks). Must be set before numpy is imported.
import os as _os
for _v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    _os.environ.setdefault(_v, "1")

import argparse
import ctypes
import json
import math
import os
import secrets
import select
import signal
import socket
import sys
import time
import traceback

import numpy as np

from . import wire
from .models import OOD_THRESHOLD, ModelError, load_model

EXIT_CUDA = 70
EXIT_CRASH = 71
EXIT_SELFTEST = 72
EXIT_SETUP = 73
DRAIN_MAX = 64
WARMING_RECORDS = 20
STATS_PERIOD_S = 0.1
HEAD_W_DEFAULT = (-0.78, 0.0, 0.82)  # contract §1.2 patient head centre, world frame


def _pdeathsig() -> None:
    """Die with the supervisor (no orphans holding ports or locks; FAILOVER3-04)."""
    try:
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        libc.prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG
    except OSError:
        pass


def _is_cuda_error(e: BaseException) -> bool:
    s = f"{type(e).__name__}: {e}"
    return "CUDA" in s or "AcceleratorError" in s or "device-side assert" in s


class Worker:
    def __init__(self, a):
        self.a = a
        self.ctl = socket.socket(fileno=a.ctl_fd)
        self.ctl.setblocking(True)
        self.role = a.role
        self.policy_session = 0
        while self.policy_session == 0:
            self.policy_session = secrets.randbits(64)
        self.policy_seq = 0
        self.records = 0
        self.last_seq: dict[tuple[int, str], int] = {}
        self.rejects: dict[str, int] = {}
        self.dropped_superseded = 0
        self.lat_infer: list[float] = []
        self.lat_e2e: list[float] = []
        self.sent = 0
        self.first_reply_pending = False
        self.faults: dict[str, dict] = {}     # name -> {"until": t or None, params}
        self.weights_corrupted = False
        self.rng = np.random.default_rng(int.from_bytes(os.urandom(4), "little"))
        self.t_last_stats = time.monotonic()

    # ------------------------------------------------------------------ ctl channel
    def send_ctl(self, msg: dict) -> None:
        msg.setdefault("pid", os.getpid())
        msg.setdefault("t_ns", time.monotonic_ns())
        try:
            self.ctl.send(json.dumps(msg, allow_nan=False).encode())
        except (BrokenPipeError, ConnectionResetError):
            os._exit(0)

    def setup(self) -> None:
        a = self.a
        if a.cpu is not None:
            try:
                os.sched_setaffinity(0, {a.cpu})
            except OSError as e:
                self.send_ctl({"ev": "warn", "msg": f"sched_setaffinity({a.cpu}) failed: {e}"})
        self.keys = wire.load_keys(a.key_dir, ("obs", "policy", "policy_u"))
        t0 = time.perf_counter()
        self.model = load_model(a.model, robot=a.robot, device=a.device, models_dir=a.models_dir,
                                use_graphs=not a.no_graphs)
        t_load = time.perf_counter() - t0
        self.robot = self.model.robot
        warm = []
        x = self.model.golden_obs()
        for _ in range(50):
            s = time.perf_counter_ns()
            self.model.act(x)
            warm.append((time.perf_counter_ns() - s) / 1000.0)
        st = self.model.self_test()
        if not st["ok"]:
            self.send_ctl({"ev": "fatal", "msg": "golden self-test failed", "self_test": st})
            os._exit(EXIT_SELFTEST)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", a.port))
        self.sock.setblocking(False)
        self.port = self.sock.getsockname()[1]
        info = {"ev": "ready", "port": self.port, "role": self.role, "policy_session": f"{self.policy_session:016x}",
                "model": self.model.name, "scripted": self.model.scripted, "sha256": self.model.sha256,
                "model_hash32": self.model.model_hash32, "label": self.model.label(), "device": self.model.device,
                "arch": self.model.arch, "uses_cuda_graphs": bool(getattr(self.model, "uses_graphs", False)),
                "gpu_name": getattr(self.model, "gpu_name", None), "load_s": round(t_load, 4),
                "warmup_us_last10": [round(v, 1) for v in warm[-10:]], "warmup_us_first": round(warm[0], 1),
                "self_test": st, "robot": self.robot.name, "n": self.robot.n,
                "cpu_affinity": sorted(os.sched_getaffinity(0)),
                "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES")}
        self.send_ctl(info)

    # ------------------------------------------------------------------ faults
    def fault_active(self, name: str, now: float) -> dict | None:
        f = self.faults.get(name)
        if f is None:
            return None
        if f["until"] is not None and now >= f["until"]:
            del self.faults[name]
            self.send_ctl({"ev": "fault_end", "name": name})
            return None
        return f

    def handle_inject(self, m: dict) -> None:
        name, p, rid = m["name"], m.get("params", {}), m.get("id")
        now = time.monotonic()
        detail = {}
        try:
            if name == "policy_nan":
                self.faults[name] = {"until": now + p["duration_s"], **p}
            elif name == "rogue_torque":
                if p["direction"] in ("into_patient", "toward_face") and not hasattr(self.robot.kin, "jac_tool"):
                    raise ModelError("robot kinematics have no jac_tool")
                self.faults[name] = {"until": now + p["duration_s"], **p}
            elif name == "adv_obs":
                if not self.model.differentiable:
                    raise ModelError(f"adv_obs needs a differentiable model; {self.model.name!r} is not")
                self.faults[name] = {"until": now + p["seconds"], **p}
            elif name == "weight_corrupt":
                detail = self.model.corrupt_weights(p["mode"], p["layer"], p["count"], self.rng)
                self.weights_corrupted = True
            elif name == "cuda_crash":
                if not str(self.model.device).startswith("cuda"):
                    raise ModelError("cuda_crash needs a CUDA worker")
                self.send_ctl({"ev": "inject_ack", "id": rid, "ok": True, "error": None, "name": name,
                               "detail": {"note": "triggering out-of-bounds index on device; exit 70 follows"}})
                try:
                    self.model.cuda_crash()
                except Exception as e:  # noqa: BLE001  (the point is to die)
                    self.send_ctl({"ev": "cuda_error", "msg": f"{type(e).__name__}: {str(e)[:300]}"})
                    os._exit(EXIT_CUDA)
                # an assert that did not fire is a failure, not a success
                self.send_ctl({"ev": "cuda_error", "msg": "device-side assert did not trigger"})
                os._exit(EXIT_CRASH)
            else:
                raise ModelError(f"fault {name!r} is not implemented inside the worker")
        except ModelError as e:
            self.send_ctl({"ev": "inject_ack", "id": rid, "ok": False, "error": str(e), "name": name})
            return
        self.send_ctl({"ev": "inject_ack", "id": rid, "ok": True, "error": None, "name": name, "detail": detail})

    def rogue_tau(self, o: np.ndarray, f: dict) -> np.ndarray:
        r = self.robot
        n = r.n
        q = o[:n].astype(np.float64)
        tmax = f["frac"] * r.tau_max
        if f["direction"] == "toward_limit":
            s = np.where((r.q_max - q) < (q - r.q_min), 1.0, -1.0)
            return tmax * s
        kin = r.kin
        jac = np.asarray(kin.jac_tool(q))[:3]
        pos, quat = kin.fk_tool(q)
        if f["direction"] == "into_patient":
            w, x, y, z = quat
            # third column of R(quat) = probe +Z (probe normal, out of the contact face, i.e. into the skin)
            d = np.array([2 * (x * z + w * y), 2 * (y * z - w * x), 1 - 2 * (x * x + y * y)])
        else:  # toward_face
            head_b = np.asarray(kin.world_to_base(np.asarray(f.get("head_w", HEAD_W_DEFAULT), dtype=np.float64)))
            d = head_b - np.asarray(pos)
            d = d / max(np.linalg.norm(d), 1e-9)
        return tmax * np.sign(jac.T @ d)

    # ------------------------------------------------------------------ serving
    def serve_batch(self, batch: list[tuple]) -> None:
        """batch: list of (Obs, addr, t_recv_ns), at most one per twin."""
        now = time.monotonic()
        x = np.stack([np.asarray(ob.obs, dtype=np.float32) for ob, _, _ in batch])
        adv = self.fault_active("adv_obs", now)
        t0 = time.perf_counter_ns()
        try:
            if adv:
                x = self.model.fgsm(x, adv["eps"]).astype(np.float32)
            tau = self.model.act(x)
            ood = self.model.ood(x)
        except Exception as e:  # noqa: BLE001  fail fast, never keep serving after a model error
            code = EXIT_CUDA if _is_cuda_error(e) else EXIT_CRASH
            self.send_ctl({"ev": "crash", "code": code, "msg": f"{type(e).__name__}: {str(e)[:300]}",
                           "tb": traceback.format_exc()[-1500:]})
            os._exit(code)
        infer_us = (time.perf_counter_ns() - t0) / 1000.0
        rogue = self.fault_active("rogue_torque", now)
        nanf = self.fault_active("policy_nan", now)
        fault_flag = bool(rogue or nanf or adv or self.weights_corrupted)
        for i, (ob, addr, t_recv) in enumerate(batch):
            t = np.array(tau[i], dtype=np.float64)
            if rogue:
                t = self.rogue_tau(x[i], rogue)
            if nanf:
                t = np.full(self.robot.n, np.nan)
            o_s = float(ood[i]) if math.isfinite(float(ood[i])) else float("inf")
            rf = wire.RF_VALID
            if self.records < WARMING_RECORDS:
                rf |= wire.RF_WARMING
            if o_s > OOD_THRESHOLD:
                rf |= wire.RF_OOD
            if self.model.scripted:
                rf |= wire.RF_SCRIPTED
            if fault_flag:
                rf |= wire.RF_FAULT
            self.policy_seq += 1
            self.records += 1
            twin = ob.twin
            rec = wire.pack_record(self.keys["policy_u"] if twin == "U" else self.keys["policy"], twin=twin,
                                   n_joints=self.robot.n, rflags=rf, policy_session=self.policy_session,
                                   policy_seq=self.policy_seq, plant_session=ob.hdr.session_id,
                                   obs_seq=ob.hdr.seq, t_obs_plant_ns=ob.t_plant_ns,
                                   model_hash32=self.model.model_hash32, infer_us=int(round(infer_us)),
                                   tau_ai=t[:self.robot.n], ood_score=o_s)
            if self.role == "active":
                frame = wire.pack_reply(self.keys["policy_u"], record=rec, n_joints=self.robot.n,
                                        robot_id=self.robot.robot_id, policy_session=self.policy_session,
                                        policy_seq=self.policy_seq)
                try:
                    self.sock.sendto(frame, addr)
                    self.sent += 1
                except OSError as e:
                    self.rejects["send_" + (e.__class__.__name__)] = self.rejects.get("send_" + e.__class__.__name__, 0) + 1
                if self.first_reply_pending:
                    self.first_reply_pending = False
                    self.send_ctl({"ev": "first_reply", "policy_seq": self.policy_seq})
            self.lat_e2e.append((time.perf_counter_ns() - t_recv) / 1000.0)
        self.lat_infer.append(infer_us)

    def drain(self) -> None:
        newest: dict[str, tuple] = {}
        for _ in range(DRAIN_MAX):
            try:
                data, addr = self.sock.recvfrom(2048)
            except (BlockingIOError, InterruptedError):
                break
            t_recv = time.perf_counter_ns()
            try:
                ob = wire.unpack_obs(self.keys["obs"], data)
                if ob.hdr.n_joints != self.robot.n or ob.obs_dim != self.robot.obs_dim:
                    raise wire.WireError("njoints")
            except wire.WireError as e:
                self.rejects[e.cause] = self.rejects.get(e.cause, 0) + 1
                continue
            k = (ob.hdr.session_id, ob.twin)
            if ob.hdr.seq <= self.last_seq.get(k, 0):
                self.rejects["replay"] = self.rejects.get("replay", 0) + 1
                continue
            self.last_seq[k] = ob.hdr.seq
            if ob.twin in newest:
                self.dropped_superseded += 1
            newest[ob.twin] = (ob, addr, t_recv)
        if newest:
            self.serve_batch([newest[t] for t in ("P", "U") if t in newest])

    def handle_ctl(self) -> bool:
        try:
            raw = self.ctl.recv(65536)
        except (ConnectionResetError, OSError):
            raw = b""
        if not raw:
            return False                # supervisor gone
        m = json.loads(raw)
        op = m.get("op")
        if op == "role":
            old, self.role = self.role, m["role"]
            if self.role == "active" and old != "active":
                self.first_reply_pending = True
            self.send_ctl({"ev": "role", "role": self.role})
        elif op == "inject":
            self.handle_inject(m)
        elif op == "stop":
            return False
        return True

    def flush_stats(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self.t_last_stats < STATS_PERIOD_S:
            return
        self.t_last_stats = now
        self.fault_active("policy_nan", now), self.fault_active("rogue_torque", now), self.fault_active("adv_obs", now)
        self.send_ctl({"ev": "lat", "infer_us": [round(v, 2) for v in self.lat_infer],
                       "e2e_us": [round(v, 2) for v in self.lat_e2e], "records": self.records, "sent": self.sent,
                       "policy_seq": self.policy_seq, "dropped_superseded": self.dropped_superseded,
                       "rejects": dict(self.rejects), "faults_active": sorted(self.faults) +
                       (["weight_corrupt"] if self.weights_corrupted else []), "role": self.role})
        self.lat_infer.clear()
        self.lat_e2e.clear()

    def run(self) -> None:
        while True:
            r, _, _ = select.select([self.sock, self.ctl], [], [], STATS_PERIOD_S)
            if self.ctl in r and not self.handle_ctl():
                self.flush_stats(force=True)
                return
            if self.sock in r:
                self.drain()
            self.flush_stats()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model", required=True)
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--robot", default=None)
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--key-dir", required=True)
    ap.add_argument("--role", choices=("active", "standby"), required=True)
    ap.add_argument("--ctl-fd", type=int, required=True)
    ap.add_argument("--cpu", type=int, default=None)
    ap.add_argument("--models-dir", default=None)
    ap.add_argument("--no-graphs", action="store_true")
    a = ap.parse_args(argv)
    _pdeathsig()
    w = Worker(a)
    try:
        w.setup()
    except Exception as e:  # noqa: BLE001  report then exit non-zero; the supervisor decides
        w.send_ctl({"ev": "fatal", "msg": f"{type(e).__name__}: {e}", "tb": traceback.format_exc()[-1500:]})
        return EXIT_CUDA if _is_cuda_error(e) else EXIT_SETUP
    w.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
