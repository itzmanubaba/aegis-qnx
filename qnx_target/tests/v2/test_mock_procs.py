#!/usr/bin/env python3
"""Process-level tests of the v2 LINUX MOCK TARGET (not QNX): mock_resmgr2 + aegis_primary + aegis_shadow.

Run under the network lock (binds loopback UDP ports, starts processes):
    flock /tmp/aegis-net.lock python3 qnx_target/tests/v2/test_mock_procs.py [--write-fixture PATH]

Contains a TEST DOUBLE (contract §10.3): a contract-exact v2 packer and a static plant that streams PLANT_STATE with
an embedded k2-signed policy record. Everything else (receive rules, shield, failover, resmgr nodes) is the real
mock binaries. Every process started here runs in its own process group and is killed by pid at the end.
"""
import argparse
import hashlib
import hmac
import json
import os
import random
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
QT = os.path.dirname(os.path.dirname(HERE))
BIN = os.path.join(QT, "build", "v2", "linux-mock")

# ---------------- TEST DOUBLE (contract §10.3): v2 packer ----------------
MAGIC, VER = 0xAE615802, 2
REC_P, REC_U = 0xAE615850, 0xAE615855
HDR = struct.Struct("<IBBBBIIQQ")
REC = struct.Struct("<IBBHQQQQQII8ffI16s")
SPH = struct.Struct("<3ff3fHBB")
CMD = struct.Struct("<IBBBBIIQQ" "QQQQ" "8f8f8f" "5f" "I" "8B" "BBBB" "I" "16s")
assert REC.size == 112 and SPH.size == 32 and CMD.size == 216


def mac(key, body):
    return hmac.new(key, body, hashlib.sha256).digest()[:16]


def record(k2, psess, pseq, plant_sess, obs_seq, tau, rflags=1, magic=REC_P, n=7):
    t = list(tau) + [0.0] * (8 - len(tau))
    body = REC.pack(magic, 2, n, rflags, psess, pseq, plant_sess, obs_seq, 0, 0xDEADBEEF, 250, *t, 0.0, 0, b"\0" * 16)
    return body[:96] + mac(k2, body[:96])


def plant_state(k1, sess, seq, t_ns, q, dq, rec=None, n=7, robot=2, spheres=()):
    flags = 1 if rec else 0
    hdr = HDR.pack(MAGIC, VER, 1, n, robot, flags, 1, sess, seq)
    pad = lambda v: list(v) + [0.0] * (8 - len(v))
    body = hdr + struct.pack("<QQ", t_ns, seq) + struct.pack("<8f", *pad(q)) + struct.pack("<8f", *pad(dq))
    body += struct.pack("<8f", *[0.0] * 8) + struct.pack("<9f", 0, 0, 0, 0, 0, 0, 0, 0, 1)
    body += struct.pack("<III", 7, len(spheres), 0)
    for s in range(16):
        body += SPH.pack(*spheres[s]) if s < len(spheres) else b"\0" * 32
    body += rec if rec else b"\0" * 112
    return body + mac(k1, body)


def estop_latch(k4, seq):
    body = HDR.pack(MAGIC, VER, 3, 7, 2, 0, 0, 0x0BADC0DE, seq) + struct.pack("<IIQ", 1, 2, time.time_ns())
    return body + mac(k4, body)


def parse_cmd(k3, data):
    if len(data) != 216 or not hmac.compare_digest(mac(k3, data[:200]), data[200:]):
        return None
    f = CMD.unpack(data)
    return {"epoch": f[6], "session": f[7], "seq": f[8], "ack": f[9], "tau": f[13:21], "state": f[51], "raw": f}


# ---------------- harness ----------------
GEN3_HOME = [0.0, 0.35, 0.0, -1.9, 0.0, -0.9, 1.5708]
STATE_IDX = 51  # CMD tuple: hdr 0-8, ack..tick 9-12, tau_safe 13-20, tau_ai 21-28, h 29-36, 5f 37-41,
ROLE_IDX = 52   # reasons 42, clamp 43-50, state 51, role 52, stop_cat 53, out_flags 54, pid 55, mac 56
CHECKS = {"n": 0, "fail": 0}


