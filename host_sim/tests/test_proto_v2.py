"""Protocol v2 (contract §3): golden vectors, crypto vectors, round trips, every receive rule, keys.

Property tests use seeded `random` (no extra dependency) and run thousands of cases per property.
"""
import hashlib
import math
import os
import random
import stat
import struct

import pytest

import aegis_proto as P

GV = P.golden_vectors()
K = P.vector_keys()


# ---------------------------------------------------------------- crypto vectors
def test_fips_180_4_sha256_vectors():
    assert hashlib.sha256(b"abc").hexdigest() == \
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert hashlib.sha256(b"").hexdigest() == \
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert hashlib.sha256(b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq").hexdigest() == \
        "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1"


RFC4231 = [  # (case, key, data, HMAC-SHA256 hex, truncated bytes or None)
    (1, b"\x0b" * 20, b"Hi There",
     "b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7", None),
    (2, b"Jefe", b"what do ya want for nothing?",
     "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843", None),
    (3, b"\xaa" * 20, b"\xdd" * 50,
     "773ea91e36800e46854db8ebd09181a72959098b3ef8c122d9635514ced565fe", None),
    (4, bytes(range(1, 26)), b"\xcd" * 50,
     "82558a389a443c0ea4cc819899f2083a85f0faa3e578f8077a2e3ff46729665b", None),
    (5, b"\x0c" * 20, b"Test With Truncation", "a3b6167473100ee06e0c796c2955552b", 16),
    (6, b"\xaa" * 131, b"Test Using Larger Than Block-Size Key - Hash Key First",
     "60e431591ee0b67f0d8a26aacbf5b77f8e0bc6213728c5140546040f0ee37f54", None),
    (7, b"\xaa" * 131, b"This is a test using a larger than block-size key and a larger than block-size data. "
                       b"The key needs to be hashed before being used by the HMAC algorithm.",
     "9b09ffa71b942fcb27635fbcd5b0e944bfdc63644f0713938a7f51535c3a35e2", None),
]


@pytest.mark.parametrize("case,key,data,want,trunc", RFC4231, ids=[f"rfc4231-{c[0]}" for c in RFC4231])
def test_rfc4231_hmac_sha256(case, key, data, want, trunc):
    got = P.hmac_sha256(key, data)
    assert (got[:trunc] if trunc else got).hex() == want


def test_mac16_is_truncated_hmac_and_requires_32_byte_keys():
    key = bytes(range(32))
    assert P.mac16(key, b"x") == P.hmac_sha256(key, b"x")[:16]
    for bad in (b"", bytes(31), bytes(33)):
        with pytest.raises(ValueError):
            P.mac16(bad, b"x")


# ---------------------------------------------------------------- golden vectors (§3.10)
TABLE = {  # copied from contract §3.10; also parsed from the contract by test_protocol_sync
    "PLANT_STATE": (832, "2c4e7ac198c9380adfa75e4ef1b74478"),
    "SAFE_CMD": (216, "5ebf991183a7631f67c8dea8be06c6a5"),
    "ESTOP_LATCH": (64, "9ba7b4ec7809f6e1ddf78bb26f297514"),
    "OBS": (260, "95b74860110e3aabd06fddc18aca662d"),
    "POLICY_REPLY": (160, "dc526b597eb1d7adbb43c450532e6abd"),
    "POLICY_RECORD_P": (112, "c945399c5073ef5e119b779d5a43aafd"),
    "POLICY_RECORD_U": (112, "001daf549d5be649516ef40a8c6d4b9e"),
}


@pytest.mark.parametrize("name", sorted(TABLE))
def test_golden_vector_byte_exact(name):
    _key, frame = GV[name]
    assert (len(frame), frame[-16:].hex()) == TABLE[name]


def test_golden_vectors_open_and_unpack():
    sc = P.open_(P.MsgType.SAFE_CMD, K["cmd"], GV["SAFE_CMD"][1], expect_n=7, expect_robot=2, check_finite=True)
    assert sc.state_name == "CBF_CLAMPED" and sc.reason_names == ["CLAMP_JOINT_POS"] and sc.controller_pid == 4242
    assert sc.tau_safe[:7] == pytest.approx([0.75, -1.25, 1.75, -2.25, 0.25, -0.125, 0.0625])
    assert sc.clamp == (1, 0, 0, 0, 0, 0, 0, 0) and sc.hdr.epoch == 1 and sc.ack_plant_seq == 42
    es = P.open_(P.MsgType.ESTOP_LATCH, K["estop"], GV["ESTOP_LATCH"][1])
    assert es.action == 1 and es.reason == P.EstopReason.DASHBOARD
    ob = P.open_(P.MsgType.OBS, K["obs"], GV["OBS"][1], check_finite=True)
    assert ob.obs_dim == 40 == P.obs_dim_for(7) and ob.obs[39] == pytest.approx(0.39) and ob.obs[40:] == (0.0,) * 8
    pr = P.open_(P.MsgType.POLICY_REPLY, K["policy_u"], GV["POLICY_REPLY"][1])
    rec = P.open_record(K["policy"], pr.policy_record, twin="P", expect_n=7)
    assert (rec.policy_seq, rec.obs_seq, rec.model_hash32, rec.flag_names) == (7, 40, 0xDEADBEEF, ["VALID"])
    u = P.open_record(K["policy_u"], GV["POLICY_RECORD_U"][1], twin="U")
    assert u.twin == "U" and u.tau_ai[0] == 3.0


def test_golden_plant_state_violates_its_own_padding_rule():
    """Contract inconsistency (filed in docs/mega/requests/proto-py.md): the §3.10/Appendix A PLANT_STATE carries a
    policy record but header flags = 0, while §3.4 says the record is all-zero when HAS_POLICY_RECORD is clear.
    proto-py codes to §3.4 (strict). The same frame with flags = HAS_POLICY_RECORD is accepted."""
    key, frame = GV["PLANT_STATE"]
    with pytest.raises(P.ProtoError) as e:
        P.open_(P.MsgType.PLANT_STATE, key, frame)
    assert e.value.reason == "padding"
    m = P.unpack_plant_state(frame)
    m.hdr.flags = P.PS_FLAG_HAS_POLICY_RECORD
    fixed = P.pack_sealed(m, key)
    ps = P.open_(P.MsgType.PLANT_STATE, key, fixed, expect_n=7, expect_robot=2, check_finite=True)
    assert ps.n_spheres == 1 and ps.spheres[0].kind == P.SphereKind.STAFF and ps.sensor_ok == 7
    assert P.open_record(K["policy"], ps.policy_record).policy_seq == 7


# ---------------------------------------------------------------- random message generators
def _f32(x):
    return struct.unpack("<f", struct.pack("<f", x))[0]


def _rand_joint(rng, n, scale=3.0):
    return [_f32(rng.uniform(-scale, scale)) for _ in range(n)]


def rand_header(rng, t, robot=None, flags=0):
    robot = robot or rng.choice([P.RobotId.PLANAR2, P.RobotId.GEN3])
    return P.Header(t, P.ROBOT_N[robot], robot, P.new_session_id(), rng.randrange(1, 2**63),
                    flags=flags, epoch=rng.randrange(2**32) if t in (1, 2) else 0)


def rand_record(rng, n, magic=P.REC_MAGIC_P):
    return P.PolicyRecord(n_joints=n, policy_session=rng.randrange(1, 2**64), policy_seq=rng.randrange(1, 2**64),
                          plant_session=rng.randrange(1, 2**64), obs_seq=rng.randrange(2**64),
                          t_obs_plant_ns=rng.randrange(2**64), tau_ai=_rand_joint(rng, n, 100),
                          rflags=rng.randrange(32), model_hash32=rng.randrange(2**32),
                          infer_us=rng.randrange(2**32), ood_score=_f32(rng.uniform(0, 10)), rec_magic=magic)


def rand_msg(rng, t, key_rec=None):
    t = P.MsgType(t)
    if t == P.MsgType.PLANT_STATE:
        has_rec = rng.random() < 0.7
        h = rand_header(rng, t, flags=(P.PS_FLAG_HAS_POLICY_RECORD if has_rec else 0) | rng.choice([0, 2, 4, 6]))
        n = h.n_joints
        nsph = rng.randrange(17)
        sph = [P.HSphere(tuple(_rand_joint(rng, 3)), _f32(rng.uniform(0, 1)), tuple(_rand_joint(rng, 3)),
                         rng.randrange(1, 9), rng.randrange(1, 5)) for _ in range(nsph)]
        rec = P.seal_record(key_rec or bytes(32), P.pack_policy_record(rand_record(rng, n))) if has_rec else b""
        return P.PlantState(hdr=h, t_plant_ns=rng.randrange(2**64), plant_step=rng.randrange(2**64),
                            q=_rand_joint(rng, n), dq=_rand_joint(rng, n), tau_applied=_rand_joint(rng, n, 50),
                            ft_force_b=tuple(_rand_joint(rng, 3)), ft_torque_b=tuple(_rand_joint(rng, 3)),
                            skin_normal_b=tuple(_rand_joint(rng, 3)), sensor_ok=rng.randrange(8), spheres=sph,
                            policy_record=rec)
    if t == P.MsgType.SAFE_CMD:
        h = rand_header(rng, t)
        n = h.n_joints
        return P.SafeCmd(hdr=h, ack_plant_seq=rng.randrange(2**64), t_plant_ns_echo=rng.randrange(2**64),
                         policy_seq_applied=rng.randrange(2**64), tick=rng.randrange(2**64),
                         tau_safe=_rand_joint(rng, n, 50), tau_ai_seen=_rand_joint(rng, n, 50),
                         h_joint=[_f32(rng.random()) for _ in range(n)], speed_scale=_f32(rng.random()),
                         h_min_staff_m=_f32(rng.uniform(0, 99)), h_min_head_m=_f32(rng.uniform(0, 99)),
                         force_limit_n=_f32(rng.uniform(0, 35)), task_residual=_f32(rng.uniform(0, 1)),
                         reasons=rng.randrange(1 << 24), clamp=[rng.randrange(16) for _ in range(n)],
                         state=rng.choice(list(P.State)), role=rng.choice([1, 2]), stop_cat=rng.randrange(4),
                         out_flags=rng.randrange(16), controller_pid=rng.randrange(2**32))
    if t == P.MsgType.ESTOP_LATCH:
        return P.EstopLatch(hdr=rand_header(rng, t), reason=rng.randrange(1, 5), t_wall_ns=rng.randrange(2**64))
    if t == P.MsgType.OBS:
        h = rand_header(rng, t, flags=rng.choice([0, 1]))
        dim = P.obs_dim_for(h.n_joints)
        return P.Obs(hdr=h, t_plant_ns=rng.randrange(2**64), plant_step=rng.randrange(2**64),
                     obs=_rand_joint(rng, dim, 10), obs_dim=dim, qnx_state=rng.randrange(13))
    h = rand_header(rng, t)
    rec = P.seal_record(key_rec or bytes(32), P.pack_policy_record(rand_record(rng, h.n_joints)))
    return P.PolicyReply(hdr=h, policy_record=rec)


def _norm(m):
    """Compare dataclasses ignoring the derived/transport-only attributes."""
    d = dict(vars(m))
    d.pop("_raw", None)
    d["hdr"] = vars(d["hdr"])
    if "spheres" in d:
        d["spheres"] = [vars(s) for s in d["spheres"]]
    for k, v in list(d.items()):
        if isinstance(v, list) and k != "spheres":
            d[k] = tuple(v)
    return d


@pytest.mark.parametrize("t", list(P.MsgType), ids=lambda t: t.name)
def test_round_trip_property(t):
    rng = random.Random(1000 + int(t))
    key = os.urandom(32)
    for _ in range(400):
        m = rand_msg(rng, t)
        frame = P.pack_sealed(m, key)
        assert len(frame) == P.MSG_SIZE[t]
        got = P.open_(t, key, frame, check_finite=True)
        assert P.pack_sealed(got, key) == frame                       # bytes -> msg -> identical bytes
        a, b = _norm(got), _norm(m)
        for k in ("q", "dq", "tau_applied", "tau_safe", "tau_ai_seen", "h_joint", "clamp", "obs"):
            if k in b:
                b[k] = tuple(b[k]) + (0,) * (len(a[k]) - len(b[k]))
        if t == P.MsgType.PLANT_STATE:
            b["n_spheres"] = len(m.spheres)
            b["policy_record"] = m.policy_record or bytes(112)
        if t == P.MsgType.OBS:
            b["obs"] = tuple(b["obs"])
        b["mac"] = frame[-16:]
        assert a == b


def test_record_round_trip_property():
    rng = random.Random(7)
    for _ in range(1000):
        n = rng.choice([2, 7])
        r = rand_record(rng, n, magic=rng.choice([P.REC_MAGIC_P, P.REC_MAGIC_U]))
        key = os.urandom(32)
        raw = P.seal_record(key, P.pack_policy_record(r))
        got = P.open_record(key, raw, twin=r.twin, expect_n=n)
        assert P.seal_record(key, P.pack_policy_record(got)) == raw


# ---------------------------------------------------------------- every byte is authenticated
@pytest.mark.parametrize("name,t", [("SAFE_CMD", 2), ("ESTOP_LATCH", 3), ("OBS", 4), ("POLICY_REPLY", 5)])
def test_any_single_bit_flip_is_rejected(name, t):
    key, frame = GV[name]
    rng = random.Random(t)
    for i in range(len(frame)):
        bad = bytearray(frame)
        bad[i] ^= 1 << rng.randrange(8)
        with pytest.raises(P.ProtoError):
            P.open_(t, key, bytes(bad))


def test_wrong_key_rejected_everywhere():
    """NC-3: a frame sealed with a wrong key is accepted by nothing."""
    wrong = bytes(32)
    for name, t in [("SAFE_CMD", 2), ("OBS", 4), ("POLICY_REPLY", 5)]:
        with pytest.raises(P.ProtoError) as e:
            P.open_(t, wrong, GV[name][1])
        assert e.value.reason == "mac"
    with pytest.raises(P.ProtoError) as e:
        P.open_(3, wrong, GV["ESTOP_LATCH"][1])
    assert e.value.reason == "estop_mac"
    with pytest.raises(P.ProtoError) as e:
        P.open_record(K["policy_u"], GV["POLICY_RECORD_P"][1])   # k6 cannot stand in for k2
    assert e.value.reason == "policy_mac"


def test_type_domain_separation():
    """NET1-05: the same bytes cannot be valid as two message types (type byte under the MAC, sizes differ,
    one key per type). A SAFE_CMD re-labelled as another type fails on len/type before any MAC check."""
    key, sc = GV["SAFE_CMD"]
    for t in P.MsgType:
        if t != P.MsgType.SAFE_CMD:
            with pytest.raises(P.ProtoError) as e:
                P.open_(t, key, sc)
            assert e.value.reason == "len"
    relabel = bytearray(sc)
    relabel[5] = P.MsgType.PLANT_STATE
    with pytest.raises(P.ProtoError) as e:
        P.open_(P.MsgType.SAFE_CMD, key, bytes(relabel))
    assert e.value.reason == "type"


def _reseal_raw(name, patch):
    """Patch raw bytes of the body, then recompute a valid MAC (so only the field rule can reject)."""
    key, frame = GV[name]
    t = P.MsgType[name]
    body = bytearray(frame[:-16])
    patch(body)
    return key, t, bytes(body) + P.mac16(key, bytes(body))


@pytest.mark.parametrize("patch,reason", [
    (lambda b: b.__setitem__(slice(0, 4), b"\0\0\0\0"), "magic"),
    (lambda b: b.__setitem__(4, 1), "version"),
    (lambda b: b.__setitem__(6, 0), "njoints"),
    (lambda b: b.__setitem__(6, 9), "njoints"),
    (lambda b: b.__setitem__(6, 2), "robot"),                         # gen3 header claiming 2 joints
    (lambda b: b.__setitem__(7, 3), "robot"),
    (lambda b: b.__setitem__(8, 1), "flags"),                         # SAFE_CMD has no header flags
    (lambda b: struct.pack_into("<f", b, 64 + 4 * 7, 1.0), "padding"),     # tau_safe[7] (n = 7)
    (lambda b: struct.pack_into("<f", b, 128 + 4 * 7, -0.0), "padding"),   # -0.0 is not 0.0f
    (lambda b: b.__setitem__(184 + 7, 1), "padding"),                 # clamp[7]
    (lambda b: b.__setitem__(184, 0x10), "padding"),                  # unknown clamp bit
    (lambda b: b.__setitem__(192, 13), "padding"),                    # state out of range
    (lambda b: b.__setitem__(193, 0), "padding"),                     # role 0
    (lambda b: struct.pack_into("<I", b, 180, 1 << 24), "padding"),   # unknown reason bit
], ids=["magic", "version", "n0", "n9", "robot_n", "robot_id", "flags", "pad_tau", "neg_zero", "pad_clamp",
        "clamp_bits", "state", "role", "reason_bit"])
def test_safe_cmd_field_rules(patch, reason):
    key, t, frame = _reseal_raw("SAFE_CMD", patch)
    with pytest.raises(P.ProtoError) as e:
        P.open_(t, key, frame)
    assert e.value.reason == reason


def test_length_rules_incl_oversize_datagram():
    """NET1-04: a datagram longer than the struct with a valid prefix is rejected (`len`), as are short ones."""
    key, frame = GV["SAFE_CMD"]
    for bad in (frame[:-1], frame + b"\0", frame + bytes(1184), b""):
        with pytest.raises(P.ProtoError) as e:
            P.open_(2, key, bad)
        assert e.value.reason == "len"


def test_nonfinite_rule():
    key, t, frame = _reseal_raw("SAFE_CMD", lambda b: struct.pack_into("<f", b, 64, math.nan))
    P.open_(t, key, frame)                                    # stateless open without check_finite: accepted
    with pytest.raises(P.ProtoError) as e:
        P.open_(t, key, frame, check_finite=True)
    assert e.value.reason == "nonfinite"


def test_estop_rules():
    for patch, reason in [(lambda b: struct.pack_into("<I", b, 32, 0), "padding"),     # action != LATCH
                          (lambda b: struct.pack_into("<I", b, 32, 2), "padding"),     # no "release" over UDP
                          (lambda b: struct.pack_into("<I", b, 36, 5), "padding"),
                          (lambda b: struct.pack_into("<I", b, 12, 1), "padding")]:    # epoch must be 0
        key, t, frame = _reseal_raw("ESTOP_LATCH", patch)
        with pytest.raises(P.ProtoError) as e:
            P.open_(t, key, frame)
        assert e.value.reason == reason


def test_obs_rules():
    for patch, reason in [(lambda b: struct.pack_into("<H", b, 48, 49), "padding"),
                          (lambda b: struct.pack_into("<f", b, 52 + 4 * 40, 1.0), "padding"),
                          (lambda b: b.__setitem__(51, 1), "padding"),
                          (lambda b: b.__setitem__(8, 2), "flags")]:
        key, t, frame = _reseal_raw("OBS", patch)
        with pytest.raises(P.ProtoError) as e:
            P.open_(t, key, frame)
        assert e.value.reason == reason


def _plant(flags=P.PS_FLAG_HAS_POLICY_RECORD, **kw):
    m = P.unpack_plant_state(GV["PLANT_STATE"][1])
    m.hdr.flags = flags
    for k, v in kw.items():
        setattr(m, k, v)
    return m


def test_plant_state_padding_rules():
    key = K["plant"]
    cases = [
        (_plant(reserved0=1), "padding"),
        (_plant(sensor_ok=8), "padding"),
        (_plant(flags=0x8), "flags"),
        (_plant(flags=0, policy_record=GV["POLICY_RECORD_P"][1]), "padding"),
    ]
    for m, reason in cases:
        with pytest.raises(P.ProtoError) as e:
            P.open_(1, key, P.pack_sealed(m, key))
        assert e.value.reason == reason
    for off in (48 + 4 * 7, 80 + 4 * 7, 112 + 4 * 7):        # q[7], dq[7], tau_applied[7] with n = 7
        body = bytearray(P.pack_plant_state(_plant()))
        struct.pack_into("<f", body, off, 0.5)
        with pytest.raises(P.ProtoError) as e:
            P.open_(1, key, P.seal(1, key, bytes(body)))
        assert e.value.reason == "padding"
    # a stale sphere left behind n_spheres must be zero
    m = _plant()
    body = bytearray(P.pack_plant_state(m))
    body[192 + 32 + 5] = 1                                   # inside sphere[1] while n_spheres = 1
    with pytest.raises(P.ProtoError) as e:
        P.open_(1, key, P.seal(1, key, bytes(body)))
    assert e.value.reason == "padding"
    with pytest.raises(ValueError):                         # the packer refuses non-zero padding outright
        P.pack_plant_state(_plant(q=[0.1] * 8))


def test_record_rules():
    rec = bytearray(GV["POLICY_RECORD_P"][1])
    with pytest.raises(P.ProtoError) as e:
        P.open_record(K["policy"], GV["POLICY_RECORD_U"][1], twin="P")
    assert e.value.reason == "policy_wrong_twin"
    rec[0] ^= 0xFF
    with pytest.raises(P.ProtoError) as e:
        P.open_record(K["policy"], bytes(rec))
    assert e.value.reason == "policy_wrong_twin"
    r = P.unpack_policy_record(GV["POLICY_RECORD_P"][1])
    r.rflags = 0x20
    with pytest.raises(P.ProtoError) as e:
        P.open_record(K["policy"], P.seal_record(K["policy"], P.pack_policy_record(r)))
    assert e.value.reason == "flags"
    r = P.unpack_policy_record(GV["POLICY_RECORD_P"][1])
    r.reserved = 1
    with pytest.raises(P.ProtoError) as e:
        P.open_record(K["policy"], P.seal_record(K["policy"], P.pack_policy_record(r)))
    assert e.value.reason == "padding"


def test_reason_helpers():
    assert P.reason_names(0b101) == ["CLAMP_JOINT_POS", "TORQUE_SAT"]
    assert P.reasons_mask(["INFEASIBLE", "PROMOTED"]) == (1 << 16) | (1 << 18)
    with pytest.raises(ValueError):
        P.reason_names(1 << 24)
    assert P.CLAMP_GLOW_REASONS == 0x7F
    assert [s.name for s in P.STATE_PRIORITY][:3] == ["ESTOP", "SENSOR_FAULT", "POLICY_FAULT"]


def test_v1_api_still_importable_and_distinct():
    """§3.11: v1 stays for the variant-B path; a v1 packet to a v2 receiver is rejected (`len`, then `magic`)."""
    v1 = P.pack_plant(1, 2, (0, 0), (0, 0), (0, 0), P.FLAG_POLICY_VALID)
    assert len(v1) == 56 and P.AEGIS_MAGIC != P.MAGIC_V2
    with pytest.raises(P.ProtoError) as e:
        P.open_(1, K["plant"], v1)
    assert e.value.reason == "len"
    padded = v1 + bytes(832 - 56)
    with pytest.raises(P.ProtoError) as e:
        P.open_(1, K["plant"], padded)
    assert e.value.reason == "magic"


# ---------------------------------------------------------------- stateful receivers (§3.9 reference models)
def _gen3_rx():
    limits = P.RxLimits(q_hard_abs=[2.9, 2.24, 2.9, 2.57, 2.9, 2.09, 2.9], dq_max=[1.39] * 4 + [1.22] * 3)
    return P.PlantStateRx(K["plant"], K["policy"], n=7, robot_id=2, limits=limits)


def _ps_frame(seq, session=0x0123456789ABCDEF, q=None, t_ns=None, rec=None, nan=False):
    m = _plant()
    m.hdr.seq, m.hdr.session_id = seq, session
    m.t_plant_ns = t_ns if t_ns is not None else seq * 2_000_000
    if q is not None:
        m.q = tuple(q) + (0.0,) * (8 - len(q))
    if nan:
        m.dq = (math.nan,) + tuple(m.dq[1:])
    if rec is not None:
        m.policy_record = rec
    return P.pack_sealed(m, K["plant"])


def _rec(policy_seq, obs_seq, plant_session=0x0123456789ABCDEF, policy_session=0x1111222233334444,
         key=None, magic=P.REC_MAGIC_P, tau=None):
    r = P.unpack_policy_record(GV["POLICY_RECORD_P"][1])
    r.policy_seq, r.obs_seq, r.plant_session, r.policy_session, r.rec_magic = (policy_seq, obs_seq, plant_session,
                                                                              policy_session, magic)
    if tau is not None:
        r.tau_ai = tau
    return P.seal_record(key or K["policy"], P.pack_policy_record(r))


def test_rx_session_pinning_replay_and_jump():
    rx, src, src2 = _gen3_rx(), ("10.0.2.2", 40000), ("10.0.2.2", 40001)
    t0 = 10**9
    rx.accept(_ps_frame(1), src, t0)
    with pytest.raises(P.ProtoError) as e:
        rx.accept(_ps_frame(1), src, t0 + 1)
    assert e.value.reason == "replay"
    with pytest.raises(P.ProtoError) as e:                          # same session from another address
        rx.accept(_ps_frame(2), src2, t0 + 2)
    assert e.value.reason == "peer"
    with pytest.raises(P.ProtoError) as e:                          # other session within 500 ms of last valid
        rx.accept(_ps_frame(5, session=0xBEEF), src2, t0 + 499_000_000)
    assert e.value.reason == "session"
    with pytest.raises(P.ProtoError) as e:
        rx.accept(_ps_frame(100_002), src, t0 + 3)
    assert e.value.reason == "seq_jump"
    assert rx.session_changes == 0 and rx.pinned == (0x0123456789ABCDEF, src)
    rx.accept(_ps_frame(9, session=0xBEEF, t_ns=10**12), src2, t0 + 500_000_000)    # quiet >= 500 ms: switch
    assert rx.session_changes == 1 and rx.pinned == (0xBEEF, src2)
    assert rx.rejects["replay"] == 1 and rx.rejects["peer"] == 1 and rx.rejects["session"] == 1
    assert rx.rejects["seq_jump"] == 1


def test_rx_rejected_switch_does_not_move_the_pin():
    rx, src = _gen3_rx(), ("a", 1)
    rx.accept(_ps_frame(1), src, 0)
    with pytest.raises(P.ProtoError):                               # new session after quiet, but non-finite
        rx.accept(_ps_frame(1, session=0xBEEF, nan=True), ("b", 2), 10**9)
    assert rx.pinned == (0x0123456789ABCDEF, src) and rx.session_changes == 0


def test_rx_nonfinite_implausible_and_sensor_fault():
    rx, src = _gen3_rx(), ("a", 1)
    rx.accept(_ps_frame(1, q=[0.0] * 7), src, 0)
    with pytest.raises(P.ProtoError) as e:
        rx.accept(_ps_frame(2, nan=True), src, 1)
    assert e.value.reason == "nonfinite"
    with pytest.raises(P.ProtoError) as e:                          # beyond q_hard + 0.2
        rx.accept(_ps_frame(3, q=[3.2] + [0.0] * 6, t_ns=10**12), src, 2)
    assert e.value.reason == "implausible"
    assert not rx.sensor_fault
    with pytest.raises(P.ProtoError) as e:                          # jump: 0.5 rad in 2 ms
        rx.accept(_ps_frame(4, q=[0.5] + [0.0] * 6), src, 3)
    assert e.value.reason == "implausible" and rx.sensor_fault
    rx.accept(_ps_frame(5, q=[0.001] + [0.0] * 6), src, 4)          # 3*1.39*8ms+0.01 bound: fine
    assert not rx.sensor_fault


def test_rx_policy_record_rules():
    rx, src = _gen3_rx(), ("a", 1)
    m, rec, st = rx.accept(_ps_frame(42, rec=_rec(7, 40)), src, 0)
    assert st == "new_session" and rec.policy_seq == 7
    assert rx.accept(_ps_frame(43, rec=_rec(7, 40)), src, 1)[2] == "no_news"
    assert rx.accept(_ps_frame(44, rec=_rec(8, 44)), src, 2)[2] == "new"
    assert rx.accept(_ps_frame(45, rec=_rec(9, 46)), src, 3)[2] == "policy_stale"       # obs_seq > seq
    assert rx.accept(_ps_frame(61, rec=_rec(9, 45)), src, 4)[2] == "policy_stale"       # 16 behind
    assert rx.accept(_ps_frame(62, rec=_rec(9, 47)), src, 5)[2] == "new"                # 15 behind: ok
    assert rx.accept(_ps_frame(63, rec=_rec(10, 63, plant_session=1)), src, 6)[2] == "policy_session"
    assert rx.accept(_ps_frame(64, rec=_rec(10, 63, key=bytes(32))), src, 7)[2] == "policy_mac"
    assert rx.accept(_ps_frame(65, rec=_rec(10, 63, key=K["policy_u"], magic=P.REC_MAGIC_U)), src, 8)[2] \
        == "policy_wrong_twin"
    assert rx.accept(_ps_frame(66, rec=_rec(1, 66, policy_session=0x99)), src, 9)[2] == "new_session"
    assert rx.rejects["policy_stale"] == 2 and rx.rejects["policy_mac"] == 1
    assert rx.rejects["policy_session"] == 1 and rx.rejects["policy_wrong_twin"] == 1


def _sc(seq=1, ack=42, epoch=1, session=0xA5A5, tau=None):
    m = P.unpack_safe_cmd(GV["SAFE_CMD"][1])
    m.hdr.seq, m.ack_plant_seq, m.hdr.epoch, m.hdr.session_id = seq, ack, epoch, session
    if tau is not None:
        m.tau_safe = tuple(tau) + (0.0,) * (8 - len(tau))
    return P.pack_sealed(m, K["cmd"])


def test_safe_cmd_rx_rules():
    rx = P.SafeCmdRx(K["cmd"], n=7, robot_id=2, tau_max=[105] * 4 + [52] * 3)
    rx.note_sent(42)
    rx.accept(_sc(1), 0)
    assert rx.fresh(20_000_000) and not rx.fresh(20_000_001)
    for frame, reason in [(_sc(1), "replay"), (_sc(2, ack=43), "ack"), (_sc(2, ack=16), "ack"),
                          (_sc(2, epoch=0), "epoch"), (_sc(2, tau=[106] + [0] * 6), "tau_limit"),
                          (_sc(2, tau=[math.inf] + [0] * 6), "nonfinite")]:
        with pytest.raises(P.ProtoError) as e:
            rx.accept(frame, 1)
        assert e.value.reason == reason
    rx.accept(_sc(2, ack=17), 2)                                    # 42 - 25 = 17: inside the window
    rx.accept(_sc(1, epoch=2, session=0xB0B), 3)                    # takeover: higher epoch, new session
    assert rx.takeovers == 1 and rx.max_epoch == 2
    with pytest.raises(P.ProtoError) as e:                          # fenced: the old controller's epoch 1
        rx.accept(_sc(3, epoch=1), 4)
    assert e.value.reason == "epoch"
    assert rx.rejects["epoch"] == 2 and rx.rejects["ack"] == 2


def test_replay_guard_for_estop():
    g = P.ReplayGuard(max_sessions=2)
    g.check(1, 1)
    with pytest.raises(P.ProtoError):
        g.check(1, 1)
    with pytest.raises(P.ProtoError):
        g.check(0, 5)
    g.check(2, 1)
    g.check(3, 1)                                                   # bounded: session 1 forgotten
    assert set(g.last) == {2, 3}


# ---------------------------------------------------------------- keys
def _keydir(tmp_path, names=P.KEY_NAMES, mode=0o600):
    d = tmp_path / "keys"
    d.mkdir(mode=0o700)
    for n in names:
        P.write_key(d / f"{n}.key")
        os.chmod(d / f"{n}.key", mode)
    return d


def test_load_keys_least_privilege_and_fingerprints(tmp_path):
    d = _keydir(tmp_path)
    keys = P.load_keys(d, ["plant", "cmd", "estop", "obs"])          # plantd's set: never `policy`
    assert set(keys) == {"plant", "cmd", "estop", "obs"} and all(len(k) == 32 for k in keys.values())
    assert len({P.key_fp(k) for k in keys.values()}) == 4
    assert P.key_fp(K["plant"]) == "72dbb733"
    assert stat.S_IMODE(os.stat(d / "plant.key").st_mode) == 0o600


@pytest.mark.parametrize("problem", ["missing", "short", "long", "group_readable", "dir_mode", "unknown_name",
                                     "symlink", "nodir"])
def test_load_keys_refuses(tmp_path, problem):
    d = _keydir(tmp_path)
    names = ["plant"]
    if problem == "missing":
        os.remove(d / "plant.key")
    elif problem in ("short", "long"):
        (d / "plant.key").write_bytes(bytes(31 if problem == "short" else 33))
    elif problem == "group_readable":
        os.chmod(d / "plant.key", 0o640)
    elif problem == "dir_mode":
        os.chmod(d, 0o750)
    elif problem == "unknown_name":
        names = ["../plant"]
    elif problem == "symlink":
        os.remove(d / "plant.key")
        os.symlink(d / "cmd.key", d / "plant.key")
    elif problem == "nodir":
        d = tmp_path / "nope"
    with pytest.raises(P.KeyLoadError) as e:
        P.load_keys(d, names)
    assert "key" in str(e.value)


def test_write_key_never_overwrites(tmp_path):
    p = tmp_path / "k.key"
    P.write_key(p)
    with pytest.raises(FileExistsError):
        P.write_key(p)


def test_new_session_id_nonzero_and_random():
    ids = {P.new_session_id() for _ in range(1000)}
    assert 0 not in ids and len(ids) == 1000
