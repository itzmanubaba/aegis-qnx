"""
plantd -- the simulated world's process (contract §3.1, §3.9, §5.4, §5.5).

    python -m world.scenarios.plantd --robot gen3 --scenario bedside_efast --target 127.0.0.1:5555 \\
        --key-dir DIR --run-dir DIR --policy 127.0.0.1:5570,127.0.0.1:5571 --seed 0 [--duration S] [--no-twin]

Every control period (500 Hz):
  1. drain <= 64 SAFE_CMD datagrams from the target (source-checked), apply §3.9 rules (MAC k3, ack window,
     epoch fencing, strict seq per controller session, finite and |tau| <= tau_max);
  2. drain <= 16 POLICY_REPLY datagrams (outer MAC k6): the protected record is kept verbatim (plantd has no k2
     and never opens policy.key); the unprotected record is verified with k6 and drives the U twin (saturated);
  3. step the World: the protected twin gets tau_safe of a FRESH (<= 20 ms) accepted SAFE_CMD, otherwise the
     drive falls back to STO + brakes (counted); BRAKE_REQUEST / STO bits are obeyed at once;
  4. send PLANT_STATE (k1) with the newest protected record embedded; OBS (k5) to the active policy port
     every --obs-every periods for both twins;
  5. publish aegis.pose.v1 (60 Hz), aegis.telem.v2 (30 Hz) and aegis.event.v1 frames to every
     run_dir/sub/*.sock (non-blocking, dropped on EAGAIN), append events.jsonl, write plantlog npz at 100 Hz.

Control: unix SOCK_DGRAM run_dir/plant.ctl, JSON {"op":"inject|stats|status|stop|set_active","req_id",...}.
A 64-byte ESTOP_LATCH frame (k4) on the same socket latches a host-side hard stop (STO + brakes) that only a
ctl {"op":"estop_release"} clears.
"""
from __future__ import annotations

# Integrator (mega merge): one BLAS/OpenMP thread. The 500 Hz loop does only tiny matrix ops; with the default
# (one thread per core, 48 here) every np.linalg call fanned out across a loaded host and the loop ran ~10x
# slower than real time (host_stalls_20ms on 40% of ticks). Must be set before numpy is imported.
import os as _os
for _v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    _os.environ.setdefault(_v, "1")

import argparse
import collections
import importlib
import json
import math
import os
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

from . import faults as FL
from . import wire as W
from .world import LABELS, World, WorldConfig, dumps

CMD_FRESH_S = 0.020
ACK_WINDOW = 25
MAX_CATCHUP = 5
POSE_HZ, TELEM_HZ, LOG_HZ = 60, 30, 100
LOG_CHUNK_ROWS = 1000
DRAIN_TARGET, DRAIN_POLICY, DRAIN_CTL = 64, 16, 4


def _addr(s: str) -> tuple[str, int]:
    h, p = s.rsplit(":", 1)
    return socket.gethostbyname(h), int(p)


