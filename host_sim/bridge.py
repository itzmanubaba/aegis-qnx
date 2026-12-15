"""
PlantBridge: the 500 Hz Linux-host physics loop.

Every 2 ms it
  1. runs the untrusted AI policy for BOTH arms (same policy, same faults),
  2. sends the protected arm's state + AI torque to the QNX target (UDP :5555),
  3. applies the latest CRC-valid safe torque from QNX to the protected arm,
     and the raw AI torque to the unprotected baseline arm,
  4. integrates both arms and accounts safety invariants.

If no valid QNX command arrives for DRIVE_TIMEOUT_S the simulated drive applies
its own local brake (like a real servo drive's command-timeout reaction) and the
`drive_fallback_ticks` counter records it -- the E2E verifier asserts it stays 0,
i.e. QNX (primary or shadow) was always in control.
"""
from __future__ import annotations

import collections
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


class PlantBridge:
    def __init__(self, host: str = "127.0.0.1", port: int = proto.CTRL_PORT, backend: str = "mujoco",
                 drive_timeout_s: float = DRIVE_TIMEOUT_S) -> None:
        self.addr = (host, port)
        self.drive_timeout_s = drive_timeout_s
        self.backend = backend
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setblocking(False)
        self.lock = threading.RLock()
        self.events: collections.deque = collections.deque(maxlen=300)
        self.event_id = 0
        self._thread: threading.Thread | None = None
        self._running = False
        self.error: str | None = None
        self.reset()

    # ------------------------------------------------------------------ state
    def reset(self) -> None:
        with getattr(self, "lock", threading.RLock()):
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
            self.run_epoch = getattr(self, "run_epoch", -1) + 1
            # The sequence number belongs to the UDP link, not the simulation: rewinding it on a
            # re-home would make every fresh reply look older than one still in flight.
            self.seq = getattr(self, "seq", 0)
            self.sim_t = 0.0
            self.tau_ai = (0.0, 0.0)
            self.tau_raw = (0.0, 0.0)
            self.tau_apply = (0.0, 0.0)
            self.policy_valid = True
            self.fault_active = False
            self.reply: proto.CmdPacket | None = None
            self.reply_wall = 0.0
            self.corrupt_pending = 0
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
                "replies": 0,
                "corrupt_sent": 0,
                "states_seen": collections.Counter(),
                "roles_seen": collections.Counter(),
                "failover_transitions": 0,
                "handback_transitions": 0,
            }
            self.raw_arm.crashes = 0
            self._prev_state = None
            self._prev_role = None
            self._last_clamp_ev = -10.0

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
        self.add_event("host", "WARNING", f"FAULT: rogue AI torque spike +{proto_fmt(self.faults.rogue_tau)} Nm for {duration:.1f} s")

    def inject_freeze(self, duration: float = 0.25) -> None:
        with self.lock:
            self.faults.inject_freeze(self.sim_t, duration)
        self.add_event("host", "WARNING", f"FAULT: AI inference freeze for {int(duration * 1000)} ms")

    def inject_corrupt(self, count: int = 5) -> None:
        with self.lock:
            self.corrupt_pending += count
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
            elif delay < -0.1:          # fell far behind (host hiccup): resync, don't burst
                next_t = time.perf_counter()

    def _drain(self, now: float) -> None:
        while True:
            try:
                data = self.sock.recv(128)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:              # ICMP port unreachable during failover etc.
                continue
            pkt = proto.unpack_cmd(data)
            if pkt is None:
                continue
            if self.reply is None or pkt.seq >= self.reply.seq:
                self.reply = pkt
                self.reply_wall = now
                self.m["replies"] += 1

    def step(self) -> None:
        with self.lock:
            now = time.perf_counter()
            t = self.sim_t
            qa, ra = self.qnx_arm, self.raw_arm
            tau_q, valid_q, fault_q = self.pol_q.command(t, qa.q, qa.dq, self.faults, t)
            tau_r, _, _ = self.pol_r.command(t, ra.q, ra.dq, self.faults, t)
            flags = (proto.FLAG_POLICY_VALID if valid_q else 0) | (proto.FLAG_FAULT_INJECTED if fault_q else 0)
            self.seq += 1
            pkt = proto.pack_plant(self.seq, time.monotonic_ns(), qa.q, qa.dq, tau_q, flags)
            if self.corrupt_pending > 0:
                self.corrupt_pending -= 1
                self.m["corrupt_sent"] += 1
                bad = bytearray(pkt)
                bad[30] ^= 0x5A          # flip bits inside q[]: CRC32 must reject it
                pkt = bytes(bad)
            try:
                self.sock.sendto(pkt, self.addr)
            except OSError:
                pass
            self._drain(now)

            have = self.reply is not None and (now - self.reply_wall) <= self.drive_timeout_s
            if have:
                self.tau_apply = self.reply.tau_safe
            else:
                if self.reply is not None:
                    self.m["drive_fallback_ticks"] += 1
                self.tau_apply = (-P.KD_SAFE * qa.dq[0], -P.KD_SAFE * qa.dq[1])
            self.tau_ai, self.tau_raw = tau_q, tau_r
            self.policy_valid, self.fault_active = valid_q, fault_q

            qa.step(self.tau_apply, DT)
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
        if self.reply is None:
            return
        st, role = self.reply.state_name, self.reply.role_name
        m["states_seen"][st] += 1
        m["roles_seen"][role] += 1
        if role != self._prev_role:
            if self._prev_role == "PRIMARY" and role == "SHADOW":
                m["failover_transitions"] += 1
                self.add_event("qnx", "CRITICAL", "N+1 FAILOVER: shadow_controller now driving the arm")
            elif self._prev_role == "SHADOW" and role == "PRIMARY":
                m["handback_transitions"] += 1
                self.add_event("qnx", "NOTICE", "Respawned safety_supervisor is PRIMARY again")
            self._prev_role = role
        if st != self._prev_state:
            if st == "CBF_CLAMPED":
                if self.sim_t - self._last_clamp_ev > 0.5:
                    self.add_event("qnx", "NOTICE", "CBF_CLAMPED: unsafe AI torque filtered")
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
            margins = list(r.cbf_margin) if r else [0.0, 0.0]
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
            m["qnx_min_limit_distance"] = round(m["qnx_min_limit_distance"], 4) if m["steps"] else None
            return m

    def events_since(self, last_id: int) -> list[dict]:
        with self.lock:
            return [e for e in self.events if e["id"] > last_id]


def proto_fmt(tau) -> str:
    return "/".join(f"{x:.0f}" for x in tau)
