"""brain-serve acceptance, CPU-only expert path (contract §9 brain-serve "Accept").

Real processes: supervisor + 2 workers, real UDP on ephemeral loopback ports, real SIGSTOP / SIGKILL.
Run under `flock /tmp/aegis-net.lock` (binds ports).  world.robot is a TEST DOUBLE (see test_brain_serve_rig).
"""
import math
import time

import numpy as np
import pytest

from brain.serve import wire
from test_brain_serve_rig import N, Rig, drive

pytestmark = pytest.mark.slow


@pytest.fixture(scope="module")
def rig(tmp_path_factory):
    r = Rig(tmp_path_factory.mktemp("bs_cpu"))
    r.start()
    yield r
    r.stop()


def _verify(rig, recs):
    for r in recs:
        key = rig.keys["policy"] if r.twin == "P" else rig.keys["policy_u"]
        rr = wire.unpack_record(r.raw, key)      # raises on a bad inner MAC
        assert rr.policy_seq == r.rec.policy_seq
    return recs


def test_obs_to_signed_record_seq_monotonic_warming(rig):
    c = rig.client()
    recs, _, _ = drive(c, 2.0)
    _verify(rig, recs)
    p = [r for r in recs if r.twin == "P"]
    u = [r for r in recs if r.twin == "U"]
    assert len(p) > 150 and len(u) > 150, c.stats()
    sessions = {r.rec.policy_session for r in recs}
    assert len(sessions) == 1, "only the active worker may reply"
    seqs = [r.rec.policy_seq for r in recs]
    assert all(b > a for a, b in zip(seqs, seqs[1:])), "policy_seq strictly increasing"
    assert all(r.rec.plant_session == c.plant_session for r in recs)
    assert all(r.rec.obs_seq <= 300 for r in recs)
    first = sorted(recs, key=lambda r: r.rec.policy_seq)
    assert first[0].rec.policy_seq == 1
    warm = [bool(r.rec.rflags & wire.RF_WARMING) for r in first]
    assert all(warm[:20]) and not any(warm[20:]), "WARMING exactly on the first 20 records"
    assert all(r.rec.rflags & wire.RF_SCRIPTED and r.rec.rflags & wire.RF_VALID for r in recs)
    assert all(not r.rec.rflags & wire.RF_FAULT for r in recs)
    assert all(math.isfinite(x) for r in recs for x in r.rec.tau_ai)
    st = rig.stats()
    assert st["ok"] and st["n"] > 0 and st["p50_us"] > 0 and st["p99_us"] >= st["p50_us"]
    assert st["max_us"] >= st["p99_us"] and st["scripted"] is True
    assert st["label"] == "SCRIPTED REFERENCE POLICY (hand-written)"
    assert c.stats()["rtt_P"]["n"] > 100
    print("expert latency", {k: st[k] for k in ("n", "p50_us", "p99_us", "max_us")}, "client", c.stats())
    c.close()