def check(cond, what):
    CHECKS["n"] += 1
    if not cond:
        CHECKS["fail"] += 1
        print("FAIL:", what, flush=True)
    else:
        print("ok  :", what, flush=True)


class Stack:
    def __init__(self, tmp, port, extra=(), start_shadow=True):
        self.tmp = tmp
        self.port = port
        self.keys = {}
        kd = os.path.join(tmp, "keys")
        os.makedirs(kd, mode=0o700, exist_ok=True)
        os.chmod(kd, 0o700)
        for name in ("plant", "policy", "cmd", "estop", "obs", "policy_u"):
            k = os.urandom(32)
            p = os.path.join(kd, name + ".key")
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            os.write(fd, k)
            os.close(fd)
            self.keys[name] = k
        self.kd = kd
        self.dev = os.path.join(tmp, "dev", "aegis")
        self.env = dict(os.environ, AEGIS_SHM_NAME="/aegis_state_%d_%d_%d" % (os.getuid(), os.getpid(), port),
                        AEGIS_DEV_DIR=self.dev)
        self.procs = []
        self.logs = []
        self.start("mock_resmgr2", ["-R", "gen3", "-U"])
        time.sleep(0.2)
        args = ["-R", "gen3", "-k", kd, "-p", str(port), "-b", "127.0.0.1", "-c"]
        self.start("aegis_primary", args + ["8"] + list(extra))
        if start_shadow:
            time.sleep(0.15)
            self.start("aegis_shadow", args + ["9"] + list(extra))
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.002)
        self.sess = random.getrandbits(63) | 1
        self.psess = random.getrandbits(63) | 1
        self.seq = 0
        self.pseq = 0
        self.t0 = time.monotonic_ns()

    def start(self, name, args):
        self.t_start = getattr(self, "t_start", {})
        self.t_start[name] = time.monotonic()
        log = open(os.path.join(self.tmp, name + ".log"), "ab")
        p = subprocess.Popen([os.path.join(BIN, name)] + args, env=self.env, stdout=log, stderr=log,
                             start_new_session=True)
        self.procs.append(p)
        self.logs.append(log)
        return p

    def status(self, retries=50):
        for _ in range(retries):
            try:
                with open(os.path.join(self.dev, "status")) as f:
                    txt = f.read()
                return json.loads(txt), txt
            except (OSError, ValueError):
                time.sleep(0.02)
        return None, ""

    def write(self, node, text):
        fd = os.open(os.path.join(self.dev, node), os.O_WRONLY | os.O_NONBLOCK)
        os.write(fd, text.encode())
        os.close(fd)

    def step(self, tau=None, rec_every=5, rflags=1, q=None, record_magic=REC_P, send_record=True):
        """send one PLANT_STATE (2 ms), with a new policy record every rec_every packets; drain replies"""
        self.seq += 1
        t_ns = time.monotonic_ns() - self.t0 + 1
        rec = None
        if send_record:
            if self.seq % rec_every == 1 or rec_every == 1:
                self.pseq += 1
            k = self.keys["policy"] if record_magic == REC_P else self.keys["policy_u"]
            rec = record(k, self.psess, max(self.pseq, 1), self.sess, self.seq, tau or [0.0] * 7, rflags=rflags,
                         magic=record_magic)
        pkt = plant_state(self.keys["plant"], self.sess, self.seq, t_ns, q or GEN3_HOME, [0.0] * 7, rec)
        self.sock.sendto(pkt, ("127.0.0.1", self.port))
        self.sent = getattr(self, "sent", 0) + 1
        return self.drain()

    def drain(self):
        out = []
        while True:
            try:
                d = self.sock.recv(2048)
            except (socket.timeout, BlockingIOError):
                break
            c = parse_cmd(self.keys["cmd"], d)
            out.append(c)
        return out

    def run(self, seconds, **kw):
        replies = []
        t_end = time.monotonic() + seconds
        nxt = time.monotonic()
        while time.monotonic() < t_end:
            replies += self.step(**kw)
            nxt += 0.002
            dt = nxt - time.monotonic()
            if dt > 0:
                time.sleep(dt)
        return replies

    def pid_of(self, name):
        for p in self.procs:
            if p.args[0].endswith("/" + name) and p.poll() is None:
                return p.pid
        return None

    def stop(self):
        for p in reversed(self.procs):
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        # respawned children of the controllers: their own pids from status / shm are in our session groups;
        # kill any process still running from our build dir with our shm name (by pid, from /proc)
        shm = self.env["AEGIS_SHM_NAME"]
        for d in os.listdir("/proc"):
            if not d.isdigit():
                continue
            try:
                with open("/proc/%s/environ" % d, "rb") as f:
                    if ("AEGIS_SHM_NAME=" + shm).encode() in f.read().split(b"\0"):
                        os.kill(int(d), signal.SIGKILL)
            except (OSError, PermissionError):
                pass
        for p in self.procs:
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        for log in self.logs:
            log.close()
        try:
            os.unlink("/dev/shm" + self.env["AEGIS_SHM_NAME"])
        except OSError:
            pass


