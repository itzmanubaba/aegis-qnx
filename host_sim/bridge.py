"""
PlantBridge: the 500 Hz Linux-host physics loop (wire protocol v1, the variant-B / fallback path).

Every 2 ms it
  1. runs the scripted reference policy for BOTH arms (same policy, same faults),
  2. sends the protected arm's state + policy torque to the QNX target (UDP :5555),
  3. applies the latest valid safe torque from QNX to the protected arm,
     and the policy torque (saturated at the actuator rating) to the unprotected baseline arm,
  4. integrates both arms and accounts safety invariants.

If no valid QNX command arrives for DRIVE_TIMEOUT_S the simulated drive applies
its own local brake (like a real servo drive's command-timeout reaction) and the
`drive_fallback_ticks` counter records it -- the E2E verifier asserts it stays 0,
i.e. QNX (primary or shadow) was always in control.

Return-path hardening (v1 wire; findings L-07, NET1-01, NET2-01..03, NET2-06, NET3-02):
  * replies are accepted only from the target's address (recvfrom + compare),
  * a reply must acknowledge a seq this bridge actually sent, within REPLY_WINDOW
    packets of the newest, and be strictly newer than the last accepted one
    (a forged seq=2^64-1 or a re-sent old reply can neither lock out nor refresh the link),
  * at most MAX_DRAIN datagrams are read per plant step and socket I/O happens
    outside the bridge lock (a junk flood cannot stall the physics or the UI),
  * the simulated drive refuses non-finite torque and saturates at its rating
    (aegis_params.TAU_MAX), as a real servo drive would,
  * every rejected datagram is counted by cause in metrics()["reply_rejects"].
The v1 wire format itself is unauthenticated (CRC-32 only); protocol v2 (world.scenarios.plantd)
adds HMAC keys, sessions and epochs.
"""
from __future__ import annotations

import collections
import math
import os
import socket
import threading
import time

import aegis_params as P
import aegis_proto as proto
from plant import make_arm
from policy import FaultInjector, PolicyChannel, reference

DT = 0.002
DRIVE_TIMEOUT_S = 0.050
REPLY_WINDOW = 25          # a reply may acknowledge one of the last 25 packets sent (50 ms at 500 Hz)
MAX_DRAIN = 16             # datagrams read per plant step (bounded; junk floods cannot stall physics)
MAX_CATCHUP_STEPS = 5      # after a host stall, at most this many back-to-back steps, then skip time
CORRUPT_MAX_PENDING = 100  # corrupt-packet faults set, never accumulate, the pending count (WEB2-02)
REJECT_CAUSES = ("source", "length", "crc", "seq_future", "seq_stale", "seq_old", "nonfinite", "oserror")


