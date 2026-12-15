"""plantd's v2 codec (world.scenarios.wire) against the contract §3.10 golden vectors, byte for byte."""
import hashlib
import os
import stat

import pytest

from world.scenarios import wire as W

GOLDEN = {  # contract §3.10: (bytes, last-16 tag, sha256)
    "PLANT_STATE": (832, "2c4e7ac198c9380adfa75e4ef1b74478",
                    "86da2ee6afc19b1e7cdc5bf5576ab26c620f71204ea72087afb110c263be9a1c"),
    "SAFE_CMD": (216, "5ebf991183a7631f67c8dea8be06c6a5",
                 "58b5d8ca43de2663e5e71de5932acf6ace6402ae6d101c47d5dc064c5a2e6e4f"),
    "ESTOP_LATCH": (64, "9ba7b4ec7809f6e1ddf78bb26f297514",
                    "78baa8cf6ab7f5db2501c838e8ecb0acd6ddc0409c5e8b82a0592d65b27a2c7b"),
    "OBS": (260, "95b74860110e3aabd06fddc18aca662d",
            "904437a7c376cd5fad5af4238c6c6138d2a1e2d4ae0e1c0f3d06e53fcce5c94f"),
    "POLICY_REPLY": (160, "dc526b597eb1d7adbb43c450532e6abd",
                     "1471e755ca185d080822ecb782121e54408d874d871d7cc1e5a4bc86f100b533"),
    "POLICY_RECORD_P": (112, "c945399c5073ef5e119b779d5a43aafd",
                        "dce3617ff65b2aa6767da645b5387fad2208f79c858ffc4111896e6b633e495a"),
    "POLICY_RECORD_U": (112, "001daf549d5be649516ef40a8c6d4b9e",
                        "3c27238c802230d03ffb2c097a06ad6ac9f8f0e2ea71f38d688986073a7b414d"),
}
FP = {"plant": "72dbb733", "policy": "ca2a4fe7", "cmd": "4d8d274f", "estop": "82d86408", "obs": "00e98867",
      "policy_u": "ec071e0a"}


def K(i):
    return bytes((i * 32 + j) & 0xff for j in range(32))


KEYS = {n: K(i) for i, n in enumerate(W.KEY_NAMES, start=1)}
Q = [.1, -.2, .3, -.4, .5, -.6, .7]
DQ = [.01, .02, .03, .04, .05, .06, .07]
TAU = [1.5, -2.5, 3.5, -4.5, .5, -.25, .125]
S, PS = 0x0123456789ABCDEF, 0x1111222233334444


def _rec(twin, key, tau):
    return W.pack_record(key, twin=twin, n_joints=7, rflags=W.RF_VALID, policy_session=PS, policy_seq=7,
                         plant_session=S, obs_seq=40, t_obs_plant_ns=996_000_000, model_hash32=0xDEADBEEF,
                         infer_us=250, tau_ai=tau, ood_score=0.5)


def frames():
    rp = _rec("P", KEYS["policy"], TAU)
    ru = _rec("U", KEYS["policy_u"], [2 * x for x in TAU])
    ps = W.pack_plant_state(KEYS["plant"], n_joints=7, robot_id=2, flags=0, epoch=1, session_id=S, seq=42,
                            t_plant_ns=1_000_000_000, plant_step=1000, q=Q, dq=DQ, tau_applied=TAU,
                            ft_force_b=[0, 0, -8], ft_torque_b=[0, 0, 0], skin_normal_b=[0, 0, 1], sensor_ok=7,
                            spheres=[W.HSphere((0.5, -0.25, 0.3), 0.12, (-0.5, 0, 0), 1, 1)], record=rp)
    sc = W.pack_safe_cmd(KEYS["cmd"], n_joints=7, robot_id=2, epoch=1, session_id=0xA5A5A5A5A5A5A5A5, seq=99,
                         ack_plant_seq=42, t_plant_ns_echo=1_000_000_000, policy_seq_applied=7, tick=123456,
                         tau_safe=[x / 2 for x in TAU], tau_ai_seen=TAU, h_joint=[0.25] * 7, speed_scale=1.0,
                         h_min_staff_m=0.37, h_min_head_m=0.62, force_limit_n=20.0, task_residual=0.0,
                         reasons=0b1, clamp=[1, 0, 0, 0, 0, 0, 0], state=2, role=1, stop_cat=0, out_flags=0,
                         controller_pid=4242)
    es = W.pack_estop(KEYS["estop"], n_joints=7, robot_id=2, session_id=0x0BADC0DE, seq=1, reason=2,
                      t_wall_ns=1_700_000_000_000_000_000)
    obs = W.pack_obs(KEYS["obs"], n_joints=7, robot_id=2, twin_u=False, session_id=S, seq=42,
                     t_plant_ns=1_000_000_000, plant_step=1000, qnx_state=1, obs=[i / 100 for i in range(40)])
    pr = W.pack_policy_reply(KEYS["policy_u"], n_joints=7, robot_id=2, policy_session=PS, policy_seq=7, record=rp)
    return {"PLANT_STATE": ps, "SAFE_CMD": sc, "ESTOP_LATCH": es, "OBS": obs, "POLICY_REPLY": pr,
            "POLICY_RECORD_P": rp, "POLICY_RECORD_U": ru}