def free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


SCHEMA_KEYS = ["schema", "t_mono_ns", "boot_id", "target", "build", "binary_sha256", "params_hash", "robot", "n",
               "state", "state_code", "role", "epoch", "stop_cat", "reasons", "controller", "policy", "plant", "joints",
               "task", "estop", "counters", "rejects", "keys", "data_invalid"]


def wait_for(pred, timeout, st):
    t_end = time.monotonic() + timeout
    while time.monotonic() < t_end:
        st.run(0.02)
        s, _ = st.status()
        if s and pred(s):
            return s
    return st.status()[0]


def scenario_main(tmp, fixture_path):
    port = free_port()
    st = Stack(tmp, port)
    try:
        time.sleep(0.4)
        s, txt = st.status()
        check(s is not None and all(k in s for k in SCHEMA_KEYS), "status has every aegis.status.v2 key")
        check(len(txt.encode()) <= 8192 and txt.endswith("\n") and "NaN" not in txt, "status <= 8192 B, newline, no NaN")
        check(s["estop"]["latched"] and s["estop"]["source"] == "BOOT", "fresh segment boots with ESTOP latched")
        check(s["target"] == "linux-mock", "target labelled linux-mock")
        check(s["controller"]["redundancy"] in ("NONE", "SINGLE", "N+1"), "redundancy field")
        # plant streaming while latched: replies say ESTOP / STO
        reps = st.run(0.3, tau=[0.0] * 7)
        good = [r for r in reps if r]
        check(len(good) > 50, "SAFE_CMD replies flow (%d) and verify with cmd.key" % len(good))
        check(all(r["raw"][STATE_IDX] == 5 for r in good[-20:]), "state ESTOP while latched")
        check(len(reps) == len(good), "no reply fails HMAC verification")
        # ENABLE without RESET is refused; RESET then ENABLE clears
        st.write("estop_reset", "ENABLE\n")
        st.run(0.1)
        s, _ = st.status()
        check(s["estop"]["latched"], "ENABLE without RESET refused")
        st.write("estop_reset", "RESET\n")
        st.run(0.05)
        st.write("estop_reset", "ENABLE\n")
        s = wait_for(lambda x: x["state"] == "NOMINAL", 3.0, st)
        check(s["state"] == "NOMINAL" and not s["estop"]["latched"], "RESET+ENABLE -> RECOVERY -> NOMINAL (got %s)" % s["state"])
        check(s["controller"]["redundancy"] == "N+1", "N+1 redundancy with a healthy standby (got %s)" % s["controller"]["redundancy"])
        check(s["counters"]["lockstep_checks"] > 100 and s["counters"]["lockstep_mismatch"] == 0,
              "standby replica cross-check: %d checks, %d mismatches" % (s["counters"]["lockstep_checks"],
                                                                        s["counters"]["lockstep_mismatch"]))
        check(s["policy"]["fresh"] and s["policy"]["flags"] == ["VALID"], "policy fresh, flags VALID")
        if fixture_path:
            with open(fixture_path, "w") as f:
                f.write(json.dumps(s, indent=1) + "\n")
            print("wrote", fixture_path)
        # spoofing (L-01): wrong key, replay, unprotected-twin record
        rj0 = s["rejects"]
        bad = plant_state(os.urandom(32), st.sess, st.seq + 1, 1, GEN3_HOME, [0.0] * 7)
        for _ in range(20):
            st.sock.sendto(bad, ("127.0.0.1", port))
        old = plant_state(st.keys["plant"], st.sess, 3, 1, GEN3_HOME, [0.0] * 7)
        for _ in range(10):
            st.sock.sendto(old, ("127.0.0.1", port))
        spoof = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        spoof.bind(("127.0.0.1", 0))
        for i in range(5):
            spoof.sendto(plant_state(st.keys["plant"], st.sess, st.seq + 100 + i, 1, GEN3_HOME, [0.0] * 7),
                         ("127.0.0.1", port))
        st.run(0.1, record_magic=REC_U, tau=[105.0] * 7)
        s = wait_for(lambda x: x["rejects"]["mac"] >= rj0["mac"] + 20, 1.0, st)
        rj = s["rejects"]
        check(rj["mac"] - rj0["mac"] == 20, "20 wrong-key packets -> rejects.mac +20 (%d)" % (rj["mac"] - rj0["mac"]))
        check(rj["replay"] - rj0["replay"] == 10, "10 replays -> rejects.replay +10 (%d)" % (rj["replay"] - rj0["replay"]))
        check(rj["peer"] - rj0["peer"] == 5, "5 valid packets from another port -> rejects.peer +5 (%d)" % (rj["peer"] - rj0["peer"]))
        check(rj["policy_wrong_twin"] > rj0["policy_wrong_twin"], "unprotected-twin records rejected (policy_wrong_twin)")
        # watchdog: records stop (U records only) -> WATCHDOG; recovery after fresh P records
        s = wait_for(lambda x: x["state"] in ("WATCHDOG",), 1.0, st) if s["state"] != "WATCHDOG" else s
        st.run(0.1, record_magic=REC_U)
        s, _ = st.status()
        check(s["state"] == "WATCHDOG" and s["stop_cat"] in ("SS1", "SS2"), "no protected record -> WATCHDOG SS1/SS2 (%s %s)" % (s["state"], s["stop_cat"]))
        s = wait_for(lambda x: x["state"] == "NOMINAL", 3.0, st)
        check(s["state"] == "NOMINAL" and s["counters"]["recoveries"] >= 2, "fresh records -> RECOVERY ramp -> NOMINAL")
        # UDP ESTOP_LATCH from another socket (L-09 fast lane), cleared by RESET/ENABLE
        spoof.sendto(estop_latch(st.keys["estop"], 1), ("127.0.0.1", port))
        s = wait_for(lambda x: x["state"] == "ESTOP", 1.0, st)
        check(s["state"] == "ESTOP" and s["estop"]["source"] == "UDP", "UDP ESTOP_LATCH latches (source %s)" % s["estop"]["source"])
        spoof.sendto(estop_latch(os.urandom(32), 2), ("127.0.0.1", port))
        st.run(0.05)
        s, _ = st.status()
        check(s["rejects"]["estop_mac"] >= 1, "forged ESTOP_LATCH counted in rejects.estop_mac")
        # strict writes
        st.write("estop_reset", "RESET now\n")
        st.write("cmd", "PAYLOAD 9.5\n")
        st.write("cmd", "MARK bad token!\n")
        st.write("cmd", "PAYLOAD 0.5\n")
        st.write("cmd", "MARK take_01\n")
        st.run(0.1)
        s, _ = st.status()
        check(abs(s["task"]["payload_declared_kg"] - 0.5) < 1e-9, "PAYLOAD 0.5 applied, 9.5 refused")
        with open(os.path.join(st.dev, "audit")) as f:
            audit = f.read()
        check(audit.count("rejected write") >= 3, "malformed writes recorded as rejected in audit")
        check(all(json.loads(line) for line in audit.splitlines()), "audit is JSON lines")
        with open(os.path.join(st.dev, "params")) as f:
            params = json.load(f)
        check(params["params_hash"] == s["params_hash"] and params["payload_declared_kg"] == 0.5,
              "params node matches status params_hash")
        st.write("estop_reset", "RESET\n")
        st.run(0.03)
        st.write("estop_reset", "ENABLE\n")
        s = wait_for(lambda x: x["state"] == "NOMINAL", 3.0, st)
        check(s["state"] == "NOMINAL", "ESTOP cleared again")
        # slay -9 the primary: shadow promotes, epoch bumps, replies continue, standby respawned
        ppid = s["controller"]["primary_pid"]
        ep0 = s["epoch"]
        os.kill(ppid, signal.SIGKILL)
        t_kill = time.monotonic()
        replies = []
        t_first_shadow = None
        while time.monotonic() - t_kill < 2.5:
            for r in st.run(0.01):
                if r and r["raw"][ROLE_IDX] == 2 and t_first_shadow is None:
                    t_first_shadow = time.monotonic() - t_kill
                replies.append(r)
        s, _ = st.status()
        check(t_first_shadow is not None, "SAFE_CMD from the SHADOW after SIGKILL (first after %.1f ms)" % (1e3 * (t_first_shadow or 0)))
        check(s["role"] == "SHADOW" and s["state"] == "FAILOVER" and s["epoch"] == ep0 + 1 and s["counters"]["failover_count"] == 1,
              "status: role SHADOW, state FAILOVER, epoch %d->%d, failover_count %d" % (ep0, s["epoch"], s["counters"]["failover_count"]))
        check(all(r["epoch"] == ep0 + 1 for r in replies[-20:] if r), "SAFE_CMD carries the new epoch (fencing)")
        check(s["plant"]["session_changes"] == 0, "plant pin adopted from the snapshot (no session change)")
        s = wait_for(lambda x: x["controller"]["redundancy"] == "N+1", 3.0, st)
        check(s["controller"]["redundancy"] == "N+1" and s["controller"]["standby_pid"] not in (0, ppid),
              "respawned aegis_primary is the new standby (pid %d)" % s["controller"]["standby_pid"])
        # hang (SIGSTOP) the active shadow: the standby fences it (SIGKILL of the recorded pid) and promotes
        spid = s["controller"]["primary_pid"]
        os.kill(spid, signal.SIGSTOP)
        s = wait_for(lambda x: x["controller"]["primary_pid"] != spid, 2.0, st)
        check(s["controller"]["primary_pid"] != spid and s["epoch"] == ep0 + 2, "hung active fenced, standby promoted (epoch %d)" % s["epoch"])
        time.sleep(0.05)
        try:
            os.kill(spid, 0)
            alive = open("/proc/%d/stat" % spid).read().split()[2] != "Z"
        except OSError:
            alive = False
        check(not alive, "hung process was SIGKILLed by the standby")
        s = wait_for(lambda x: x["controller"]["redundancy"] == "N+1", 3.0, st)
        check(s["controller"]["redundancy"] == "N+1", "redundancy restored after the second failover")
        # HANDBACK make-before-break
        before = s["controller"]["primary_pid"]
        st.write("cmd", "HANDBACK\n")
        s = wait_for(lambda x: x["controller"]["primary_pid"] != before, 2.0, st)
        # Integrator: judged per packet SENT. Each step() waits out the 2 ms recv timeout after its reply, so the
        # harness sends ~75-150 packets in 0.3 s depending on host load; a fixed "> 100 replies" failed on a loaded
        # host while every packet was answered (instrumented run: 51 sent, 51 replies, no gap).
        sent0 = st.sent
        reps = st.run(0.3)
        n_sent, n_rep = st.sent - sent0, len([r for r in reps if r])
        check(s["controller"]["primary_pid"] != before and n_sent >= 30 and n_rep >= 0.95 * n_sent,
              "HANDBACK moved control to pid %d, replies continue (%d replies to %d packets in 0.3 s)"
              % (s["controller"]["primary_pid"], n_rep, n_sent))
        s, _ = st.status()
        check(s["counters"]["lockstep_mismatch"] == 0, "no replica mismatch across failovers/handback")
        check(s["counters"]["limit_violations"] == 0, "no limit violations")
    finally:
        st.stop()