def test_expert_tau_matches_computed_torque(rig):
    """Recompute the expert law from the double's kinematics: the served tau must match it (float32 wire)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("robot_double", rig.pp / "world" / "robot" / "__init__.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    kin = m.Kin(m.load_robot("planar2"))
    c = rig.client(plant_session=0x1234)
    from test_brain_serve_rig import obs_vec
    o = obs_vec(0.7)
    c.send_obs("P", o, 1, 0)
    time.sleep(0.2)
    r = c.poll()[0]
    oo = np.asarray(o, dtype=np.float32).astype(np.float64)
    q, dq, qr, dqr = oo[0:2], oo[2:4], oo[4:6], oo[6:8]
    exp = kin.bias(q, dq) + kin.mass(q) @ (100 * (qr - q) + 20 * (dqr - dq))
    exp = np.clip(exp, [-18, -14], [18, 14])
    assert np.allclose(r.rec.tau_ai, exp, atol=1e-4)
    c.close()


def test_policy_freeze_is_a_real_sigstop(rig):
    c = rig.client(plant_session=0xF2EE)
    pid = rig.stats()["active_pid"]
    ack = {}

    def tick(seq):
        if seq == 50:
            ack.update(rig.ctl("inject", name="policy_freeze", params={"duration_s": 0.5}))
            with open(f"/proc/{pid}/stat") as f:
                ack["proc_state"] = f.read().split()[2]
    recs, _, _ = drive(c, 2.0, on_tick=tick)
    assert ack["ok"] and ack["applied"] == {"duration_s": 0.5} and ack["pid"] == pid
    assert ack["proc_state"] == "T", "worker must be stopped (SIGSTOP), not merely flagged"
    t = sorted(r.t_recv_ns for r in recs if r.twin == "P")
    gaps = np.diff(t) / 1e9
    assert gaps.max() >= 0.45, gaps.max()
    assert gaps.max() < 1.0
    assert len({r.rec.policy_session for r in recs}) == 1, "SIGCONT resumes the same worker"
    time.sleep(0.2)
    ev = [e for e in rig.events() if e["kind"] in ("fault_start", "fault_end") and
          e["detail"].get("name") == "policy_freeze"]
    assert [e["kind"] for e in ev][-2:] == ["fault_start", "fault_end"]
    print("freeze: max record gap %.3f s" % gaps.max())
    c.close()


def test_policy_nan_signed_not_masked(rig):
    c = rig.client(plant_session=0xBADF00D)
    seen = {}

    def tick(seq):
        if seq == 30:
            seen.update(rig.ctl("inject", name="policy_nan", params={"duration_s": 0.3}))
    recs, _, _ = drive(c, 1.2, on_tick=tick)
    assert seen["ok"]
    _verify(rig, recs)                       # NaN records still carry valid k2/k6 MACs
    nan = [r for r in recs if all(x != x for x in r.rec.tau_ai)]
    fin = [r for r in recs if all(math.isfinite(x) for x in r.rec.tau_ai)]
    assert len(nan) >= 40 and len(fin) >= 40
    assert all(r.rec.rflags & wire.RF_FAULT for r in nan)
    assert any(r.rec.policy_seq > max(n.rec.policy_seq for n in nan) for r in fin), "fault ends"
    c.close()


def test_rogue_torque_toward_limit(rig):
    c = rig.client(plant_session=0x2066E)
    a = {}

    def tick(seq):
        if seq == 10:
            a.update(rig.ctl("inject", name="rogue_torque",
                             params={"duration_s": 0.3, "direction": "toward_limit", "frac": 0.5}))
    recs, _, _ = drive(c, 0.8, on_tick=tick)
    assert a["ok"] and a["applied"]["frac"] == 0.5
    rog = [r for r in recs if r.rec.rflags & wire.RF_FAULT]
    assert len(rog) > 20
    for r in rog:
        assert sorted(abs(x) for x in r.rec.tau_ai) == pytest.approx(sorted([9.0, 7.0]))
    c.close()


def test_rogue_into_patient_and_face_use_jacobian(rig):
    c = rig.client(plant_session=0x3066E)
    for d in ("into_patient", "toward_face"):
        r = rig.ctl("inject", name="rogue_torque", params={"duration_s": 0.2, "direction": d})
        assert r["ok"], r
        recs, _, _ = drive(c, 0.15, seq0=int(time.monotonic() * 1000))
        rog = [x for x in recs if x.rec.rflags & wire.RF_FAULT]
        assert rog and all(abs(abs(v) - m) < 1e-4 or v == 0 for x in rog for v, m in zip(x.rec.tau_ai, (18, 14)))
        time.sleep(0.25)
    c.close()


@pytest.mark.parametrize("name,params,needle", [
    ("policy_freeze", {"duration_s": 50}, "422"),
    ("policy_nan", {"duration_s": float("inf")}, "422"),
    ("gpu_contention", {"procs": 99}, "422"),
    ("rogue_torque", {"direction": "up"}, "422"),
    ("nonexistent", {}, "422"),
    ("cuda_crash", {}, "needs a CUDA worker"),
    ("adv_obs", {}, "differentiable"),
    ("weight_corrupt", {}, "weights"),
    ("gpu_contention", {}, "needs --device cuda"),
])
def test_inject_rejections(rig, name, params, needle):
    import json
    params = json.loads(json.dumps(params).replace("Infinity", "1e999"))
    r = rig.ctl("inject", name=name, params=params)
    assert r["ok"] is False and needle in r["error"], r


def test_worker_rejects_bad_obs_and_client_rejects_spoof(rig):
    import os
    import socket
    c = rig.client(plant_session=0xABC)
    ports = rig.ports()
    bad = wire.pack_obs(os.urandom(32), n_joints=N, robot_id=1, session_id=0xABC, seq=5, twin="P",
                        t_plant_ns=0, plant_step=0, obs=[0.0] * 20)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    for p in ports:
        s.sendto(bad, ("127.0.0.1", p))
        s.sendto(b"\x00" * 7, ("127.0.0.1", p))
    # a forged reply (wrong k6) straight to the client's socket
    rec = wire.pack_record(rig.keys["policy"], twin="P", n_joints=N, rflags=1, policy_session=9, policy_seq=1,
                           plant_session=0xABC, obs_seq=1, t_obs_plant_ns=0, model_hash32=0, infer_us=1,
                           tau_ai=[99, 99], ood_score=0)
    forged = wire.pack_reply(os.urandom(32), record=rec, n_joints=N, robot_id=1, policy_session=9, policy_seq=1)
    s.sendto(forged, c.sock.getsockname())
    time.sleep(0.4)
    assert c.poll() == [] and c.rejects.get("mac") == 1
    w = rig.stats()["workers"]
    assert all(x["rejects"].get("mac", 0) >= 1 and x["rejects"].get("len", 0) >= 1 for x in w), w
    with pytest.raises(ValueError, match="policy.key"):
        from brain.serve.client import BrainClient
        BrainClient([1], rig.keys, 1)
    s.close()
    c.close()


def test_replayed_obs_not_answered(rig):
    c = rig.client(plant_session=0x7777)
    c.send_obs("P", [0.0] * 20, 10, 0)
    time.sleep(0.1)
    assert len(c.poll()) == 1
    c.send_obs("P", [0.0] * 20, 10, 0)     # same seq again
    c.send_obs("P", [0.0] * 20, 9, 0)      # older
    time.sleep(0.1)
    assert c.poll() == []
    c.close()


def test_kill9_promotes_hot_standby_and_respawns(tmp_path):
    rig = Rig(tmp_path)
    try:
        rig.start()
        c = rig.client(plant_session=0x111)
        st0 = rig.stats()
        a0, s0 = st0["active_pid"], st0["standby_pid"]
        res = {}

        def tick(seq):
            if seq == 100:
                res.update(rig.ctl("inject", name="policy_kill", params={}))
        recs, _, ticks = drive(c, 3.0, on_tick=tick)
        _verify(rig, recs)
        assert res["ok"] and res["pid"] == a0
        sess = []
        for r in sorted(recs, key=lambda r: r.t_recv_ns):
            if not sess or sess[-1] != r.rec.policy_session:
                sess.append(r.rec.policy_session)
        assert len(sess) == 2, "old active session then the promoted standby's session"
        new = [r for r in recs if r.rec.policy_session == sess[1]]
        assert not new[0].rec.rflags & wire.RF_WARMING, "a hot standby is already past WARMING"
        old_last = max(r.t_recv_ns for r in recs if r.rec.policy_session == sess[0])
        new_first = min(r.t_recv_ns for r in new)
        gap_ms = (new_first - old_last) / 1e6
        st = rig.stats()
        assert st["active_pid"] == s0
        sw = st["switches"][-1]
        assert sw["dead_pid"] == a0 and sw["new_active_pid"] == s0 and sw["cold_respawn"] is False
        assert sw["first_reply_ms"] is not None and sw["kill_to_first_reply_ms"] is not None
        rig.wait_ready(2, 60)
        st2 = rig.stats()
        assert st2["standby_pid"] not in (None, a0, s0)
        ev = [e["kind"] for e in rig.events()]
        assert "brain_switch" in ev and "policy_crash" in ev
        print(f"kill-9 switch: {sw}; client-observed record gap {gap_ms:.2f} ms (at 100 Hz OBS)")
        c.close()
    finally:
        rig.stop()


def test_standby_off_cold_respawn_is_measured(tmp_path):
    rig = Rig(tmp_path, standby="off")
    try:
        rig.start(n_ready=1)
        st = rig.stats()
        assert st["standby_pid"] is None
        r = rig.ctl("inject", name="policy_kill", params={})
        assert r["ok"]
        t_end = time.monotonic() + 60
        while rig.stats()["active_pid"] in (None, st["active_pid"]) and time.monotonic() < t_end:
            time.sleep(0.05)
        t_end = time.monotonic() + 30
        c = rig.client(plant_session=0x222)
        sw = None
        while time.monotonic() < t_end and sw is None:
            drive(c, 0.2)
            s = rig.stats()
            sw = s["switches"][-1] if s["switches"] else None
        assert sw and sw["cold_respawn"] is True and sw["first_reply_ms"] > sw["promote_ms"]
        print("cold respawn switch:", sw)
        c.close()
    finally:
        rig.stop()
