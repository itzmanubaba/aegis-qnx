"""
ctypes wrapper of the host build of the QNX shield core, `libaegis_core.so` (contract §5 / §9 qnx-core,
built by `make libcore`). It lets Python run the *same C code* that runs on the QNX guest: the v2 seal/open
(HMAC-SHA256) path and the shield filter, for differential tests, the campaign and the counterfactual Black Box.

C ABI. The seal/check signatures and return codes are those of qnx-core's qnx_target/src/v2/aegis_wire.h
(where they are `static inline`; libaegis_core must export them as plain symbols). The filter entry points are
proto-py's reading of contract §9 (names only there) and are filed in docs/mega/requests/proto-py.md:

    int   aegis_v2_seal(unsigned msg_type, const uint8_t key[32], void *buf, size_t len);    /* 0 ok, -1 len */
    int   aegis_v2_check(unsigned msg_type, const uint8_t key[32], const void *frame, size_t len,
                         unsigned expect_n, unsigned expect_robot);    /* 0 = don't check */
          /* AEGIS_REJ_OK (-1) or the 0-based index into aegis_proto.REJECT_KEYS (status `rejects` order) */
    void *aegis_filter_new(int robot_id);
    int   aegis_filter_step(void *h, const aegis_v2_plant_state_t *st,       /* 832-byte wire struct   */
                            const aegis_v2_policy_record_t *rec,             /* 112-byte record / NULL */
                            aegis_v2_safe_cmd_t *out);                       /* 216-byte wire struct   */
    void  aegis_filter_free(void *h);                                        /* optional               */

There is no Python fallback: if the library is missing every entry point raises CoreLibMissing with the build
command (contract §0.1 rule 4, no silent fallback).
"""
from __future__ import annotations

import ctypes
import os
from pathlib import Path

import aegis_proto as proto

ROOT = Path(__file__).resolve().parents[1]
CANDIDATES = (
    ROOT / "qnx_target" / "build" / "host" / "libaegis_core.so",
    ROOT / "qnx_target" / "build" / "linux-mock" / "libaegis_core.so",
    ROOT / "qnx_target" / "build" / "libaegis_core.so",
)


class CoreLibMissing(RuntimeError):
    pass


class CoreError(RuntimeError):
    pass


def find_library() -> Path:
    env = os.environ.get("AEGIS_CORE_LIB")
    if env:
        p = Path(env)
        if not p.is_file():
            raise CoreLibMissing(f"AEGIS_CORE_LIB={p} does not exist")
        return p
    for p in CANDIDATES:
        if p.is_file():
            return p
    raise CoreLibMissing("libaegis_core.so not found (looked in $AEGIS_CORE_LIB and "
                         + ", ".join(os.path.relpath(c, ROOT) for c in CANDIDATES)
                         + "). Build it with `make -C qnx_target libcore` (qnx-core).")


_lib = None
_lib_path: Path | None = None


def load(path: str | os.PathLike | None = None) -> ctypes.CDLL:
    """Load (once) and type the library. Raises CoreLibMissing / CoreError, never returns a stand-in."""
    global _lib, _lib_path
    p = Path(path) if path is not None else find_library()
    if _lib is not None and _lib_path == p:
        return _lib
    try:
        lib = ctypes.CDLL(str(p))
    except OSError as e:
        raise CoreLibMissing(f"cannot load {p}: {e}") from None
    missing = [s for s in ("aegis_v2_seal", "aegis_v2_check", "aegis_filter_new", "aegis_filter_step")
               if not hasattr(lib, s)]
    if missing:
        raise CoreError(f"{p} lacks symbols {missing}")
    vp, cp, sz = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t
    u = ctypes.c_uint
    lib.aegis_v2_seal.argtypes = [u, cp, vp, sz]
    lib.aegis_v2_seal.restype = ctypes.c_int
    lib.aegis_v2_check.argtypes = [u, cp, vp, sz, u, u]
    lib.aegis_v2_check.restype = ctypes.c_int
    lib.aegis_filter_new.argtypes = [ctypes.c_int]
    lib.aegis_filter_new.restype = vp
    lib.aegis_filter_step.argtypes = [vp, vp, vp, vp]
    lib.aegis_filter_step.restype = ctypes.c_int
    if hasattr(lib, "aegis_filter_free"):
        lib.aegis_filter_free.argtypes = [vp]
        lib.aegis_filter_free.restype = None
    _lib, _lib_path = lib, p
    return lib