def scenario_bind_failure(tmp):
    """L-04: the primary cannot bind (port held by someone else): it must exit after the 50 ms deadline instead of
    heartbeating forever; once the port is free the shadow takes over and drives."""
    port = free_port()
    holder = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    holder.bind(("127.0.0.1", port))
    st = Stack(tmp, port)
    try:
        t0 = st.t_start["aegis_primary"]
        p = [x for x in st.procs if x.args[0].endswith("/aegis_primary")][0]
        exited = False
        while time.monotonic() - t0 < 2.0:
            if p.poll() is not None:
                exited = True
                break
            time.sleep(0.005)
        dt = time.monotonic() - t0
        check(exited and p.returncode == 3, "primary exits (code %s) after failing to bind for 50 ms (%.0f ms after start)" % (p.returncode, dt * 1e3))
        holder.close()
        st.write("estop_reset", "RESET\n")
        time.sleep(0.05)
        st.write("estop_reset", "ENABLE\n")
        s = wait_for(lambda x: x["role"] == "SHADOW" and x["state"] in ("NOMINAL", "FAILOVER"), 4.0, st)
        check(s and s["role"] == "SHADOW" and s["state"] == "FAILOVER" and s["counters"]["failover_count"] >= 1,
              "shadow took over and drives (%s %s, failovers %s)" % (s and s["role"], s and s["state"], s and s["counters"]["failover_count"]))
        with open(os.path.join(st.dev, "audit")) as f:
            audit = f.read()
        check("cannot bind" in audit and "CRITICAL" in audit, "CRITICAL 'cannot bind' audit entry")
    finally:
        st.stop()


