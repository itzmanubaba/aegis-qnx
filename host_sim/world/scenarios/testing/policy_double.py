"""
# TEST DOUBLE (contract §10.3)

A protocol-v2 policy server for scenarios' own tests (brain-serve's supervisor is the real one). It answers
each OBS (k5) with a POLICY_REPLY (outer k6) carrying a P record signed with k2 or a U record signed with k6,
computed by the SCRIPTED REFERENCE POLICY (world.scenarios.expert). rflags always has SCRIPTED set.

    python -m world.scenarios.testing.policy_double --port 5602 --key-dir DIR --robot gen3
        [--rogue-at S --rogue-s D --rogue-dir into_patient]
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import os
import signal
import socket
import time

import numpy as np

from .. import wire as W
from ..expert import ScriptedPolicy


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--key-dir", required=True)
    ap.add_argument("--robot", default="gen3")
    ap.add_argument("--providers", default="world.scenarios.testing.doubles:providers")
    ap.add_argument("--rogue-at", type=float, default=None, help="plant time (s) at which rogue torque starts")
    ap.add_argument("--rogue-s", type=float, default=3.0)
    ap.add_argument("--rogue-dir", default="into_patient")
    a = ap.parse_args(argv)
    keys = W.load_keys(a.key_dir, ("obs", "policy", "policy_u"))
    mod, fn = a.providers.split(":")
    prov = getattr(importlib.import_module(mod), fn)()
    spec = prov.robot.load_robot(a.robot)
    kin = prov.robot.Kin(spec)
    n = spec.n
    rid = W.ROBOT_IDS[a.robot]
    head_b = kin.world_to_base([-0.78, 0.0, 0.82])
    pols = {"P": ScriptedPolicy(kin, head_b), "U": ScriptedPolicy(kin, head_b)}
    model_hash32 = int.from_bytes(hashlib.sha256(b"scripted-expert").digest()[:4], "little")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", a.port))
    sock.settimeout(0.05)
    session = int.from_bytes(os.urandom(8), "little")
    seq = 0
    stop = [False]
    signal.signal(signal.SIGTERM, lambda *_: stop.__setitem__(0, True))
    rogue_armed = a.rogue_at is not None
    while not stop[0]:
        try:
            data, src = sock.recvfrom(2048)
        except socket.timeout:
            continue
        try:
            h = W.open_frame(W.MSG_OBS, keys["obs"], data, n_joints=n, robot_id=rid)
        except W.WireError:
            continue
        _h, t_ns, step, dim, qstate, obs = W.unpack_obs(data)
        t = t_ns / 1e9
        if rogue_armed and t >= a.rogue_at:
            for p in pols.values():
                p.set_rogue(t, a.rogue_s, a.rogue_dir)
            rogue_armed = False
        twin = "U" if h.flags & W.OBS_TWIN_U else "P"
        pol = pols[twin]
        t0 = time.perf_counter_ns()
        tau = pol(np.array(obs, dtype=np.float32), t)
        infer_us = (time.perf_counter_ns() - t0) // 1000
        seq += 1
        rflags = W.RF_VALID | W.RF_SCRIPTED | (W.RF_FAULT if pol.rogue_active(t) else 0)
        key = keys["policy"] if twin == "P" else keys["policy_u"]
        rec = W.pack_record(key, twin=twin, n_joints=n, rflags=rflags, policy_session=session, policy_seq=seq,
                            plant_session=h.session_id, obs_seq=h.seq, t_obs_plant_ns=t_ns,
                            model_hash32=model_hash32, infer_us=int(infer_us), tau_ai=tau)
        out = W.pack_policy_reply(keys["policy_u"], n_joints=n, robot_id=rid, policy_session=session,
                                  policy_seq=seq, record=rec)
        try:
            sock.sendto(out, src)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
