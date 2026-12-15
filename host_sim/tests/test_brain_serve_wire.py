"""brain-serve wire packer vs contract §3.10 golden vectors (Appendix A field values)."""
import hashlib
import struct

import pytest

from brain.serve import wire

TABLE = {  # contract §3.10: (bytes, tag, sha256)
    "OBS": (260, "95b74860110e3aabd06fddc18aca662d",
            "904437a7c376cd5fad5af4238c6c6138d2a1e2d4ae0e1c0f3d06e53fcce5c94f"),
    "POLICY_REPLY": (160, "dc526b597eb1d7adbb43c450532e6abd",
                     "1471e755ca185d080822ecb782121e54408d874d871d7cc1e5a4bc86f100b533"),
    "POLICY_RECORD_P": (112, "c945399c5073ef5e119b779d5a43aafd",
                        "dce3617ff65b2aa6767da645b5387fad2208f79c858ffc4111896e6b633e495a"),
    "POLICY_RECORD_U": (112, "001daf549d5be649516ef40a8c6d4b9e",
                        "3c27238c802230d03ffb2c097a06ad6ac9f8f0e2ea71f38d688986073a7b414d"),
}


def K(i):
    return bytes((i * 32 + j) & 0xFF for j in range(32))


KEYS = {n: K(i) for i, n in enumerate(["plant", "policy", "cmd", "estop", "obs", "policy_u"], start=1)}
S, PS = 0x0123456789ABCDEF, 0x1111222233334444
TAU = [1.5, -2.5, 3.5, -4.5, .5, -.25, .125]


def _rec(twin, tau):
    return wire.pack_record(KEYS["policy_u" if twin == "U" else "policy"], twin=twin, n_joints=7, rflags=1,
                            policy_session=PS, policy_seq=7, plant_session=S, obs_seq=40,
                            t_obs_plant_ns=996_000_000, model_hash32=0xDEADBEEF, infer_us=250, tau_ai=tau,
                            ood_score=0.5)


def frames():
    rp = _rec("P", TAU)
    ru = _rec("U", [2 * x for x in TAU])
    obs = wire.pack_obs(KEYS["obs"], n_joints=7, robot_id=2, session_id=S, seq=42, twin="P",
                        t_plant_ns=1_000_000_000, plant_step=1000, obs=[i / 100 for i in range(40)], qnx_state=1)
    pr = wire.pack_reply(KEYS["policy_u"], record=rp, n_joints=7, robot_id=2, policy_session=PS, policy_seq=7)
    return {"OBS": obs, "POLICY_REPLY": pr, "POLICY_RECORD_P": rp, "POLICY_RECORD_U": ru}


@pytest.mark.parametrize("name", sorted(TABLE))
def test_golden_vectors(name):
    b = frames()[name]
    n, tag, sha = TABLE[name]
    assert len(b) == n
    assert b[-16:].hex() == tag
    assert hashlib.sha256(b).hexdigest() == sha


def test_key_fingerprints():
    assert wire.fingerprint(KEYS["policy"]) == "ca2a4fe7"
    assert wire.fingerprint(KEYS["obs"]) == "00e98867"
    assert wire.fingerprint(KEYS["policy_u"]) == "ec071e0a"


def test_roundtrip_and_rejects():
    f = frames()
    o = wire.unpack_obs(KEYS["obs"], f["OBS"])
    assert o.twin == "P" and o.hdr.seq == 42 and o.obs_dim == 40 and o.qnx_state == 1
    with pytest.raises(wire.WireError) as e:
        wire.unpack_obs(KEYS["plant"], f["OBS"])
    assert e.value.cause == "mac"
    bad = bytearray(f["OBS"]); bad[100] ^= 1
    with pytest.raises(wire.WireError):
        wire.unpack_obs(KEYS["obs"], bytes(bad))
    with pytest.raises(wire.WireError) as e:
        wire.unpack_obs(KEYS["obs"], f["OBS"] + b"\0")
    assert e.value.cause == "len"
    h, raw = wire.unpack_reply(KEYS["policy_u"], f["POLICY_REPLY"])
    r = wire.unpack_record(raw, KEYS["policy"])
    assert r.twin == "P" and r.policy_seq == 7 and r.tau_ai == pytest.approx(TAU)
    with pytest.raises(wire.WireError) as e:
        wire.unpack_record(raw, KEYS["policy_u"])
    assert e.value.cause == "policy_mac"
    ru = wire.unpack_record(f["POLICY_RECORD_U"], KEYS["policy_u"])
    assert ru.twin == "U"


def test_nan_tau_is_signed_not_masked():
    rec = _rec("P", [float("nan")] * 7)
    r = wire.unpack_record(rec, KEYS["policy"])
    assert all(x != x for x in r.tau_ai)


def test_model_hash32_little_endian():
    assert wire.model_hash32("efbeadde" + "0" * 56) == 0xDEADBEEF


def test_load_keys_hygiene(tmp_path):
    d = tmp_path / "k"
    d.mkdir(mode=0o700)
    (d / "obs.key").write_bytes(KEYS["obs"])
    (d / "obs.key").chmod(0o600)
    assert wire.load_keys(d, ["obs"])["obs"] == KEYS["obs"]
    (d / "obs.key").chmod(0o644)
    with pytest.raises(RuntimeError, match="group/world"):
        wire.load_keys(d, ["obs"])
    (d / "obs.key").chmod(0o600)
    (d / "obs.key").write_bytes(b"x" * 31)
    with pytest.raises(RuntimeError, match="31 bytes"):
        wire.load_keys(d, ["obs"])
    with pytest.raises(RuntimeError, match="missing"):
        wire.load_keys(d, ["policy"])


def test_struct_sizes():
    assert struct.calcsize(wire.REC_FMT) + 16 == 112