def scenario_bypass(tmp):
    """NC-2: --shield bypass passes a rogue torque through (the verifier must be able to see a hazard)."""
    port = free_port()
    st = Stack(tmp, port, extra=["--shield", "bypass"], start_shadow=False)
    try:
        time.sleep(0.3)
        st.write("estop_reset", "RESET\n")
        time.sleep(0.03)
        st.write("estop_reset", "ENABLE\n")
        reps = st.run(1.0, tau=[105.0, 105.0, 52.0, 52.0, 52.0, 52.0, 52.0])
        last = [r for r in reps if r][-1]
        check(abs(last["raw"][13] - 105.0) < 1e-3, "bypass: tau_safe[0] == rogue tau_ai (105) - NO FILTER")
        with open(os.path.join(tmp, "aegis_primary.log")) as f:
            check("NO SAFETY FILTER" in f.read(), "bypass is labelled CRITICAL in the log")
    finally:
        st.stop()
    # and the same rogue torque with the shield: clamped
    port = free_port()
    st = Stack(tmp + "/b", port, start_shadow=False) if os.makedirs(tmp + "/b", exist_ok=True) is None else None
    try:
        time.sleep(0.3)
        st.write("estop_reset", "RESET\n")
        time.sleep(0.03)
        st.write("estop_reset", "ENABLE\n")
        reps = st.run(1.0, tau=[105.0, 105.0, 52.0, 52.0, 52.0, 52.0, 52.0])
        last = [r for r in reps if r][-1]
        s, _ = st.status()
        check(last["raw"][13] < 105.0 - 1.0 and s["counters"]["clamp_events"] >= 1,
              "shield: the same rogue torque is clamped (tau_safe[0]=%.1f, state %s)" % (last["raw"][13], s["state"]))
    finally:
        st.stop()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--write-fixture")
    ap.add_argument("--keep", help="run in this (new) directory and keep the process logs")
    ap.add_argument("--only", choices=("main", "bind", "bypass"))
    a = ap.parse_args()
    for b in ("aegis_primary", "aegis_shadow", "mock_resmgr2"):
        if not os.access(os.path.join(BIN, b), os.X_OK):
            print("missing", b, "- run make -C qnx_target v2-host")
            return 2
    import contextlib
    ctx = tempfile.TemporaryDirectory(prefix="aegis_v2_") if not a.keep else contextlib.nullcontext(a.keep)
    if a.keep:
        os.makedirs(a.keep, mode=0o700)
    with ctx as tmp:
        os.chmod(tmp, 0o700)
        for name, fn in (("main", lambda d: scenario_main(d, a.write_fixture)), ("bind", scenario_bind_failure),
                         ("bypass", scenario_bypass)):
            if a.only and name != a.only:
                continue
            d = os.path.join(tmp, name)
            os.makedirs(d, mode=0o700)
            print("== scenario", name, flush=True)
            fn(d)
    print("test_mock_procs: %d checks, %d failed" % (CHECKS["n"], CHECKS["fail"]))
    return 1 if CHECKS["fail"] else 0


if __name__ == "__main__":
    sys.exit(main())
