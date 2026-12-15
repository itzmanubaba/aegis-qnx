"""Plant-side brain client (contract §5.8): `from brain.serve.client import BrainClient`.

    c = BrainClient(ports, keys, plant_session)          # keys: {"obs": k5, "policy_u": k6}; never "policy" (k2)
    c.send_obs(twin, obs, seq, t_plant_ns)               # to the active AND the standby port (non-blocking)
    recs = c.poll()                                      # non-blocking; outer k6 MAC verified; newest-only
    r = c.fresh("P", deadline_s=0.025)                   # newest P record if its OBS was sent <= deadline ago

* Protected (P) records are signed with k2, which plantd never holds: the client cannot check them and returns the
  112 bytes untouched for embedding in PLANT_STATE (QNX verifies k2).  Unprotected (U) records are verified with
  k6 here and are the only ones whose `tau_ai` the plant may apply (to the U twin, saturated by the drive).
* Round trip: `rtt_us` uses the kernel receive timestamp (SO_TIMESTAMPNS), so it does not include how late the
  caller polls.  Clock: CLOCK_REALTIME on both ends of the same host.
* Deadline handling: every OBS send time is remembered per (twin, seq); a record's age is measured from the send
  time of the observation it answers (plant monotonic clock), so a late reply to an old observation is old, not
  fresh.  `fresh()` returns None when nothing answers an OBS sent within the deadline and counts a miss.  There is
  no fallback torque in here: what to do without a fresh record is the plant's/QNX's decision (contract §3.9: an
  absent record makes QNX trip WATCHDOG; the U twin keeps the drive's own behaviour).
"""
from __future__ import annotations

import socket
import struct
import time
from collections import OrderedDict
from dataclasses import dataclass

from . import wire
from .hist import LatencyHist

DRAIN_MAX = 64
SEND_MEMORY = 4096
SO_TIMESTAMPNS = getattr(socket, "SO_TIMESTAMPNS", 35)   # Linux: kernel receive timestamp (CLOCK_REALTIME)


@dataclass
class PolicyRecord:
    twin: str                 # "P" | "U"
    raw: bytes                # 112-byte record, embed verbatim (P) / already verified (U)
    rec: wire.Record          # parsed fields (P: inner MAC NOT verified here; plantd has no k2)
    t_recv_ns: int            # time.monotonic_ns() at receive
    t_obs_sent_ns: int | None  # time.monotonic_ns() when the answered OBS was sent (None if unknown)
    src_port: int
    rtt_us: float | None = None   # kernel RX timestamp (SO_TIMESTAMPNS) - wall time just before sendto of the OBS

    @property
    def tau_ai(self):
        return self.rec.tau_ai


