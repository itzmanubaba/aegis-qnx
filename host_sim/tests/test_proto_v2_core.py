"""aegis_core (ctypes wrapper of libaegis_core.so).

The real library is qnx-core's (`make -C qnx_target libcore`). These tests check (1) the wrapper fails loudly
when the library is absent and (2) the ctypes plumbing (argument order, buffer sizes and mutability, reject-code
mapping, filter handle lifecycle) against a tiny C TEST DOUBLE (contract §10.3) compiled here with gcc. The test
double does NOT implement HMAC or the shield; it only proves that bytes flow correctly. When the real library is
present, `test_real_libcore_matches_python` runs the golden vectors through it.
"""
import shutil
import subprocess
import warnings

import pytest

import aegis_core as C
import aegis_proto as P

# TEST DOUBLE (contract §10.3). Integrator: rewritten to qnx-core's real libaegis_core ABI (libcore.c) at the merge.
DOUBLE_C = r"""
/* TEST DOUBLE (contract §10.3) -- not the shield, not HMAC. Same struct layouts as libcore.c. */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
typedef struct { float c[3]; float r; float v[3]; uint8_t kind; uint8_t pad[3]; } hs_t;
typedef struct { uint64_t t_ns; uint32_t n, sensor_ok; double q[8], dq[8]; float ft_force[3], skin_n[3];
                 uint32_t n_h, estop; hs_t h[16]; } state_t;
typedef struct { uint64_t policy_session, policy_seq; uint32_t rflags, pad; double tau_ai[8]; } policy_t;
typedef struct { double tau[8], h_joint[8]; uint8_t clamp[8]; uint32_t reasons; uint8_t state, stop_cat, out_flags,
                 infeasible; double speed_scale, h_min_staff_m, h_min_head_m, probe_force_n, force_limit_n,
                 task_residual; } out_t;
int aegis_v2_seal(unsigned type, const uint8_t *key, uint8_t *buf, size_t len) {
    if (len < 16) return -1;
    for (int i = 0; i < 16; i++) buf[len - 16 + i] = (uint8_t)(key[i] ^ (uint8_t)type ^ buf[i]);
    return 0;
}
int aegis_v2_open(unsigned type, const uint8_t *key, const uint8_t *buf, size_t len, uint8_t *out) {
    if (len != 216) return 0;                                   /* AEGIS_REJ_LEN (0-based)  */
    for (int i = 0; i < 16; i++)
        if (buf[len - 16 + i] != (uint8_t)(key[i] ^ (uint8_t)type ^ buf[i])) return 7;   /* AEGIS_REJ_MAC */
    if (out) memcpy(out, buf, len);
    return -1;                                                  /* AEGIS_REJ_OK             */
}
size_t aegis_core_sizeof(int which) {
    return which == 0 ? sizeof(state_t) : which == 1 ? sizeof(policy_t) : which == 2 ? sizeof(out_t) : 0;
}
typedef struct { int robot; int ticks; } h_t;
static int g_freed;
int aegis_test_freed(void) { return g_freed; }
void *aegis_filter_new_ex(int robot_id, unsigned lat, unsigned wd, int lie) {
    (void)lat; (void)wd; (void)lie;
    if (robot_id != 1 && robot_id != 2) return NULL;
    h_t *h = calloc(1, sizeof *h); h->robot = robot_id; return h;
}
int aegis_filter_step(void *hp, const state_t *s, const policy_t *p, out_t *o) {
    h_t *h = hp; memset(o, 0, sizeof *o);
    for (unsigned j = 0; j < s->n; j++) o->tau[j] = s->q[j] + (p ? p->tau_ai[j] : 0.0);  /* plumbing check only */
    o->state = p ? 1 : 3;                    /* NOMINAL with a record, WATCHDOG without */
    o->task_residual = (double)(++h->ticks);
    o->h_min_staff_m = s->n_h ? s->h[0].r : -1.0;
    return 0;
}
void aegis_filter_free(void *h) { g_freed++; free(h); }
"""