class PlantBridge:
    def __init__(self, host: str = "127.0.0.1", port: int = proto.CTRL_PORT, backend: str = "mujoco",
                 drive_timeout_s: float = DRIVE_TIMEOUT_S) -> None:
        # Resolve once so the source check compares like with like ("localhost" -> 127.0.0.1).
        self.addr = (socket.gethostbyname(host), port)
        self.drive_timeout_s = drive_timeout_s
        self.backend = backend
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # Bind explicitly to loopback when the target is local, so the reply port is not reachable
        # from other interfaces (NET2-01). Remote targets keep an ephemeral wildcard bind.
        if self.addr[0].startswith("127."):
            self.sock.bind(("127.0.0.1", 0))
        self.sock.setblocking(False)
        self.lock = threading.RLock()
        # The sequence number belongs to the UDP link, not the simulation: rewinding it on a
        # re-home would make every fresh reply look older than one still in flight.
        self.seq = 0
        self.events: collections.deque = collections.deque(maxlen=300)
        self.event_id = 0
        self.run_epoch = -1
        self._thread: threading.Thread | None = None
        self._running = False
        self.error: str | None = None
        self.reset()

    # ------------------------------------------------------------------ state
    def reset(self) -> None:
        with self.lock:
            self.qnx_arm = make_arm(self.backend)
            self.raw_arm = make_arm(self.backend, hard_stops=True)
            (r0, r1), _ = reference(0.0)
            self.qnx_arm.reset((r0, r1))
            self.raw_arm.reset((r0, r1))
            self.backend_name = self.qnx_arm.name
            self.pol_q = PolicyChannel()
            self.pol_r = PolicyChannel()
            self.faults = FaultInjector()
            self.n = 0
            # Audit-feed epoch: bumped on every re-home so the UI can separate runs exactly
            # (sim time restarts at 0, so timestamps alone cannot).
            self.run_epoch += 1
            self.sim_t = 0.0
            self.tau_ai = (0.0, 0.0)
            self.tau_raw = (0.0, 0.0)
            self.tau_apply = (0.0, 0.0)
            self.policy_valid = True
            self.fault_active = False
            self.reply: proto.CmdPacket | None = None
            self.reply_wall = 0.0
            self.reply_age_pkts: int | None = None   # self.seq - reply.seq when last accepted
            self.corrupt_pending = 0
            self.corrupt_seqs: set[int] = set()
            self.reset_metrics()

    def reset_metrics(self) -> None:
        with self.lock:
            self.m = {
                "steps": 0,
                "qnx_violation_steps": 0,
                "raw_violation_steps": 0,
                "raw_crashes": 0,
                "qnx_min_limit_distance": 1e9,
                "drive_fallback_ticks": 0,
                "host_stalls_20ms": 0,          # Linux-host plant loop hiccups (diagnostic count)
                "skipped_steps": 0,             # simulated steps dropped after a host stall (REALISM2-06)
                "replies": 0,
                "reply_rejects": {c: 0 for c in REJECT_CAUSES},
                "corrupt_sent": 0,
                "corrupt_acked": 0,             # replies acknowledging a corrupted seq (must stay 0)
                "drive_rejected_nonfinite": 0,  # replies whose torque was not finite (drive refused them)
                "drive_saturated_ticks": 0,     # ticks where the drive saturated a QNX torque at its rating
                "max_tau_step": 0.0,            # max |tau_apply(k) - tau_apply(k-1)| on the protected arm, Nm
                "max_tau_step_role_change": 0.0,  # same, within +-100 ms of a PRIMARY<->SHADOW edge (DEMO1-08)
                "track_sq_err": 0.0,            # sum of squared joint tracking error vs the reference (AI3-06)
                "intervention_steps": 0,        # steps where the applied torque differs from the policy request
                "sum_abs_intervention": 0.0,
                "states_seen": collections.Counter(),
                "roles_seen": collections.Counter(),
                "failover_transitions": 0,
                "handback_transitions": 0,
                "failover_during_rogue": 0,     # PRIMARY->SHADOW edges observed while rogue torque was active
            }
            self.raw_arm.crashes = 0
            self._prev_state = None
            self._prev_role = None
            self._last_clamp_ev = -10.0
            self._last_role_change_t = -10.0
            self._prev_tau_apply = None

    def add_event(self, src: str, sev: str, msg: str, prior: bool = False) -> None:
        """prior=True: the entry was recorded on the target before this session (no sim time)."""
        with self.lock:
            self.event_id += 1
            self.events.append({"id": self.event_id, "t": None if prior else round(self.sim_t, 3),
                                "src": src, "sev": sev, "msg": msg,
                                "run": -1 if prior else self.run_epoch})

    # ------------------------------------------------------------------ faults
    def inject_rogue(self, duration: float = 1.5) -> None:
        with self.lock:
            self.faults.inject_rogue(self.sim_t, duration)
        self.add_event("host", "WARNING", f"FAULT: rogue policy torque +{proto_fmt(self.faults.rogue_tau)} Nm "
                       f"(saturated at the drive rating) for {duration:.1f} s")

    def inject_freeze(self, duration: float = 0.25) -> None:
        with self.lock:
            self.faults.inject_freeze(self.sim_t, duration)
        self.add_event("host", "WARNING", f"FAULT: policy output freeze for {int(duration * 1000)} ms")

    def inject_corrupt(self, count: int = 5) -> None:
        count = int(count)
        with self.lock:
            # Set, do not accumulate (WEB2-02): repeated requests cannot queue minutes of bad packets.
            self.corrupt_pending = min(CORRUPT_MAX_PENDING, max(self.corrupt_pending, count))
        self.add_event("host", "WARNING", f"FAULT: {count} corrupted (bad CRC32) plant packets")

    # ------------------------------------------------------------------ loop
    def start(self) -> None:
        if self._thread:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="plant-500Hz", daemon=True)
        self._thread.start()

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stop(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=1.0)
            self._thread = None

    def _loop(self) -> None:
        # Best effort: the simulated physical world should not stall when the demo
        # laptop is busy (browser, screen recorder). Ignored without privileges.
        try:
            os.sched_setscheduler(0, os.SCHED_FIFO, os.sched_param(10))
            self.rt_sched = True
        except (AttributeError, PermissionError, OSError):
            self.rt_sched = False
        next_t = time.perf_counter()
        prev = next_t
        while self._running:
            t_step = time.perf_counter()
            if t_step - prev > 0.020:
                self.m["host_stalls_20ms"] += 1
            prev = t_step
            try:
                self.step()
            except Exception as exc:  # never let the plant thread die silently
                self.error = f"{type(exc).__name__}: {exc}"
                self.add_event("host", "ERROR", f"plant loop crashed: {self.error}")
                self._running = False
                raise
            next_t += DT
            delay = next_t - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            elif delay < -MAX_CATCHUP_STEPS * DT:
                # Fell behind (host hiccup): never burst more than MAX_CATCHUP_STEPS back-to-back
                # steps -- a burst runs the plant many times faster than the wall-clock controller
                # (REALISM2-06). The lost time is skipped and counted.
                with self.lock:
                    self.m["skipped_steps"] += int(-delay / DT)
                next_t = time.perf_counter()

    # ------------------------------------------------------------------ one period
    def step(self) -> None:
        """One 2 ms plant period: policy -> send -> (unlocked) receive -> apply -> integrate."""
        with self.lock:
            pkt = self._prepare()
        try:
            self.sock.sendto(pkt, self.addr)
        except OSError:
            pass
        batch = self._recv_batch()
        with self.lock:
            self._finish(batch)

    def _prepare(self) -> bytes:
        t = self.sim_t
        qa, ra = self.qnx_arm, self.raw_arm
        tau_q, valid_q, fault_q = self.pol_q.command(t, qa.q, qa.dq, self.faults, t)
        tau_r, _, _ = self.pol_r.command(t, ra.q, ra.dq, self.faults, t)
        # L-12: the fault-injection marker is test bookkeeping and never goes on the wire to the device under test
        flags = proto.FLAG_POLICY_VALID if valid_q else 0
        self.seq += 1
        pkt = proto.pack_plant(self.seq, time.monotonic_ns(), qa.q, qa.dq, tau_q, flags)
        if self.corrupt_pending > 0:
            self.corrupt_pending -= 1
            self.m["corrupt_sent"] += 1
            self.corrupt_seqs.add(self.seq)
            bad = bytearray(pkt)
            bad[30] ^= 0x5A          # flip bits inside q[]: CRC32 must reject it
            pkt = bytes(bad)
        self.tau_ai, self.tau_raw = tau_q, tau_r
        self.policy_valid, self.fault_active = valid_q, fault_q
        return pkt

    def _recv_batch(self) -> list[tuple[bytes, tuple]]:
        """Read at most MAX_DRAIN datagrams. Called WITHOUT the bridge lock held."""
        out: list[tuple[bytes, tuple]] = []
        for _ in range(MAX_DRAIN):
            try:
                data, src = self.sock.recvfrom(256)
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                # e.g. ICMP port-unreachable surfaced on the socket: count it and end this round
                # instead of spinning (NET2-06).
                out.append((b"", ("oserror", 0)))
                break
            out.append((data, src))
        return out

    def _accept(self, batch, now: float) -> None:
        """Validate replies (lock held). Every rejection is counted by cause."""
        rej = self.m["reply_rejects"]
        for data, src in batch:
            if src[0] == "oserror":
                rej["oserror"] += 1
                continue
            if (src[0], src[1]) != self.addr:
                rej["source"] += 1
                continue
            if len(data) != proto.CMD_SIZE:
                rej["length"] += 1
                continue
            pkt = proto.unpack_cmd(data)
            if pkt is None:
                rej["crc"] += 1
                continue
            if pkt.seq > self.seq:                       # acknowledges a packet never sent (NET1-01)
                rej["seq_future"] += 1
                continue
            if pkt.seq < self.seq - REPLY_WINDOW:        # answers a state too old to act on (NET2-03)
                rej["seq_old"] += 1
                continue
            if self.reply is not None and pkt.seq <= self.reply.seq:
                rej["seq_stale"] += 1                    # duplicate/reordered: never refreshes the link
                continue
            if not all(math.isfinite(x) for x in pkt.tau_safe):
                rej["nonfinite"] += 1
                self.m["drive_rejected_nonfinite"] += 1
                continue
            if pkt.seq in self.corrupt_seqs:
                self.m["corrupt_acked"] += 1
            self.reply = pkt
            self.reply_wall = now
            self.reply_age_pkts = self.seq - pkt.seq
            self.m["replies"] += 1

    def _finish(self, batch) -> None:
        now = time.perf_counter()
        self._accept(batch, now)
        qa, ra = self.qnx_arm, self.raw_arm
        have = self.reply is not None and (now - self.reply_wall) <= self.drive_timeout_s
        if have:
            tau = list(self.reply.tau_safe)
            sat = False
            for i in range(2):                           # the drive enforces its own rating (NET3-02)
                if abs(tau[i]) > P.TAU_MAX[i]:
                    tau[i] = math.copysign(P.TAU_MAX[i], tau[i])
                    sat = True
            if sat:
                self.m["drive_saturated_ticks"] += 1
            self.tau_apply = (tau[0], tau[1])
        else:
            if self.reply is not None:
                self.m["drive_fallback_ticks"] += 1
            self.tau_apply = (-P.KD_SAFE * qa.dq[0], -P.KD_SAFE * qa.dq[1])

        qa.step(self.tau_apply, DT)
        # A real drive saturates (REALISM1-02): the unprotected arm gets the policy torque clipped
        # to the same actuator rating, never 80/60 Nm on 18/14 Nm motors.
        tau_r = tuple(max(-P.TAU_MAX[i], min(P.TAU_MAX[i], self.tau_raw[i])) for i in range(2))
        self.tau_raw_applied = tau_r
        ra.step(tau_r, DT)
        self.n += 1
        self.sim_t = self.n * DT
        self._account()

    def _account(self) -> None:
        m = self.m
        m["steps"] += 1
        qa = self.qnx_arm
        if qa.violated():
            m["qnx_violation_steps"] += 1
        if self.raw_arm.violated():
            m["raw_violation_steps"] += 1
        m["raw_crashes"] = self.raw_arm.crashes
        d = min(min(P.Q_MAX[i] - qa.q[i], qa.q[i] - P.Q_MIN[i]) for i in range(2))
        m["qnx_min_limit_distance"] = min(m["qnx_min_limit_distance"], d)
        (r0, r1), _ = reference(self.sim_t)
        m["track_sq_err"] += (qa.q[0] - r0) ** 2 + (qa.q[1] - r1) ** 2
        diff = max(abs(self.tau_apply[i] - self.tau_ai[i]) for i in range(2))
        if diff > 1e-3:
            m["intervention_steps"] += 1
            m["sum_abs_intervention"] += diff
        if self._prev_tau_apply is not None:
            step = max(abs(self.tau_apply[i] - self._prev_tau_apply[i]) for i in range(2))
            m["max_tau_step"] = max(m["max_tau_step"], step)
            if abs(self.sim_t - self._last_role_change_t) <= 0.1:
                m["max_tau_step_role_change"] = max(m["max_tau_step_role_change"], step)
        self._prev_tau_apply = self.tau_apply
        if self.reply is None:
            return
        st, role = self.reply.state_name, self.reply.role_name
        m["states_seen"][st] += 1
        m["roles_seen"][role] += 1
        if role != self._prev_role:
            if self._prev_role is not None:
                self._last_role_change_t = self.sim_t
            if self._prev_role == "PRIMARY" and role == "SHADOW":
                m["failover_transitions"] += 1
                if self.faults.rogue_active(self.sim_t):
                    m["failover_during_rogue"] += 1
                self.add_event("qnx", "CRITICAL", "N+1 FAILOVER: shadow_controller now driving the arm")
            elif self._prev_role == "SHADOW" and role == "PRIMARY":
                m["handback_transitions"] += 1
                self.add_event("qnx", "NOTICE", "Respawned safety_supervisor is PRIMARY again")
            self._prev_role = role
        if st != self._prev_state:
            if st == "CBF_CLAMPED":
                if self.sim_t - self._last_clamp_ev > 0.5:
                    self.add_event("qnx", "NOTICE", "CBF_CLAMPED: unsafe policy torque filtered")
                self._last_clamp_ev = self.sim_t
            elif st in ("WATCHDOG", "ESTOP"):
                self.add_event("qnx", "WARNING" if st == "WATCHDOG" else "CRITICAL", f"state -> {st}")
            self._prev_state = st

    # ------------------------------------------------------------------ views
    def snapshot(self) -> dict:
        with self.lock:
            r = self.reply
            now = time.perf_counter()
            link_ok = r is not None and (now - self.reply_wall) <= self.drive_timeout_s
            # No reply yet / link lost: margins are unknown. The v1 UI expects numbers, so
            # margin_pct stays numeric, and `margin_valid` says whether it means anything (UI2-02).
            margins = list(r.cbf_margin) if r else [0.0, 0.0]
            margins = [x if math.isfinite(x) else 0.0 for x in margins]
            return {
                "t": round(self.sim_t, 3),
                "backend": self.backend_name,
                "qnx": {"q": list(self.qnx_arm.q), "dq": list(self.qnx_arm.dq), "tau": list(self.tau_apply),
                        "violated": self.qnx_arm.violated()},
                "raw": {"q": list(self.raw_arm.q), "dq": list(self.raw_arm.dq), "tau": list(self.tau_raw),
                        "violated": self.raw_arm.violated()},
                "tau_ai": list(self.tau_ai),
                "policy_valid": self.policy_valid,
                "fault_active": self.fault_active,
                "rogue": self.faults.rogue_active(self.sim_t),
                "freeze": self.faults.freeze_active(self.sim_t),
                "link_ok": link_ok,
                "state": r.state_name if (r and link_ok) else "NO LINK",
                "role": r.role_name if r else "NONE",
                "qnx_tick": r.tick if r else 0,
                "cbf_margin": margins,
                "margin_pct": [P.margin_pct(margins[i], i) for i in range(2)],
                "margin_valid": link_ok,
                "reply_age_pkts": self.reply_age_pkts if link_ok else None,
                # UI2-03: how old the shown target data is (host wall clock since the reply was accepted)
                "reply_age_ms": round((now - self.reply_wall) * 1e3, 2) if r is not None else None,
                "clamp_events": r.clamp_events if r else 0,
                "failover_count": r.failover_count if r else 0,
                "limits": {"q_min": P.Q_MIN, "q_max": P.Q_MAX, "delta": P.DELTA},
                "metrics": self.metrics(),
            }

    def metrics(self) -> dict:
        with self.lock:
            m = dict(self.m)
            m["states_seen"] = dict(self.m["states_seen"])
            m["roles_seen"] = dict(self.m["roles_seen"])
            m["reply_rejects"] = dict(self.m["reply_rejects"])
            m["qnx_min_limit_distance"] = round(m["qnx_min_limit_distance"], 4) if m["steps"] else None
            n = max(1, m["steps"])
            m["tracking_rmse_rad"] = round(math.sqrt(m["track_sq_err"] / (2 * n)), 5) if m["steps"] else None
            m["intervention_fraction"] = round(m["intervention_steps"] / n, 5) if m["steps"] else None
            m["mean_abs_intervention_nm"] = (round(m["sum_abs_intervention"] / m["intervention_steps"], 4)
                                             if m["intervention_steps"] else 0.0)
            m["reply_ratio"] = round(m["replies"] / n, 4) if m["steps"] else None
            return m

    def events_since(self, last_id: int) -> list[dict]:
        with self.lock:
            return [e for e in self.events if e["id"] > last_id]


def proto_fmt(tau) -> str:
    return "/".join(f"{x:.0f}" for x in tau)