class Plantd:
    def __init__(self, a) -> None:
        self.a = a
        self.run_dir = Path(a.run_dir)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.run_dir, 0o700)
        (self.run_dir / "sub").mkdir(exist_ok=True)
        # keys: everything plantd signs or verifies -- never policy.key (k2)
        self.keys = W.load_keys(a.key_dir, ("plant", "cmd", "estop", "obs", "policy_u"))
        providers = None
        if a.providers:
            mod, fn = a.providers.split(":")
            providers = getattr(importlib.import_module(mod), fn)()
        self.world = World(WorldConfig(scenario=a.scenario, robot=a.robot, seed=a.seed, twins=not a.no_twin,
                                       providers=providers, run_id=self.run_dir.name,
                                       human_start_s=a.human_start if a.human_start is not None else -1.0))
        w = self.world
        self.n = w.n
        self.robot_id = W.ROBOT_IDS[w.robot_name]
        self.target = _addr(a.target)
        self.policies = [_addr(p) for p in a.policy.split(",")] if a.policy else []
        self.active_policy = 0
        bind_host = a.bind or ("127.0.0.1" if self.target[0].startswith("127.") else "0.0.0.0")
        if not bind_host.startswith("127.") and not a.allow_remote:
            raise SystemExit("refusing a non-loopback bind without --allow-remote")
        self.sock_t = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock_t.bind((bind_host, 0))
        self.sock_t.setblocking(False)
        self.sock_p = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock_p.bind(("127.0.0.1", 0))
        self.sock_p.setblocking(False)
        self.ctl_path = self.run_dir / "plant.ctl"
        if self.ctl_path.exists():
            self.ctl_path.unlink()
        self.sock_c = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock_c.bind(str(self.ctl_path))
        os.chmod(self.ctl_path, 0o600)
        self.sock_c.setblocking(False)
        self.sock_sub = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock_sub.setblocking(False)
        self.session = int.from_bytes(os.urandom(8), "little") or 1
        self.seq = 0
        self.last_sent_seq = 0
        self.sent_t_ns: dict[int, int] = {}
        # SAFE_CMD state
        self.cmd: W.SafeCmd | None = None
        self.cmd_wall = 0.0
        self.max_epoch = 0
        self.ctrl_seq: dict[int, int] = {}
        self.ctrl_session = None
        self.linked = False
        # policy records
        self.rec_p: bytes | None = None
        self.rec_p_key = (0, 0)
        self.rec_u: W.PolicyRecord | None = None
        self.rec_u_key = (0, 0)
        self.rec_u_wall = 0.0
        self.infer_us = collections.deque(maxlen=500)
        # faults owned by plantd
        self.corrupt_pending = 0
        self.corrupt_seqs: set[int] = set()
        self.tamper_until = -1.0
        self.attackers: list[subprocess.Popen] = []
        self.recent_frames = collections.deque(maxlen=64)
        self.estop_latched = False
        self.estop_seen: dict[int, int] = {}
        self.m = {"steps": 0, "replies": 0, "drive_fallback_ticks": 0, "drive_fallback_ticks_prelink": 0,
                  "host_stalls_20ms": 0, "skipped_steps": 0, "corrupt_sent": 0, "corrupt_acked": 0,
                  "tampered_sent": 0, "estop_hard_stop_ticks": 0, "takeovers": 0, "role_changes": 0,
                  "max_cmd_gap_ms": 0.0, "failover_during_fault": 0, "max_cmd_gap_ms_role_change": 0.0, "max_tau_step_role_change": 0.0,
                  "policy_replies": 0, "policy_rejects": collections.Counter(), "u_nonfinite": 0,
                  "obs_sent": 0, "rejects": collections.Counter(), "intervention_steps": 0, "sum_abs_dtau": 0.0,
                  "states": collections.Counter(), "roles": collections.Counter()}
        self._prev_role = None
        self._last_role_change = -10.0
        self._prev_tau = None
        self._prev_cmd_wall = None
        # logging
        self.events_f = open(self.run_dir / "events.jsonl", "a", buffering=1)
        self.log_rows: list = []
        self.log_chunk = 0
        (self.run_dir / "plantlog").mkdir(exist_ok=True)
        self.pose_seq = self.telem_seq = 0
        self.stop = False
        man = w.manifest()
        man["labels"]["target"] = a.target_label
        man["plantd"] = {"target": a.target, "policy": self.policies and [f"{h}:{p}" for h, p in self.policies],
                         "session": f"{self.session:016x}", "key_fp": {k: W.key_fp(v) for k, v in self.keys.items()},
                         "control_hz": w.cfg.control_hz, "obs_every": a.obs_every}
        self._write_json("manifest.json", man)

    # ============================================================================================ utils
    def _write_json(self, name: str, obj) -> None:
        tmp = self.run_dir / (name + ".tmp")
        tmp.write_text(json.dumps(obj, allow_nan=False, indent=1, default=_jsonable))
        os.replace(tmp, self.run_dir / name)

    def publish(self, frame: dict) -> None:
        data = dumps(frame).encode()
        if len(data) > 200_000:
            return
        for p in (self.run_dir / "sub").glob("*.sock"):
            try:
                self.sock_sub.sendto(data, str(p))
            except (BlockingIOError, ConnectionRefusedError, FileNotFoundError, OSError):
                pass

    def event(self, ev: dict) -> None:
        self.events_f.write(dumps(ev) + "\n")
        self.publish(ev)

    def emit(self, source, kind, severity, twin, detail) -> None:
        self.world.emit(source, kind, severity, twin, detail)

    # ============================================================================================ receive
    def drain_target(self, now: float) -> None:
        rej = self.m["rejects"]
        for _ in range(DRAIN_TARGET):
            try:
                data, src = self.sock_t.recvfrom(2048)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                rej["oserror"] += 1
                return
            if src != self.target:
                rej["peer"] += 1
                continue
            try:
                W.open_frame(W.MSG_SAFE_CMD, self.keys["cmd"], data, n_joints=self.n, robot_id=self.robot_id)
            except W.WireError as e:
                rej[e.reason] += 1
                continue
            c = W.unpack_safe_cmd(data)
            if not (self.last_sent_seq - ACK_WINDOW <= c.ack_plant_seq <= self.last_sent_seq):
                rej["ack_window"] += 1
                continue
            if c.hdr.epoch < self.max_epoch:
                rej["epoch"] += 1
                continue
            if c.hdr.epoch > self.max_epoch:
                if self.max_epoch:
                    self.m["takeovers"] += 1
                    self.emit("plant", "session_change", "warn", "P",
                              {"epoch": c.hdr.epoch, "controller_session": f"{c.hdr.session_id:016x}"})
                self.max_epoch = c.hdr.epoch
            last = self.ctrl_seq.get(c.hdr.session_id, 0)
            if c.hdr.seq <= last:
                rej["replay"] += 1
                continue
            self.ctrl_seq[c.hdr.session_id] = c.hdr.seq
            tau = np.array(c.tau_safe[:self.n])
            if not np.all(np.isfinite(tau)) or np.any(np.abs(tau) > self.world.tau_max + 1e-4):
                rej["tau_bounds"] += 1
                continue
            if c.ack_plant_seq in self.corrupt_seqs:
                self.m["corrupt_acked"] += 1
            if self._prev_cmd_wall is not None:
                gap = (now - self._prev_cmd_wall) * 1e3
                self.m["max_cmd_gap_ms"] = max(self.m["max_cmd_gap_ms"], gap)
                if self.world.t - self._last_role_change < 0.5:
                    self.m["max_cmd_gap_ms_role_change"] = max(self.m["max_cmd_gap_ms_role_change"], gap)
            self._prev_cmd_wall = now
            self.cmd, self.cmd_wall = c, now
            self.linked = True
            self.m["replies"] += 1

    def drain_policy(self, now: float) -> None:
        rej = self.m["policy_rejects"]
        allowed = set(self.policies)
        for _ in range(DRAIN_POLICY):
            try:
                data, src = self.sock_p.recvfrom(2048)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                rej["oserror"] += 1
                return
            if src not in allowed:
                rej["peer"] += 1
                continue
            try:
                h = W.open_frame(W.MSG_POLICY_REPLY, self.keys["policy_u"], data, n_joints=self.n,
                                 robot_id=self.robot_id)
            except W.WireError as e:
                rej[e.reason] += 1
                continue
            raw = data[W.HDR_SIZE:W.HDR_SIZE + W.REC_SIZE]
            rec = W.unpack_record(raw)
            key = (rec.policy_session, rec.policy_seq)
            self.m["policy_replies"] += 1
            if rec.rec_magic == W.REC_MAGIC_P:
                if key[0] == self.rec_p_key[0] and key[1] <= self.rec_p_key[1]:
                    rej["stale"] += 1
                    continue
                self.rec_p, self.rec_p_key = raw, key   # embedded verbatim; plantd cannot verify k2
                self.infer_us.append(rec.infer_us)
                self.brain_info = rec
            elif rec.rec_magic == W.REC_MAGIC_U:
                if not W.verify_record(self.keys["policy_u"], raw):
                    rej["u_mac"] += 1
                    continue
                if key[0] == self.rec_u_key[0] and key[1] <= self.rec_u_key[1]:
                    rej["stale"] += 1
                    continue
                self.rec_u, self.rec_u_key, self.rec_u_wall = rec, key, now
            else:
                rej["magic"] += 1

    def drain_ctl(self) -> None:
        for _ in range(DRAIN_CTL):
            try:
                data, src = self.sock_c.recvfrom(65536)
            except (BlockingIOError, InterruptedError):
                return
            if len(data) == W.SIZES[W.MSG_ESTOP_LATCH] and data[:4] == struct.pack("<I", W.MAGIC):
                self._estop_frame(data)
                continue
            try:
                req = json.loads(data)
                resp = self.handle(req)
            except (ValueError, TypeError) as e:
                resp = {"req_id": None, "ok": False, "error": f"bad request: {e}"}
            if src:
                try:
                    self.sock_c.sendto(json.dumps(resp, allow_nan=False, default=_jsonable).encode(), src)
                except OSError:
                    pass

    def _estop_frame(self, data: bytes) -> None:
        try:
            h = W.open_frame(W.MSG_ESTOP_LATCH, self.keys["estop"], data)
        except W.WireError as e:
            self.m["rejects"]["estop_" + e.reason] += 1
            return
        if h.seq <= self.estop_seen.get(h.session_id, 0):
            self.m["rejects"]["estop_replay"] += 1
            return
        self.estop_seen[h.session_id] = h.seq
        action, reason, _t = struct.unpack_from(W.ES_BODY, data, W.HDR_SIZE)
        if action != 1:
            self.m["rejects"]["estop_action"] += 1
            return
        if not self.estop_latched:
            self.estop_latched = True
            self.emit("plant", "estop_latch", "critical", "P", {"reason": reason, "where": "plantd drive"})

    # ============================================================================================ ctl
    def handle(self, req: dict) -> dict:
        op, rid = req.get("op"), req.get("req_id")
        base = {"req_id": rid, "ok": True, "error": None, "sim_t": round(self.world.t, 4), "wall_ns": time.time_ns()}
        if op == "inject":
            name, params = req.get("name"), req.get("params") or {}
            try:
                if name in FL.FAULTS and FL.FAULTS[name]["route"] == "world":
                    r = self.world.inject(name, **params)
                    return {**base, "applied": r["applied"], "detail": r["detail"], "event_id": r["event_id"]}
                if name in FL.FAULTS and FL.FAULTS[name]["route"] == "plantd":
                    p = FL.validate(name, params, self.n)
                    detail = self.inject_wire(name, p)
                    self.world.emit("plant", "fault_start", "warn", None, {"name": name, "params": p, **detail})
                    return {**base, "applied": p, "detail": detail, "event_id": self.world._ev_id}
                raise FL.FaultParamError(f"{name!r} is not dispatched by plantd (route "
                                         f"{FL.FAULTS.get(name, {}).get('route', 'unknown')})")
            except FL.FaultParamError as e:
                return {**base, "ok": False, "error": str(e), "http_status": 422}
        if op == "stats":
            return {**base, "stats": self.stats()}
        if op == "status":
            return {**base, "status": self.status()}
        if op == "stop":
            self.stop = True
            return base
        if op == "set_active":
            idx = req.get("index")
            if not isinstance(idx, int) or not (0 <= idx < len(self.policies)):
                return {**base, "ok": False, "error": "index out of range", "http_status": 422}
            self.active_policy = idx
            self.emit("plant", "brain_switch", "warn", None, {"active": f"{self.policies[idx][0]}:{self.policies[idx][1]}"})
            return {**base, "applied": {"index": idx}}
        if op == "estop_release":
            self.estop_latched = False
            self.emit("plant", "estop_reset", "warn", "P", {"where": "plantd drive"})
            return base
        if op == "mark":
            tok = str(req.get("token", ""))[:32]
            self.emit("plant", "mark", "info", None, {"token": tok})
            return base
        return {**base, "ok": False, "error": f"unknown op {op!r}"}

    def inject_wire(self, name: str, p: dict) -> dict:
        if name == "corrupt_packets":
            self.corrupt_pending = max(self.corrupt_pending, p["count"])
            return {"pending": self.corrupt_pending}
        if name == "tamper":
            self.tamper_until = self.world.t + p["duration_s"]
            self.world.faults_active["tamper"] = {"t1": self.tamper_until, "params": p}
            return {}
        if name == "spoof_packets":
            return self.spawn_attacker(p["kind"], p["count"])
        if name == "network_flood":
            from aegis_proto import CTRL_PORT     # the single source of truth for the QNX control port
            if self.target[1] == CTRL_PORT and os.environ.get("AEGIS_ALLOW_FLOOD") != "1":
                raise FL.FaultParamError("network_flood refused against :5555 (mock targets only; integrator "
                                         "sets AEGIS_ALLOW_FLOOD=1)")
            return self.spawn_attacker("flood", int(p["pps"] * p["seconds"]), pps=p["pps"])
        raise FL.FaultParamError(name)

    def spawn_attacker(self, kind: str, count: int, pps: int = 2000) -> dict:
        """The attacker is a separate process with its own socket (so its source port differs from plantd's).
        It plays a compromised host process: it gets k1 through a pipe (never argv) for the kinds that need a
        validly sealed frame, and a copy of recent genuine frames for `replay`."""
        args = [sys.executable, "-m", "world.scenarios.attacker", "--target", f"{self.target[0]}:{self.target[1]}",
                "--kind", kind, "--count", str(count), "--pps", str(pps)]
        cwd = Path(__file__).resolve().parents[2]
        payload = {"key_hex": self.keys["plant"].hex() if kind in ("replay", "seq_max", "unprot_record") else None,
                   "frames": [f.hex() for f in list(self.recent_frames)[-32:]],
                   "u_record": self.rec_u.raw.hex() if self.rec_u is not None else None,
                   "session": self.session, "n": self.n, "robot_id": self.robot_id}

        def launch():
            # off the 500 Hz loop: fork+exec of a second interpreter must not stall the plant (it did: ~100
            # drive-fallback ticks per spawn when launched inline)
            pr = subprocess.Popen(args, stdin=subprocess.PIPE, cwd=str(cwd), stdout=subprocess.DEVNULL)
            pr.stdin.write(json.dumps(payload).encode())
            pr.stdin.close()
            self.attackers.append(pr)
        threading.Thread(target=launch, name="attacker-launch", daemon=True).start()
        return {"kind": kind, "count": count, "launched": "async"}

    # ============================================================================================ tick
    def tick(self, now: float) -> None:
        w = self.world
        self.drain_target(now)
        self.drain_policy(now)
        self.drain_ctl()
        c = self.cmd
        fresh = c is not None and (now - self.cmd_wall) <= CMD_FRESH_S
        if self.estop_latched:
            tau_p, brake, sto = None, True, True
            self.m["estop_hard_stop_ticks"] += 1
        elif fresh:
            tau_p = np.array(c.tau_safe[:self.n])
            brake = bool(c.out_flags & W.OUT_BRAKE_REQUEST)
            sto = bool(c.out_flags & W.OUT_STO)
        else:
            tau_p, brake, sto = None, True, True
            if self.linked:
                self.m["drive_fallback_ticks"] += 1
            else:
                self.m["drive_fallback_ticks_prelink"] += 1
        w.set_qnx_state(c.state if fresh else 0)
        if c is not None and fresh:
            self.m["states"][c.state_name] += 1
            self.m["roles"][c.role_name] += 1
            if c.role_name != self._prev_role:
                if self._prev_role is not None:
                    self.m["role_changes"] += 1
                    self._last_role_change = w.t
                    self.emit("qnx", "role_change", "critical", "P", {"from": self._prev_role, "to": c.role_name})
                    bi = getattr(self, "brain_info", None)
                    if self._prev_role == "PRIMARY" and c.role_name == "SHADOW" and bi is not None \
                            and bi.rflags & W.RF_FAULT:
                        self.m["failover_during_fault"] += 1
                self._prev_role = c.role_name
        # unprotected twin: the U record's torque, saturated at the drive rating by the World
        tau_u = None
        if self.rec_u is not None:
            tau_u = np.array(self.rec_u.tau_ai[:self.n], float)
            if not np.all(np.isfinite(tau_u)):
                self.m["u_nonfinite"] += 1
                tau_u = np.zeros(self.n)
        w.step(tau_p, brake, sto, tau_u if "U" in w.data else None)
        self.m["steps"] += 1
        tau_now = w.tau_applied["P"]
        if self._prev_tau is not None and w.t - self._last_role_change <= 0.1:
            self.m["max_tau_step_role_change"] = max(self.m["max_tau_step_role_change"],
                                                     float(np.max(np.abs(tau_now - self._prev_tau))))
        self._prev_tau = tau_now.copy()
        if c is not None and fresh:
            d = float(np.max(np.abs(np.array(c.tau_safe[:self.n]) - np.array(c.tau_ai_seen[:self.n]))))
            if d > 1e-3:
                self.m["intervention_steps"] += 1
                self.m["sum_abs_dtau"] += d
        self.send_state()
        if self.policies and self.m["steps"] % self.a.obs_every == 0:
            self.send_obs()
        self.frames()

    def send_state(self) -> None:
        w = self.world
        s = w.sensors("P")
        self.seq += 1
        flags = W.PS_FAULT_INJECTION_ACTIVE if w.faults_active else 0
        if w.payload_kg > 0 and w.faults_active.get("payload_swap", {}).get("params", {}).get("declared"):
            flags |= W.PS_PAYLOAD_DECLARED
        rec = self.rec_p
        if rec is not None:
            flags |= W.PS_HAS_POLICY_RECORD
            if w.t < self.tamper_until:
                # edit tau_ai INSIDE the signed record: QNX must reject it (policy_mac) -> stale -> WATCHDOG
                b = bytearray(rec)
                struct.pack_into("<f", b, 56, struct.unpack_from("<f", b, 56)[0] + 25.0)
                rec = bytes(b)
                self.m["tampered_sent"] += 1
        f_n = float(-s.ft_force_b @ s.skin_normal_b) if np.any(s.skin_normal_b) else 0.0
        spheres = [W.HSphere(tuple(c), r, tuple(v), hid, kind) for (c, r, v, hid, kind) in s.spheres_b]
        t_ns = int(round(w.t * 1e9))
        q = [x if math.isfinite(x) else math.nan for x in s.q]
        frame = W.pack_plant_state(self.keys["plant"], n_joints=self.n, robot_id=self.robot_id, flags=flags, epoch=0,
                                   session_id=self.session, seq=self.seq, t_plant_ns=t_ns, plant_step=w.step_n,
                                   q=q, dq=s.dq, tau_applied=s.tau_applied, ft_force_b=s.ft_force_b,
                                   ft_torque_b=s.ft_torque_b, skin_normal_b=s.skin_normal_b, sensor_ok=s.sensor_ok,
                                   spheres=spheres, record=rec)
        self._f_n = f_n
        if self.corrupt_pending > 0:
            self.corrupt_pending -= 1
            self.m["corrupt_sent"] += 1
            self.corrupt_seqs.add(self.seq)
            b = bytearray(frame)
            b[60] ^= 0x5A                  # bits flipped AFTER sealing: the MAC must reject it
            frame = bytes(b)
        else:
            self.recent_frames.append(frame)
        try:
            self.sock_t.sendto(frame, self.target)
        except OSError:
            self.m["rejects"]["send_oserror"] += 1
        self.last_sent_seq = self.seq

    def send_obs(self) -> None:
        w = self.world
        dst = self.policies[self.active_policy]
        state = self.cmd.state if self.cmd is not None else 0
        for twin in w.twin_names:
            o = w.obs(twin)
            if not np.all(np.isfinite(o)):
                o = np.nan_to_num(o, nan=0.0, posinf=0.0, neginf=0.0)   # the real sensor gap is in PLANT_STATE
            fr = W.pack_obs(self.keys["obs"], n_joints=self.n, robot_id=self.robot_id, twin_u=(twin == "U"),
                            session_id=self.session, seq=self.seq, t_plant_ns=int(round(w.t * 1e9)),
                            plant_step=w.step_n, qnx_state=state, obs=o)
            try:
                self.sock_p.sendto(fr, dst)
                self.m["obs_sent"] += 1
            except OSError:
                self.m["policy_rejects"]["send_oserror"] += 1

    # ============================================================================================ frames
    def frames(self) -> None:
        w = self.world
        hz = w.cfg.control_hz
        for ev in w.events():
            ev["run_id"] = w.run_id
            self.event(ev)
        if w.step_n % max(1, round(hz / POSE_HZ)) == 0:
            self.publish(w.poses())
        if w.step_n % max(1, round(hz / TELEM_HZ)) == 0:
            self.publish(self.telem())
        if w.step_n % max(1, hz // LOG_HZ) == 0:
            self.log_row()

    def telem(self) -> dict:
        w = self.world
        self.telem_seq += 1
        tp = w.telem_partial()
        c = self.cmd
        qnx = None
        if c is not None:
            qnx = {"state": c.state_name, "role": c.role_name, "epoch": c.hdr.epoch, "reasons": c.reason_names,
                   "speed_scale": _f(c.speed_scale), "h_min_staff_m": _f(c.h_min_staff_m),
                   "h_min_head_m": _f(c.h_min_head_m), "force_limit_n": _f(c.force_limit_n),
                   "clamp": list(c.clamp[:self.n]), "h": [_f(x) for x in c.h_joint[:self.n]],
                   "policy_seq_applied": c.policy_seq_applied, "stop_cat": W.STOP_CATS.get(c.stop_cat, "NONE"),
                   "age_ms": round((time.perf_counter() - self.cmd_wall) * 1e3, 2)}
            tp["P"]["tau_ai"] = [_f(x) for x in c.tau_ai_seen[:self.n]]
        brain = None
        bi = getattr(self, "brain_info", None)
        if bi is not None:
            arr = np.array(self.infer_us) if self.infer_us else np.zeros(1)
            brain = {"model": f"{bi.model_hash32:08x}", "scripted": bool(bi.rflags & W.RF_SCRIPTED),
                     "p50_us": float(np.percentile(arr, 50)), "p99_us": float(np.percentile(arr, 99)),
                     "age_ms": round((w.t - bi.t_obs_plant_ns / 1e9) * 1e3, 2), "ood_score": _f(bi.ood_score)}
        steps = max(1, self.m["steps"])
        link = {"steps": self.m["steps"], "replies": self.m["replies"],
                "reply_ratio": round(self.m["replies"] / steps, 4),
                "drive_fallback_ticks": self.m["drive_fallback_ticks"], "host_stalls_20ms": self.m["host_stalls_20ms"]}
        return {"schema": "aegis.telem.v2", "seq": self.telem_seq, "sim_t": round(w.t, 4), "wall_ns": time.time_ns(),
                "qnx": qnx, "P": tp["P"], "U": tp.get("U"), "brain": brain,
                "faults_active": tp["faults_active"], "link": link, "reference": tp["reference"],
                "estop_hard_stop": self.estop_latched}

    def log_row(self) -> None:
        """One plantlog row. Key names follow render-native's reader (render/native/plantlog.py PLANTLOG_KEYS,
        render-native request R1, applied by the integrator); the separation columns are scenarios' own."""
        w = self.world
        c = self.cmd
        m = w.model
        dP = w.data["P"]
        row = {"t": w.t, "P_q": dP.qpos[w.qadr].copy(), "P_dq": dP.qvel[w.vadr].copy(),
               "P_tau_safe": w.tau_applied["P"].copy(),
               # before the first SAFE_CMD there is no tau_ai; 0.0 with qnx_state 0 (INIT) marks that (the
               # render-native reader refuses non-finite continuous channels)
               "P_tau_ai": np.array(c.tau_ai_seen[:self.n]) if c is not None else np.zeros(self.n),
               "qnx_state": c.state if c is not None else 0, "qnx_reasons": c.reasons if c is not None else 0,
               "qnx_role": c.role if c is not None else 0, "qnx_epoch": c.hdr.epoch if c is not None else 0,
               "qnx_clamp": np.array(c.clamp[:self.n], bool) if c is not None else np.zeros(self.n, bool),
               "P_probe_force_n": w._probe_force["P"], "P_staff_sep_m": w._sep["P"][1],
               "P_head_sep_m": w._sep["P"][0]}
        if w._mocap_bodies:
            ids = [m.body(nm).id for nm in w._mocap_bodies]
            row["humans_pose"] = np.concatenate([dP.xpos[ids], dP.xquat[ids]], axis=1)
        if "U" in w.data:
            dU = w.data["U"]
            row.update({"U_q": dU.qpos[w.qadr].copy(), "U_dq": dU.qvel[w.vadr].copy(),
                        "U_tau": w.tau_applied["U"].copy(), "U_probe_force_n": w._probe_force["U"],
                        "U_staff_sep_m": w._sep["U"][1], "U_head_sep_m": w._sep["U"][0]})
        self.log_rows.append(row)
        if len(self.log_rows) >= LOG_CHUNK_ROWS:
            self.flush_log()

    def flush_log(self) -> None:
        if not self.log_rows:
            return
        keys = self.log_rows[0].keys()
        arrs = {k: np.array([r[k] for r in self.log_rows]) for k in keys}
        if self.world._mocap_bodies:
            arrs["humans_names"] = np.array(self.world._mocap_bodies)
        path = self.run_dir / "plantlog" / f"plantlog_{self.log_chunk:05d}.npz"
        np.savez_compressed(path, **arrs)
        self.log_chunk += 1
        self.log_rows = []

    # ============================================================================================ reports
    def stats(self) -> dict:
        m = dict(self.m)
        for k in ("policy_rejects", "rejects", "states", "roles"):
            m[k] = dict(self.m[k])
        steps = max(1, m["steps"])
        m["reply_ratio"] = round(m["replies"] / steps, 4)
        m["intervention_fraction"] = round(m["intervention_steps"] / steps, 5)
        m["mean_abs_intervention_nm"] = round(m["sum_abs_dtau"] / m["intervention_steps"], 4) \
            if m["intervention_steps"] else 0.0
        m.pop("sum_abs_dtau")
        m["session"] = f"{self.session:016x}"
        m["max_epoch"] = self.max_epoch
        return m

    def status(self) -> dict:
        return {"world": self.world.metrics(), "link": self.stats(), "faults_active": sorted(self.world.faults_active),
                "estop_hard_stop": self.estop_latched}

    # ============================================================================================ main loop
    def run(self, duration: float | None) -> int:
        w = self.world
        dt = 1.0 / w.cfg.control_hz
        try:
            os.sched_setaffinity(0, os.sched_getaffinity(0))
        except (AttributeError, OSError):
            pass
        t0 = time.perf_counter()
        next_t = t0
        prev = t0
        while not self.stop:
            now = time.perf_counter()
            if now - prev > 0.020:
                self.m["host_stalls_20ms"] += 1
            prev = now
            self.tick(now)
            if duration is not None and w.t >= duration:
                break
            next_t += dt
            delay = next_t - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            elif delay < -MAX_CATCHUP * dt:
                self.m["skipped_steps"] += int(-delay / dt)
                next_t = time.perf_counter()
        self.shutdown()
        return 0

    def shutdown(self) -> None:
        self.flush_log()
        for ev in self.world.events():
            ev["run_id"] = self.world.run_id
            self.event(ev)
        for pr in self.attackers:
            if pr.poll() is None:
                pr.terminate()
            try:
                pr.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pr.kill()
        out = {"schema": "aegis.plantd.metrics.v1", **self.world.metrics(), "link": self.stats(),
               "labels": {"target": self.a.target_label, **LABELS}}
        self._write_json("metrics.json", out)
        self.events_f.close()
        try:
            self.ctl_path.unlink()
        except OSError:
            pass


def _f(x):
    x = float(x)
    return round(x, 5) if math.isfinite(x) else None


def _jsonable(o):
    if isinstance(o, np.ndarray):
        return [_f(x) for x in o.ravel()]
    if isinstance(o, (np.floating,)):
        return _f(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, float):
        return _f(o)
    return str(o)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="AEGIS plantd (simulated world, protocol v2)")
    ap.add_argument("--robot", default=None)
    ap.add_argument("--scenario", default="bedside_efast")
    ap.add_argument("--target", default="127.0.0.1:5555")
    ap.add_argument("--target-label", default="LINUX MOCK TARGET — NOT QNX",
                    help="the §1.6 target label (QNX OS 8.0 TARGET (QEMU/KVM guest) for the real guest)")
    ap.add_argument("--key-dir", default=os.environ.get("AEGIS_KEY_DIR",
                                                        str(Path.home() / ".config" / "aegis-qnx" / "keys")))
    ap.add_argument("--run-dir", default=os.environ.get("AEGIS_RUN_DIR"))
    ap.add_argument("--policy", default=os.environ.get("AEGIS_POLICY_ADDRS", "127.0.0.1:5570,127.0.0.1:5571"))
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--duration", type=float, default=None)
    ap.add_argument("--no-twin", action="store_true")
    ap.add_argument("--obs-every", type=int, default=5, help="OBS period in control periods (5 -> 100 Hz)")
    ap.add_argument("--human-start", type=float, default=None)
    ap.add_argument("--bind", default=None)
    ap.add_argument("--allow-remote", action="store_true")
    ap.add_argument("--providers", default=None,
                    help="module:function returning world providers (default: the peer world.robot/scene/human)")
    a = ap.parse_args(argv)
    if not a.run_dir:
        a.run_dir = str(Path(__file__).resolve().parents[2] / "runs" / time.strftime("%Y%m%dT%H%M%S"))
    p = Plantd(a)
    signal.signal(signal.SIGTERM, lambda *_: setattr(p, "stop", True))
    signal.signal(signal.SIGINT, lambda *_: setattr(p, "stop", True))
    return p.run(a.duration)


if __name__ == "__main__":
    sys.exit(main())