@pytest.mark.parametrize("name", sorted(GOLDEN))
def test_golden_vector_byte_exact(name):
    b = frames()[name]
    n, tag, sha = GOLDEN[name]
    assert len(b) == n and b[-16:].hex() == tag and hashlib.sha256(b).hexdigest() == sha


def test_estop_full_frame():
    assert frames()["ESTOP_LATCH"].hex() == (
        "025861ae020307020000000000000000dec0ad0b000000000100000000000000"
        "010000000200000000002a36fe9c97179ba7b4ec7809f6e1ddf78bb26f297514")


def test_key_fingerprints():
    assert {n: W.key_fp(k) for n, k in KEYS.items()} == FP


def test_round_trips_and_rejects():
    f = frames()
    ps = W.unpack_plant_state(f["PLANT_STATE"])
    # the golden PLANT_STATE embeds a record with header flags 0 (contract §3.10 vs §3.3; see requests)
    assert ps.hdr.seq == 42 and ps.sensor_ok == 7 and len(ps.spheres) == 1 and ps.record is None
    assert f["PLANT_STATE"][704:816] == f["POLICY_RECORD_P"]
    ps.record = f["PLANT_STATE"][704:816]
    assert ps.ft_force_b == [0, 0, -8] and ps.skin_normal_b == [0, 0, 1]
    assert W.verify_record(KEYS["policy"], ps.record) and not W.verify_record(KEYS["policy_u"], ps.record)
    sc = W.unpack_safe_cmd(f["SAFE_CMD"])
    assert sc.state_name == "CBF_CLAMPED" and sc.role_name == "PRIMARY" and sc.reason_names == ["CLAMP_JOINT_POS"]
    assert sc.controller_pid == 4242 and sc.clamp[0] == 1
    W.open_frame(W.MSG_SAFE_CMD, KEYS["cmd"], f["SAFE_CMD"], n_joints=7, robot_id=2)
    with pytest.raises(W.WireError) as e:
        W.open_frame(W.MSG_SAFE_CMD, KEYS["plant"], f["SAFE_CMD"])
    assert e.value.reason == "mac"
    bad = bytearray(f["SAFE_CMD"])
    bad[100] ^= 1
    with pytest.raises(W.WireError) as e:
        W.open_frame(W.MSG_SAFE_CMD, KEYS["cmd"], bytes(bad))
    assert e.value.reason == "mac"
    with pytest.raises(W.WireError) as e:
        W.open_frame(W.MSG_SAFE_CMD, KEYS["cmd"], f["SAFE_CMD"] + b"\0")
    assert e.value.reason == "len"
    with pytest.raises(W.WireError) as e:
        W.open_frame(W.MSG_SAFE_CMD, KEYS["cmd"], f["SAFE_CMD"], n_joints=2)
    assert e.value.reason == "njoints"


def test_key_files_must_be_private(tmp_path):
    keys = W.gen_keys(tmp_path / "k")
    assert W.load_keys(tmp_path / "k") == keys
    assert stat.S_IMODE(os.stat(tmp_path / "k").st_mode) == 0o700
    os.chmod(tmp_path / "k" / "plant.key", 0o644)
    with pytest.raises(PermissionError):
        W.load_keys(tmp_path / "k")