class BrainClient:
    def __init__(self, ports, keys: dict, plant_session: int, *, host: str = "127.0.0.1",
                 n_joints: int | None = None, robot_id: int | None = None):
        if "policy" in keys:
            raise ValueError("plantd must never hold policy.key (k2); pass only obs (k5) and policy_u (k6)")
        if not plant_session:
            raise ValueError("plant_session must be non-zero")
        self.k_obs = keys["obs"]
        self.k_u = keys["policy_u"]
        self.dests = [(host, int(p)) for p in ports]
        self.plant_session = plant_session
        self.n_joints = n_joints
        self.robot_id = robot_id
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((host, 0))
        self.sock.setblocking(False)
        self.sock.setsockopt(socket.SOL_SOCKET, SO_TIMESTAMPNS, 1)
        self.sent: OrderedDict = OrderedDict()   # (twin, seq) -> (t_send monotonic ns, t_send wall ns)
        self.newest: dict[str, PolicyRecord] = {}
        self.last_by_session: dict[tuple[str, int], int] = {}
        self.rejects: dict[str, int] = {}
        self.rx = 0
        self.tx = 0
        self.deadline_misses = 0
        self.rtt = {"P": LatencyHist(), "U": LatencyHist()}
        self.sessions_seen: list[int] = []

    def _rej(self, cause: str) -> None:
        self.rejects[cause] = self.rejects.get(cause, 0) + 1

    def close(self) -> None:
        self.sock.close()

    # ------------------------------------------------------------------ send
    def send_obs(self, twin: str, obs, seq: int, t_plant_ns: int, *, plant_step: int = 0, qnx_state: int = 0) -> int:
        """Seal and send one OBS to every worker port.  Returns the number of datagrams handed to the kernel."""
        if twin not in ("P", "U"):
            raise ValueError("twin must be 'P' or 'U'")
        obs = list(obs)
        n = self.n_joints or (len(obs) - 12) // 4
        rid = self.robot_id or (wire.ROBOT_IDS["gen3"] if n == 7 else wire.ROBOT_IDS["planar2"] if n == 2 else 0)
        frame = wire.pack_obs(self.k_obs, n_joints=n, robot_id=rid, session_id=self.plant_session, seq=seq,
                              twin=twin, t_plant_ns=t_plant_ns, plant_step=plant_step, obs=obs, qnx_state=qnx_state)
        self.sent[(twin, seq)] = (time.monotonic_ns(), time.time_ns())
        while len(self.sent) > SEND_MEMORY:
            self.sent.popitem(last=False)
        k = 0
        for d in self.dests:
            try:
                self.sock.sendto(frame, d)
                k += 1
            except (BlockingIOError, ConnectionRefusedError, OSError):
                self._rej("send_error")
        self.tx += 1
        return k

    # ------------------------------------------------------------------ receive
    def poll(self) -> list[PolicyRecord]:
        out = []
        for _ in range(DRAIN_MAX):
            try:
                data, anc, _fl, addr = self.sock.recvmsg(2048, socket.CMSG_SPACE(16))
            except (BlockingIOError, InterruptedError):
                break
            except ConnectionRefusedError:   # ICMP from a port with no worker (e.g. respawn in progress)
                continue
            t = time.monotonic_ns()
            t_kern = None
            for lvl, typ, cd in anc:
                if lvl == socket.SOL_SOCKET and typ == SO_TIMESTAMPNS and len(cd) >= 16:
                    sec, nsec = struct.unpack("qq", cd[:16])
                    t_kern = sec * 1_000_000_000 + nsec
            try:
                hdr, raw = wire.unpack_reply(self.k_u, data)
                rec = wire.unpack_record(raw, self.k_u if raw[:4] == wire.REC_MAGIC_U.to_bytes(4, "little") else None)
            except wire.WireError as e:
                self._rej(e.cause)
                continue
            if hdr.session_id != rec.policy_session or hdr.seq != rec.policy_seq:
                self._rej("header_mismatch")
                continue
            if rec.plant_session != self.plant_session:
                self._rej("plant_session")
                continue
            if self.n_joints and rec.n_joints != self.n_joints:
                self._rej("njoints")
                continue
            twin = rec.twin
            key = (twin, rec.policy_session)
            if rec.policy_seq <= self.last_by_session.get(key, 0):
                self._rej("replay")
                continue
            cur = self.newest.get(twin)
            if cur is not None and rec.obs_seq < cur.rec.obs_seq:
                self._rej("older_than_newest")
                continue
            self.last_by_session[key] = rec.policy_seq
            if rec.policy_session not in self.sessions_seen:
                self.sessions_seen.append(rec.policy_session)
            snt = self.sent.get((twin, rec.obs_seq))
            rtt = (t_kern - snt[1]) / 1000.0 if (snt and t_kern) else None
            pr = PolicyRecord(twin, raw, rec, t, snt[0] if snt else None, addr[1], rtt)
            if rtt is not None:
                self.rtt[twin].add(rtt)
            self.newest[twin] = pr
            self.rx += 1
            out.append(pr)
        return out

    def latest(self, twin: str) -> PolicyRecord | None:
        return self.newest.get(twin)

    def fresh(self, twin: str, deadline_s: float = 0.025, now_ns: int | None = None) -> PolicyRecord | None:
        """Newest record of `twin` whose observation was sent at most `deadline_s` ago, else None (miss counted)."""
        r = self.newest.get(twin)
        now = time.monotonic_ns() if now_ns is None else now_ns
        if r is None or r.t_obs_sent_ns is None or now - r.t_obs_sent_ns > deadline_s * 1e9:
            self.deadline_misses += 1
            return None
        return r

    def stats(self) -> dict:
        d = {"tx": self.tx, "rx": self.rx, "rejects": dict(self.rejects), "deadline_misses": self.deadline_misses,
             "policy_sessions_seen": [f"{s:016x}" for s in self.sessions_seen]}
        for tw, h in self.rtt.items():
            s = h.summary()
            s.pop("hist", None)
            d[f"rtt_{tw}"] = s
        return d


def ctl_request(ctl_path: str, req: dict, timeout: float = 5.0) -> dict:
    """Send one JSON request to a run dir ctl socket (brain.ctl) and wait for the reply."""
    import json  # noqa: PLC0415
    import os  # noqa: PLC0415
    import tempfile  # noqa: PLC0415
    d = tempfile.mkdtemp(prefix="brainctl_")
    me = os.path.join(d, "c.sock")
    s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        s.bind(me)
        s.settimeout(timeout)
        req = dict(req)
        req.setdefault("req_id", os.urandom(4).hex())
        s.sendto(json.dumps(req).encode(), ctl_path)
        while True:
            raw = s.recv(1 << 20)
            r = json.loads(raw)
            if r.get("req_id") == req["req_id"]:
                return r
    finally:
        s.close()
        os.unlink(me)
        os.rmdir(d)
