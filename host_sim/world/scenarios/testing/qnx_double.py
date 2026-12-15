"""
# TEST DOUBLE (contract §10.3)

A protocol-v2 QNX replier for scenarios' own tests: it is NOT the QNX target and NOT the Linux mock built by
qnx-core. It implements the §3.9 receive rules for PLANT_STATE + the embedded policy record (k1/k2), pins the
first authenticated peer, keeps per-cause reject counters, runs the ShieldDouble law and answers each tick
with one SAFE_CMD (k3). Status (`aegis.status.v2` subset, labelled test-double) is written atomically to
--status-file every 100 ms.

    python -m world.scenarios.testing.qnx_double --port 5601 --key-dir DIR --robot gen3 --status-file F
        [--shield bypass] [--providers module:fn]
"""
from __future__ import annotations

import argparse
import collections
import importlib
import json
import math
import os
import signal
import socket
import struct
import time

import numpy as np

from .. import wire as W

WATCHDOG_S = 0.025
DRAIN = 64
TICK_S = 0.001          # 1 kHz like the real controller loop: one SAFE_CMD per tick that saw a new state


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--key-dir", required=True)
    ap.add_argument("--robot", default="gen3")
    ap.add_argument("--status-file", required=True)
    ap.add_argument("--shield", default="on", choices=("on", "clip", "bypass"),
                    help="on: ShieldDouble law (slow, ~ms per tick); clip: saturation + watchdog hold only, fast "
                         "enough for 500 Hz protocol tests; bypass: no shield (negative control)")
    ap.add_argument("--providers", default="world.scenarios.testing.doubles:providers")
    a = ap.parse_args(argv)
    keys = W.load_keys(a.key_dir, ("plant", "policy", "cmd"))
    mod, fn = a.providers.split(":")
    prov = getattr(importlib.import_module(mod), fn)()
    spec = prov.robot.load_robot(a.robot)
    kin = prov.robot.Kin(spec)
    n = spec.n
    rid = W.ROBOT_IDS[a.robot]
    tau_max = np.array(spec.params["tau_max"], float)
    from .shield_double import ShieldDouble
    shield = ShieldDouble(kin)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", a.port))
    sock.setblocking(False)                       # drain without blocking; the tick sleep paces the loop
    rej = collections.Counter()
    cnt = collections.Counter()
    peer = None
    plant_session = None
    last_valid_wall = 0.0
    last_seq = 0
    last_policy = (0, 0)
    last_policy_wall = -1.0
    ctrl_session = int.from_bytes(os.urandom(8), "little")
    out_seq = 0
    state = 0
    stop = [False]
    signal.signal(signal.SIGTERM, lambda *_: stop.__setitem__(0, True))
    next_status = 0.0
    latest = None
    cur_rec = None
    tick = 0
    pid = os.getpid()

    def write_status():
        st = {"schema": "aegis.status.v2", "target": "test-double", "robot": a.robot, "n": n,
              "state": W.STATE_NAMES.get(state, "INIT"), "role": "PRIMARY", "epoch": 1,
              "controller": {"primary_pid": pid, "tick_count": tick},
              "plant": {"session": f"{plant_session or 0:016x}", "peer": f"{peer[0]}:{peer[1]}" if peer else None,
                        "session_changes": cnt["session_changes"]},
              "counters": {"ticks": tick, "rx_ok": cnt["rx_ok"], "replies": cnt["replies"],
                           "watchdog_events": cnt["watchdog_events"], "clamp_events": cnt["clamp_events"]},
              "rejects": dict(rej), "shield": a.shield, "label": "TEST DOUBLE (contract §10.3) -- not QNX"}
        tmp = a.status_file + ".tmp"
        with open(tmp, "w") as f:
            json.dump(st, f)
        os.replace(tmp, a.status_file)

    t_next = time.perf_counter()
    while not stop[0]:
        now = time.perf_counter()
        # ---- drain
        for _ in range(DRAIN):
            try:
                data, src = sock.recvfrom(2048)
            except (BlockingIOError, InterruptedError):
                break
            try:
                h = W.open_frame(W.MSG_PLANT_STATE, keys["plant"], data, n_joints=n, robot_id=rid)
            except W.WireError as e:
                rej[e.reason] += 1
                continue
            if peer is None:
                peer, plant_session = src, h.session_id
            elif (src, h.session_id) != (peer, plant_session):
                if now - last_valid_wall < 0.5:
                    rej["peer" if src != peer else "session"] += 1
                    continue
                peer, plant_session, last_seq = src, h.session_id, 0
                cnt["session_changes"] += 1
            if h.seq <= last_seq:
                rej["replay"] += 1
                continue
            if last_seq and h.seq - last_seq > 100000:
                rej["seq_jump"] += 1
                continue
            msg = W.unpack_plant_state(data)
            vals = msg.q[:n] + msg.dq[:n]
            if not all(math.isfinite(x) for x in vals):
                rej["nonfinite"] += 1
                last_seq = h.seq
                latest = ("nonfinite", msg)
                continue
            last_seq = h.seq
            last_valid_wall = now
            cnt["rx_ok"] += 1
            latest = ("ok", msg)
            if msg.record is not None:
                r = W.unpack_record(msg.record)
                if r.rec_magic != W.REC_MAGIC_P:
                    rej["policy_wrong_twin"] += 1
                elif not W.verify_record(keys["policy"], msg.record):
                    rej["policy_mac"] += 1
                elif r.plant_session != plant_session:
                    rej["policy_session"] += 1
                elif not (r.obs_seq <= h.seq and h.seq - r.obs_seq <= 15):
                    rej["policy_stale"] += 1
                elif (r.policy_session, r.policy_seq) != last_policy:
                    if r.policy_session != last_policy[0] or r.policy_seq > last_policy[1]:
                        last_policy = (r.policy_session, r.policy_seq)
                        last_policy_wall = now
                        cur_rec = r
        # ---- one SAFE_CMD per tick
        if latest is not None and peer is not None:
            kind, msg = latest[0], latest[1]
            rec = cur_rec
            fresh = last_policy_wall > 0 and now - last_policy_wall <= WATCHDOG_S
            q, dq = np.array(msg.q[:n]), np.array(msg.dq[:n])
            tau_ai = np.array(rec.tau_ai[:n]) if rec is not None else np.zeros(n)
            spheres = [(np.array(s.c_b), s.r, np.array(s.v_b), s.human_id, s.kind) for s in msg.spheres]
            f_n = float(-np.array(msg.ft_force_b) @ np.array(msg.skin_normal_b)) if any(msg.skin_normal_b) else 0.0
            prev_state = state
            if a.shield == "bypass":
                tau, state, reasons = np.clip(np.nan_to_num(tau_ai), -tau_max, tau_max), 1, []
            elif a.shield == "clip":
                if kind != "ok":
                    tau, state, reasons = np.zeros(n), 6, ["STATE_NONFINITE"]
                elif not fresh or not np.all(np.isfinite(tau_ai)):
                    tau, state, reasons = kin.gravity(q) - 4.0 * dq, 3, ["POLICY_STALE"]
                else:
                    tau, state, reasons = np.clip(tau_ai, -tau_max, tau_max), 1, []
            else:
                tau, state, reasons = shield(q, dq, tau_ai, spheres, f_n,
                                             np.array(msg.skin_normal_b) if any(msg.skin_normal_b) else None,
                                             msg.sensor_ok if kind == "ok" else 0, policy_fresh=fresh)
            if state == 3 and prev_state != 3:
                cnt["watchdog_events"] += 1
            if state == 2 and prev_state != 2:
                cnt["clamp_events"] += 1
            tau = np.nan_to_num(np.asarray(tau, float))
            rbits = 0
            for r_ in reasons:
                if r_ in W.REASON_BITS:
                    rbits |= 1 << W.REASON_BITS.index(r_)
            out_seq += 1
            tick += 1
            fr = W.pack_safe_cmd(keys["cmd"], n_joints=n, robot_id=rid, epoch=1, session_id=ctrl_session, seq=out_seq,
                                 ack_plant_seq=msg.hdr.seq, t_plant_ns_echo=msg.t_plant_ns,
                                 policy_seq_applied=rec.policy_seq if rec is not None else 0, tick=tick,
                                 tau_safe=tau, tau_ai_seen=np.nan_to_num(tau_ai), h_joint=[1.0] * n, speed_scale=1.0,
                                 h_min_staff_m=99.0, h_min_head_m=99.0, force_limit_n=20.0, task_residual=0.0,
                                 reasons=rbits, clamp=[0] * n, state=state, role=1,
                                 stop_cat=2 if state in (3, 7, 9, 10) else 0,
                                 out_flags=0, controller_pid=pid)
            try:
                sock.sendto(fr, peer)
                cnt["replies"] += 1
            except OSError:
                rej["send_oserror"] += 1
            latest = None        # one SAFE_CMD per accepted state
        if now >= next_status:
            write_status()
            next_status = now + 0.1
        t_next += TICK_S
        d = t_next - time.perf_counter()
        if d > 0:
            time.sleep(d)
        elif d < -0.01:
            t_next = time.perf_counter()
    write_status()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
