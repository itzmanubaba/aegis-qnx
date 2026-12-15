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

# TEST DOUBLE (contract §10.3)
DOUBLE_C = r"""
/* TEST DOUBLE (contract §10.3) -- not the shield, not HMAC. */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
int aegis_v2_seal(unsigned type, const uint8_t *key, uint8_t *buf, size_t len) {
    if (len < 16) return -1;
    for (int i = 0; i < 16; i++) buf[len - 16 + i] = (uint8_t)(key[i] ^ (uint8_t)type ^ buf[i]);
    return 0;
}
int aegis_v2_check(unsigned type, const uint8_t *key, const uint8_t *buf, size_t len, unsigned n, unsigned r) {
    if (len != 216) return 0;                                   /* AEGIS_REJ_LEN (0-based)  */
    if (n && buf[6] != n) return 4;                             /* AEGIS_REJ_NJOINTS        */
    if (r && buf[7] != r) return 5;                             /* AEGIS_REJ_ROBOT          */
    for (int i = 0; i < 16; i++)
        if (buf[len - 16 + i] != (uint8_t)(key[i] ^ (uint8_t)type ^ buf[i])) return 7;   /* AEGIS_REJ_MAC */
    return -1;                                                  /* AEGIS_REJ_OK             */
}
typedef struct { int robot; int ticks; } h_t;
static int g_freed;
int aegis_test_freed(void) { return g_freed; }
void *aegis_filter_new(int robot_id) {
    if (robot_id != 1 && robot_id != 2) return NULL;
    h_t *h = calloc(1, sizeof *h); h->robot = robot_id; return h;
}
int aegis_filter_step(void *hp, const uint8_t *st, const uint8_t *rec, uint8_t *out) {
    h_t *h = hp; memset(out, 0, 216);
    memcpy(out, st, 32);                     /* echo the plant header */
    out[5] = 2;                              /* msg_type SAFE_CMD */
    memcpy(out + 64, st + 48, 4 * 8);        /* tau_safe := q (plumbing check only) */
    out[192] = rec ? 1 : 3;                  /* state: NOMINAL with a record, WATCHDOG without */
    uint64_t tick = (uint64_t)(++h->ticks); memcpy(out + 56, &tick, 8);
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
    ps = P.golden_vectors()["PLANT_STATE"][1]
    rec = P.golden_vectors()["POLICY_RECORD_P"][1]
    with C.Filter("gen3") as f:
        out = f.step(ps, rec)
        assert out.state_name == "NOMINAL" and out.tick == 1
        assert out.tau_safe[:7] == pytest.approx([.1, -.2, .3, -.4, .5, -.6, .7])
        assert f.step(ps).state_name == "WATCHDOG" and f.step(ps).tick == 3
        with pytest.raises(ValueError):
            f.step(ps[:-1])
    lib = C.load()
    import ctypes
    lib.aegis_test_freed.restype = ctypes.c_int
    assert lib.aegis_test_freed() == 1
    with pytest.raises(C.CoreError):
        C.Filter(7)


def test_real_libcore_matches_python(monkeypatch):
    """With qnx-core's real library: C seal == Python seal byte for byte on the golden vectors, and the C open
    agrees with the Python open on a valid and a corrupted frame."""
    monkeypatch.setattr(C, "_lib", None)
    try:
        C.find_library()
    except C.CoreLibMissing as e:
        warnings.warn(f"real libaegis_core.so not built ({e}); C<->Python seal/open equivalence NOT exercised",
                      stacklevel=1)
        return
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