def _key(key: bytes) -> bytes:
    if len(key) != proto.KEY_SIZE:
        raise ValueError(f"key must be {proto.KEY_SIZE} bytes")
    return bytes(key)


REJ_OK = -1


def reject_name(code: int) -> str:
    """AEGIS_REJ_* code -> status `rejects` key ("ok" for AEGIS_REJ_OK)."""
    if code == REJ_OK:
        return "ok"
    if 0 <= code < len(proto.REJECT_KEYS):
        return proto.REJECT_KEYS[code]
    return f"unknown({code})"


def seal(msg_type: int, key: bytes, body: bytes) -> bytes:
    """C seal of a packed body (len = size - 16). Same contract as aegis_proto.seal()."""
    t = proto.MsgType(msg_type)
    size = proto.MSG_SIZE[t]
    if len(body) != size - proto.MAC_SIZE:
        raise ValueError(f"{t.name} body must be {size - proto.MAC_SIZE} bytes")
    buf = ctypes.create_string_buffer(bytes(body) + bytes(proto.MAC_SIZE), size)
    rc = load().aegis_v2_seal(int(t), _key(key), buf, size)
    if rc != 0:
        raise CoreError(f"aegis_v2_seal({t.name}) returned {rc}")
    return buf.raw


def open_(msg_type: int, key: bytes, frame: bytes, *, expect_n: int = 0, expect_robot: int = 0):
    """C structural + MAC check of a frame (aegis_v2_check). Returns the parsed message (aegis_proto.unpack_*)
    or raises ProtoError with the reason the C code reported, so C and Python verdicts compare one to one."""
    t = proto.MsgType(msg_type)
    frame = bytes(frame)
    inbuf = ctypes.create_string_buffer(frame, len(frame))
    rc = load().aegis_v2_check(int(t), _key(key), inbuf, len(frame), expect_n, expect_robot)
    if rc != REJ_OK:
        raise proto.ProtoError(reject_name(rc), "libaegis_core")
    return proto.UNPACK[t](frame)


class Filter:
    """One instance of the C shield filter for a robot (`gen3` / `planar2` or a RobotId)."""

    def __init__(self, robot: int | str):
        robot_id = proto.ROBOT_IDS[robot] if isinstance(robot, str) else int(robot)
        self._lib = load()
        self._h = self._lib.aegis_filter_new(robot_id)
        if not self._h:
            raise CoreError(f"aegis_filter_new({robot_id}) returned NULL")
        self.robot_id = robot_id

    def step(self, plant_state_frame: bytes, policy_record: bytes | None = None) -> proto.SafeCmd:
        """Run one filter tick on a PLANT_STATE frame (832 bytes, sealed or not) and an optional 112-byte record.
        Returns the SAFE_CMD the C core produced (unsealed fields; mac as written by C)."""
        if len(plant_state_frame) != proto.PLANT_STATE_SIZE:
            raise ValueError("plant_state_frame must be 832 bytes")
        st = ctypes.create_string_buffer(bytes(plant_state_frame), proto.PLANT_STATE_SIZE)
        rec = None
        if policy_record is not None:
            if len(policy_record) != proto.POLICY_RECORD_SIZE:
                raise ValueError("policy_record must be 112 bytes")
            rec = ctypes.create_string_buffer(bytes(policy_record), proto.POLICY_RECORD_SIZE)
        out = ctypes.create_string_buffer(proto.SAFE_CMD_SIZE)
        rc = self._lib.aegis_filter_step(self._h, st, rec, out)
        if rc != 0:
            raise CoreError(f"aegis_filter_step returned {rc}")
        return proto.unpack_safe_cmd(out.raw)

    def close(self):
        if self._h and hasattr(self._lib, "aegis_filter_free"):
            self._lib.aegis_filter_free(self._h)
        self._h = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