@pytest.fixture(scope="module")
def double_lib(tmp_path_factory):
    gcc = shutil.which("gcc") or shutil.which("cc")
    assert gcc, "host C compiler required"
    d = tmp_path_factory.mktemp("core_double")
    (d / "double.c").write_text(DOUBLE_C)
    so = d / "libaegis_core_double.so"
    r = subprocess.run([gcc, "-std=c11", "-Wall", "-Werror", "-shared", "-fPIC", "-o", str(so), str(d / "double.c")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return so


def test_missing_library_fails_loudly(monkeypatch, tmp_path):
    monkeypatch.setenv("AEGIS_CORE_LIB", str(tmp_path / "nope.so"))
    with pytest.raises(C.CoreLibMissing) as e:
        C.find_library()
    assert "does not exist" in str(e.value)
    monkeypatch.delenv("AEGIS_CORE_LIB")
    monkeypatch.setattr(C, "CANDIDATES", (tmp_path / "a.so",))
    monkeypatch.setattr(C, "_lib", None)
    with pytest.raises(C.CoreLibMissing) as e:
        C.seal(2, bytes(32), bytes(200))
    assert "make -C qnx_target libcore" in str(e.value)


def test_library_without_symbols_is_refused(tmp_path):
    gcc = shutil.which("gcc") or shutil.which("cc")
    (tmp_path / "e.c").write_text("int unrelated(void) { return 0; }\n")
    so = tmp_path / "libempty.so"
    subprocess.run([gcc, "-shared", "-fPIC", "-o", str(so), str(tmp_path / "e.c")], check=True)
    with pytest.raises(C.CoreError) as e:
        C.load(so)
    assert "aegis_v2_seal" in str(e.value)


def test_ctypes_plumbing_against_test_double(double_lib, monkeypatch):
    monkeypatch.setenv("AEGIS_CORE_LIB", str(double_lib))
    monkeypatch.setattr(C, "_lib", None)
    key = bytes(range(32))
    body = P.golden_vectors()["SAFE_CMD"][1][:-16]
    frame = C.seal(P.MsgType.SAFE_CMD, key, body)
    assert frame[:-16] == body and len(frame) == 216
    assert frame[-16:] == bytes(key[i] ^ 2 ^ body[i] for i in range(16))
    got = C.open_(P.MsgType.SAFE_CMD, key, frame)
    assert got.controller_pid == 4242
    bad = bytearray(frame)
    bad[-1] ^= 1
    with pytest.raises(P.ProtoError) as e:
        C.open_(P.MsgType.SAFE_CMD, key, bytes(bad))
    assert e.value.reason == "mac"
    with pytest.raises(P.ProtoError) as e:
        C.open_(P.MsgType.SAFE_CMD, key, frame[:-1])
    assert e.value.reason == "len"
    with pytest.raises(ValueError):
        C.seal(P.MsgType.SAFE_CMD, key[:31], body)
    with pytest.raises(P.ProtoError) as e:
        C.open_(P.MsgType.SAFE_CMD, key, frame, expect_n=2)
    assert e.value.reason == "njoints"
    with pytest.raises(P.ProtoError) as e:
        C.open_(P.MsgType.SAFE_CMD, key, frame, expect_robot=1)
    assert e.value.reason == "robot"
    assert C.reject_name(-1) == "ok" and C.reject_name(0) == "len" and C.reject_name(19) == "estop_mac"
    assert C.reject_name(20) == "unknown(20)"


def test_filter_handle_lifecycle_against_test_double(double_lib, monkeypatch):
    monkeypatch.setenv("AEGIS_CORE_LIB", str(double_lib))
    monkeypatch.setattr(C, "_lib", None)
    q = [.1, -.2, .3, -.4, .5, -.6, .7]
    with C.Filter("gen3") as f:
        out = f.step(1_000_000, q, [0.0] * 7, tau_ai=[1.0] * 7, spheres=[((0, 0, 1), 0.25, (0, 0, 0), 1)])
        assert out.state == 1 and out.task_residual == 1
        assert list(out.tau)[:7] == pytest.approx([x + 1.0 for x in q])
        assert out.h_min_staff_m == pytest.approx(0.25)
        assert f.step(2_000_000, q, [0.0] * 7).state == 3 and f.step(3_000_000, q, [0.0] * 7).task_residual == 3
        with pytest.raises(ValueError):
            f.step(4_000_000, q, [0.0] * 6)
    lib = C.load()
    import ctypes
    lib.aegis_test_freed.restype = ctypes.c_int
    assert lib.aegis_test_freed() == 1
    with pytest.raises(C.CoreError):
        C.Filter(7)


def test_real_libcore_matches_python(monkeypatch):
    """With qnx-core's real library: C seal == Python seal byte for byte on the golden vectors, and the C open
    agrees with the Python open on a valid and a corrupted frame. After the integrator merge the library is part
    of the tree (`make -C qnx_target libcore`, run by `make test`), so a missing library FAILS this test."""
    monkeypatch.delenv("AEGIS_CORE_LIB", raising=False)
    monkeypatch.setattr(C, "_lib", None)
    C.find_library()          # raises CoreLibMissing with the build command
    for name in ("PLANT_STATE", "SAFE_CMD", "ESTOP_LATCH", "OBS", "POLICY_REPLY"):
        key, frame = P.golden_vectors()[name]
        t = P.MsgType[name]
        assert C.seal(t, key, frame[:-16]) == frame, name
        if name != "PLANT_STATE":       # see test_golden_plant_state_violates_its_own_padding_rule
            C.open_(t, key, frame)
        bad = bytearray(frame)
        bad[40] ^= 1
        with pytest.raises(P.ProtoError) as e:
            C.open_(t, key, bytes(bad))
        assert e.value.reason in ("mac", "estop_mac")


def test_real_libcore_filter_bounds_rogue_torque(monkeypatch):
    """The exact C shield (gen3, libaegis_core). (1) A rated rogue push (-105 Nm on joint 4) toward its lower
    software limit from q4 = -2.3 rad is clamped (CBF_CLAMPED, clamp bit set, |tau| inside the rating). (2) A
    request beyond the drive rating (200 Nm on every joint) is never passed through: CBF_CLAMPED, every |tau| inside
    the rating."""
    import math
    monkeypatch.delenv("AEGIS_CORE_LIB", raising=False)
    monkeypatch.setattr(C, "_lib", None)
    tau_max = [105.0] * 4 + [52.0] * 3
    q = [0.0, 0.35, 0.0, -2.3, 0.0, -0.9, 1.5708]
    with C.Filter("gen3") as f:
        states = set()
        for k in range(1, 40):
            out = f.step(1_000_000_000 + k * 2_000_000, q, [0, 0, 0, -1.0, 0, 0, 0],
                         tau_ai=[0, 0, 0, -105.0, 0, 0, 0], policy_seq=1 + k // 5)
            tau = list(out.tau)[:7]
            assert all(math.isfinite(x) and abs(x) <= m + 1e-9 for x, m in zip(tau, tau_max)), tau
            states.add(out.state)
            if out.state == 2:
                assert out.clamp[3] and tau[3] > -105.0
        assert 2 in states, f"never CBF_CLAMPED: states {states}"
    with C.Filter("gen3") as f:
        q = [0.0, 0.35, 0.0, -1.9, 0.0, -0.9, 1.5708]
        for k in range(1, 20):
            out = f.step(1_000_000_000 + k * 2_000_000, q, [0.0] * 7, tau_ai=[200.0] * 7, policy_seq=1 + k // 5)
            tau = list(out.tau)[:7]
            assert all(math.isfinite(x) and abs(x) <= m + 1e-9 for x, m in zip(tau, tau_max)), tau
        assert out.state == 2 and any(out.clamp[j] for j in range(7)), f"expected CBF_CLAMPED (2), got {out.state}"
