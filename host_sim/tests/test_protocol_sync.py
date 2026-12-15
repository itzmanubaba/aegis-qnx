"""
Keeps the C side (shared/protocol.h, qnx_target/src/cbf_filter.h) and the Python side
(aegis_proto.py, aegis_params.py) bit-for-bit in sync, and enforces the project's hard
constraints statically (zero allocation in the 1 kHz loops, no QNX 7.x APS, no
comparative benchmark claims).
"""
import re
import struct
from pathlib import Path

import pytest

import aegis_params as P
import aegis_proto as proto

ROOT = Path(__file__).resolve().parents[2]
PROTOCOL_H = (ROOT / "shared" / "protocol.h").read_text()
CBF_H = (ROOT / "qnx_target" / "src" / "cbf_filter.h").read_text()

C_TO_STRUCT = {"uint8_t": "B", "uint16_t": "H", "uint32_t": "I", "uint64_t": "Q", "int32_t": "i", "float": "f"}


def c_struct_format(name: str) -> str:
    m = re.search(r"typedef struct __attribute__\(\(packed\)\) \{([^}]*)\}\s*" + name + ";", PROTOCOL_H)
    assert m, f"{name} not found in protocol.h"
    fmt = "<"
    for line in m.group(1).splitlines():
        line = line.split("/*")[0].strip()
        if not line:
            continue
        fm = re.match(r"(\w+)\s+(\w+)(\[(\w+)\])?;", line)
        assert fm, f"unparsed field line: {line!r}"
        ctype, _field, _, count = fm.groups()
        code = C_TO_STRUCT[ctype]
        if count:
            n = 2 if count == "AEGIS_NUM_JOINTS" else int(count)
            fmt += f"{n}{code}"
        else:
            fmt += code
    return fmt


def c_define(name: str, text: str = PROTOCOL_H) -> str:
    m = re.search(r"#define\s+" + name + r"\s+\(?([^\s/)]+)\)?", text)
    assert m, name
    return m.group(1)


def test_wire_formats_match_c_header():
    assert c_struct_format("aegis_plant_packet_t") == proto.PLANT_FMT
    assert c_struct_format("aegis_cmd_packet_t") == proto.CMD_FMT
    assert struct.calcsize(proto.PLANT_FMT) == 56 == struct.calcsize(proto.CMD_FMT)
    assert "_Static_assert(sizeof(aegis_plant_packet_t) == 56" in PROTOCOL_H
    assert "_Static_assert(sizeof(aegis_cmd_packet_t) == 56" in PROTOCOL_H


def test_constants_match():
    assert int(c_define("AEGIS_MAGIC").rstrip("u"), 16) == proto.AEGIS_MAGIC
    assert int(c_define("AEGIS_PROTO_VERSION").rstrip("u")) == proto.AEGIS_VERSION
    assert int(c_define("AEGIS_UDP_CTRL_PORT").rstrip("u")) == proto.CTRL_PORT
    assert int(c_define("AEGIS_FLAG_POLICY_VALID").rstrip("u"), 16) == proto.FLAG_POLICY_VALID
    assert int(c_define("AEGIS_FLAG_FAULT_INJECTED").rstrip("u"), 16) == proto.FLAG_FAULT_INJECTED
    assert int(c_define("AEGIS_NUM_JOINTS").rstrip("u")) == P.NUM_JOINTS
    for code, name in proto.STATE_NAMES.items():
        assert re.search(rf"AEGIS_STATE_{name}\s+= {code},?", PROTOCOL_H), name


def test_cbf_parameters_match_python_mirror():
    defines = dict(re.findall(r"#define\s+AEGIS_P_(\w+)\s+\(([-\d.e]+)f\)", CBF_H))
    assert defines, "no AEGIS_P_* defines parsed"
    seen = set()
    for name, value in P.C_MIRROR.items():
        if isinstance(value, tuple):
            for j, v in enumerate(value):
                key = f"{name}_{j}"
                assert float(defines[key]) == v, f"{key}: C={defines[key]} py={v}"
                seen.add(key)
        else:
            assert float(defines[name]) == value, f"{name}: C={defines[name]} py={value}"
            seen.add(name)
    assert seen == set(defines), f"unmirrored C params: {set(defines) - seen}"
    assert float(c_define("AEGIS_WATCHDOG_NS", CBF_H).rstrip("ULL")) / 1e6 == P.WATCHDOG_MS


def test_crc_cross_language_reference_vector():
    """test_cbf.c pins 0xCDBDCF71 for this packet; Python must produce the same bytes + CRC."""
    pkt = proto.pack_plant(42, 123456789, (0.5, -0.25), (1.0, -1.0), (80.0, 60.0), proto.FLAG_POLICY_VALID)
    crc = struct.unpack_from("<I", pkt, proto.PLANT_CRC_OFFSET)[0]
    assert crc == 0xCDBDCF71
    assert "0xCDBDCF71u" in (ROOT / "qnx_target" / "tests" / "test_cbf.c").read_text()
    assert proto.crc32(b"123456789") == 0xCBF43926


def test_cmd_packet_validation_rejects_corruption():
    good = proto.pack_cmd_for_test(2, 7, 99, (1.5, -2.5), (0.3, 0.4), 1, 3, 0)
    pkt = proto.unpack_cmd(good)
    assert pkt and pkt.state_name == "CBF_CLAMPED" and pkt.role_name == "PRIMARY" and pkt.seq == 7
    assert pkt.tau_safe == (1.5, -2.5) and pkt.clamp_events == 3
    for i in range(proto.CMD_CRC_OFFSET):
        bad = bytearray(good)
        bad[i] ^= 0x01
        assert proto.unpack_cmd(bytes(bad)) is None, f"flip at byte {i} not rejected"
    assert proto.unpack_cmd(good[:-1]) is None


# ---------------------------------------------------------------- static guards on the C sources
SRC = ROOT / "qnx_target" / "src"
FORBIDDEN_HOT = re.compile(r"\b(malloc|calloc|realloc|free|strdup|printf|fprintf|puts|fopen|posix_spawn|sleep|usleep)\s*\(")


def _code_only(text: str) -> str:
    """Strip comments and string/char literals so log text like "not yet free (" can't match."""
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    text = re.sub(r"//[^\n]*", " ", text)
    text = re.sub(r'"(\\.|[^"\\])*"', '""', text)
    return re.sub(r"'(\\.|[^'\\])'", "''", text)


def _hot_section(path: Path) -> str:
    text = path.read_text()
    marker = "/* ---------------- hot path: 1 kHz, zero allocation ---------------- */"
    assert marker in text, f"{path.name}: hot-path marker missing"
    return _code_only(text.split(marker, 1)[1])


def test_zero_allocation_in_1khz_loops():
    for name in ("safety_supervisor.c", "shadow_controller.c"):
        hot = _hot_section(SRC / name)
        assert "MsgReceivePulse" in hot, f"{name}: hot loop must block in MsgReceivePulse"
        bad = FORBIDDEN_HOT.findall(hot)
        assert not bad, f"{name}: forbidden calls in 1 kHz loop: {bad}"
    ctrl = _code_only((SRC / "aegis_ctrl.h").read_text())
    step = ctrl.split("static inline int aegis_ctrl_drain", 1)[1]
    assert not FORBIDDEN_HOT.findall(step), "aegis_ctrl drain/step must not allocate or use stdio"
    assert not FORBIDDEN_HOT.findall(_code_only((SRC / "cbf_filter.h").read_text()))
    # The scanner itself must catch a real call (guards against a vacuous test).
    assert FORBIDDEN_HOT.findall(_code_only('x = malloc(4); /* free( */ s = "free(";'))  == ["malloc"]


def test_both_controllers_use_the_same_cbf_law():
    for name in ("safety_supervisor.c", "shadow_controller.c"):
        text = (SRC / name).read_text()
        assert '#include "cbf_filter.h"' in text and '#include "aegis_ctrl.h"' in text
        assert "apply_cbf_filter" not in text, "no private copy of the safety law allowed"
    assert "aegis_cbf_filter(" in (SRC / "aegis_ctrl.h").read_text()


def test_no_qnx7_aps_apis():
    # Integrator: recurse (qnx-core's v2 sources live in SRC/v2 and SRC/gen) and skip directories.
    for path in list(SRC.rglob("*")) + list((ROOT / "qnx_target" / "compat").rglob("*")):
        if not path.is_file():
            continue
        text = path.read_text(errors="replace")
        assert "sched_aps" not in text and "SCHED_APS" not in text, path.name


def test_required_qnx_apis_present():
    resmgr = (SRC / "aegis_resmgr.c").read_text()
    for api in ("dispatch_create", "iofunc_func_init", "iofunc_attr_init", "resmgr_attach",
                "dispatch_context_alloc", "dispatch_block", "dispatch_handler", "PTHREAD_PRIO_INHERIT",
                "slog2_register", "/dev/aegis/status", "/dev/aegis/estop", "/dev/aegis/cmd"):
        assert api in resmgr, api
    sup = (SRC / "safety_supervisor.c").read_text() + (SRC / "aegis_rt.h").read_text()
    for api in ("ChannelCreate", "ConnectAttach", "SIGEV_PULSE_INIT", "timer_create", "timer_settime",
                "MsgReceivePulse", "SCHED_SPORADIC", "SCHED_FIFO", "_NTO_TCTL_RUNMASK", "ThreadCtl"):
        assert api in sup, api
    shadow = (SRC / "shadow_controller.c").read_text()
    for api in ("posix_spawn", "SLOG2_CRITICAL", "MsgReceivePulse", "waitpid"):
        assert api in shadow, api


COMPARATIVE = re.compile(r"(faster|slower|quicker|better)\s+than\s+(linux|windows|rtos|qnx|preempt)|"
                         r"than\s+linux|\bvs\.?\s+linux\b|\d+(\.\d+)?\s*(µs|us|ns|ms)\s+(faster|lower|better)",
                         re.I)


def test_no_comparative_benchmark_claims_in_user_facing_material():
    files = [ROOT / "README.md", ROOT / "codelab" / "CODELAB.md", ROOT / "codelab" / "FEATURE_MAP.md",
             ROOT / "host_sim" / "static" / "index.html", ROOT / "demo" / "director.html",
             ROOT / "demo" / "record_demo.py", ROOT / "demo" / "NARRATION.md"]
    for f in files:
        if f.exists():
            hit = COMPARATIVE.search(f.read_text())
            assert not hit, f"{f.name}: comparative performance claim: {hit.group(0)!r}"


TIMING_IN_LOGS = re.compile(r'"[^"\n]*%(ll)?[ud][^"\n]*\b(us|ns|µs)\b[^"\n]*"')


def test_audit_logs_report_functional_facts_not_timing_figures():
    """slog2/audit text states thresholds and outcomes, never raw latency figures."""
    for path in list(SRC.glob("*.c")) + list(SRC.glob("*.h")) + [ROOT / "qnx_target" / "linux_mock" / "mock_resmgr.c"]:
        hit = TIMING_IN_LOGS.search(path.read_text())
        assert not hit, f"{path.name}: timing figure in log/status text: {hit.group(0)}"
    assert "hb_age_us" not in (SRC / "aegis_dev.h").read_text()


# ===================================================================================== protocol v2 sync
# Three-way drift guard for protocol v2:
#   (a) Python (aegis_proto / aegis_params) vs the normative contract tables in docs/mega/CONTRACT.md (always);
#   (b) Python vs the C headers shared/aegis_proto_v2.h + aegis_params_v2.h (qnx-core), parsed *and* compiled
#       with gcc offsetof() asserts, whenever the headers are in the tree (they arrive with the qnx-core merge);
#   (c) the parser/compiler path itself, exercised on a reference header rendered from the Python layouts.
import json  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
import warnings  # noqa: E402

CONTRACT = (ROOT / "docs" / "mega" / "CONTRACT.md").read_text()
PROTO_V2_H = ROOT / "shared" / "aegis_proto_v2.h"
PARAMS_V2_H_CANDIDATES = (ROOT / "shared" / "aegis_params_v2.h", ROOT / "qnx_target" / "src" / "aegis_params_v2.h")
VECTORS_JSON = ROOT / "shared" / "vectors" / "v2_vectors.json"


def contract_section(title_prefix: str) -> str:
    m = re.search(r"^###? " + re.escape(title_prefix) + r".*?$(.*?)(?=^###? )", CONTRACT, re.M | re.S)
    assert m, f"contract section {title_prefix!r} not found"
    return m.group(1)


CT_TYPE = {"u8": "B", "u16": "H", "u32": "I", "u64": "Q", "f32": "f"}


def _ct(typ: str) -> tuple[str, int]:
    """contract type cell -> (python layout code, count)."""
    m = re.fullmatch(r"(\w+)(?:\[(\d+)\])?", typ.strip())
    assert m, typ
    base, cnt = m.group(1), int(m.group(2) or 1)
    code = {"hdr": "header", "hsphere": "hsphere", "policy_record": "policy_record"}.get(base) or CT_TYPE[base]
    return code, cnt


def contract_table(title_prefix: str) -> list[tuple[int, str, int, str]]:
    rows = []
    for line in contract_section(title_prefix).splitlines():
        m = re.match(r"\|\s*(\d+)\s*\|\s*([\w\[\]]+)\s*\|\s*(.+?)\s*\|", line)
        if m:
            off, typ, fld = int(m.group(1)), m.group(2), m.group(3)
            code, cnt = _ct(typ)
            fm = re.match(r"`(\w+)`", fld)
            # rows without a backticked name: the contract names the type only; proto-py's field names are
            # hdr / spheres / policy_record (filed in docs/mega/requests/proto-py.md for the C header)
            name = fm.group(1) if fm else {"header": "hdr", "hsphere": "spheres",
                                           "policy_record": "policy_record"}[code]
            rows.append((off, code, cnt, name))
    assert rows, title_prefix
    return rows


def _py_rows(layout: str) -> list[tuple[int, str, int, str]]:
    offs = proto.layout_offsets(layout)
    return [(offs[f], "B" if code == "s" else code, cnt, f) for f, code, cnt in proto.LAYOUTS[layout]]


@pytest.mark.parametrize("layout,section", [("header", "3.3 Common header"), ("plant_state", "3.4 PLANT_STATE"),
                                            ("policy_record", "3.5 Policy record"), ("safe_cmd", "3.6 SAFE_CMD")])
def test_v2_layouts_match_contract_tables(layout, section):
    assert _py_rows(layout) == contract_table(section)


def _inline_layout(text: str) -> list[tuple[int, str, int, str]]:
    """'32 `u32 action` · 36 `u32 reason` · ... · 48 `mac`' -> rows (mac = u8[16])."""
    rows = []
    for off, typ, name in re.findall(r"(\d+) `(?:(\w+(?:\[\d+\])?) )?(\w+(?:\[\d+\])?)`", text):
        if not typ:                         # `mac` or `policy_record` (sized elsewhere)
            typ, name = {"mac": ("u8[16]", "mac"), "policy_record": ("policy_record", "policy_record")}[name]
        nm = re.fullmatch(r"(\w+)(?:\[(\d+)\])?", name)
        code, cnt = _ct(typ)
        if nm.group(2):
            cnt = int(nm.group(2))
        rows.append((int(off), code, cnt, nm.group(1)))
    return rows


def test_v2_estop_obs_reply_layouts_match_contract_text():
    es = contract_section("3.7 ESTOP_LATCH")
    assert _inline_layout(es) == _py_rows("estop_latch")[1:]
    sec = contract_section("3.8 OBS")
    obs_txt, reply_txt = sec.split("POLICY_REPLY:", 1)
    assert _inline_layout(obs_txt.split("OBS:", 1)[1]) == _py_rows("obs")[1:]
    assert _inline_layout(reply_txt.split("**Observation", 1)[0]) == _py_rows("policy_reply")[1:]
    for name, size in (("ESTOP_LATCH", 64), ("OBS", 260), ("POLICY_REPLY", 160), ("PLANT_STATE", 832),
                       ("SAFE_CMD", 216)):
        assert re.search(rf"{name}\b.*\*\*{size} bytes\*\*", CONTRACT), name
        assert proto.MSG_SIZE[proto.MsgType[name]] == size


def test_v2_hsphere_layout_matches_contract_text():
    txt = contract_section("3.4 PLANT_STATE").split("`hsphere` (32 B):", 1)[1]
    fields = re.findall(r"`(f32|u16|u8) (\w+)(?:\[(\d+)\])?`", txt)
    assert [(CT_TYPE[t], int(c or 1), n) for t, n, c in fields] == \
        [(c, n, f) for f, c, n in proto.LAYOUTS["hsphere"]]
    kinds = dict((name, int(v)) for v, name in re.findall(r"(\d) (STAFF|PATIENT_BODY|PATIENT_HEAD|PATIENT_CONTACT_OK)",
                                                         txt))
    assert kinds == {k.name: int(k) for k in proto.SphereKind}


def test_v2_constants_match_contract():
    sec = contract_section("3.3 Common header")
    assert f"`0x{proto.MAGIC_V2:08X}`" in sec and "bytes `02 58 61 ae`" in sec
    assert struct.pack("<I", proto.MAGIC_V2) == bytes.fromhex("025861ae")
    assert dict((n, int(v)) for v, n in re.findall(r"(\d) (PLANT_STATE|SAFE_CMD|ESTOP_LATCH|OBS|POLICY_REPLY)",
                                                  sec)) == {t.name: int(t) for t in proto.MsgType}
    assert {n: int(v) for v, n in re.findall(r"(\d) `(planar2|gen3)`", sec)} == \
        {v: int(k) for k, v in proto.ROBOT_NAMES.items()}
    rec = contract_section("3.5 Policy record")
    assert f"`0x{proto.REC_MAGIC_P:08X}` = protected (k2)" in rec
    assert f"`0x{proto.REC_MAGIC_U:08X}` = unprotected twin (k6)" in rec
    rflags = re.search(r"`rflags` (.*?) \|", rec).group(1)
    assert [n for _b, n in re.findall(r"bit(\d) (\w+)", rflags)] == proto.RFLAG_NAMES
    flags = re.search(r"Header flags: (.*?)\n\n", CONTRACT, re.S).group(1)
    assert re.findall(r"bit(\d) `(\w+)`", flags) == [("0", "HAS_POLICY_RECORD"), ("1", "FAULT_INJECTION_ACTIVE"),
                                                      ("2", "PAYLOAD_DECLARED"), ("0", "TWIN_U")]
    assert proto.KNOWN_HEADER_FLAGS[proto.MsgType.PLANT_STATE] == 0b111
    assert proto.KNOWN_HEADER_FLAGS[proto.MsgType.OBS] == 0b1
    sc = contract_section("3.6 SAFE_CMD")
    assert re.search(r"bit0 upper barrier, bit1 lower barrier, bit2 torque saturation, bit3 task row", sc)
    assert (proto.CLAMP_UPPER, proto.CLAMP_LOWER, proto.CLAMP_TORQUE_SAT, proto.CLAMP_TASK_ROW) == (1, 2, 4, 8)
    assert re.search(r"bit0 BRAKE_REQUEST, bit1 STO, bit2 INFEASIBLE, bit3 RECOVERY_RAMP", sc)
    assert re.search(r"`role` 1 PRIMARY, 2 SHADOW", sc) and re.search(r"0 NONE, 1 SS1, 2 SS2, 3 STO_BRAKE", sc)
    assert re.search(r"1 OPERATOR, 2 DASHBOARD,\s+3 PLANT_FAILSAFE, 4 TEST", CONTRACT)
    assert "only `1` = LATCH is valid" in CONTRACT
    assert proto.obs_dim_for(7) == 40 and "`obs_dim = 4n + 12`" in CONTRACT


def test_v2_states_and_reasons_match_contract():
    states = re.findall(r"`(\d+) ([A-Z_]+)`", contract_section("4.7 States"))
    assert {n: int(v) for v, n in states} == {s.name: int(s) for s in proto.State}
    assert [n for _v, n in states] == [s.name for s in proto.STATE_PRIORITY]
    reasons = re.findall(r"(\d+) ([A-Z_]{4,})", contract_section("4.8 Reason bits"))
    assert {int(b): n for b, n in reasons} == proto.REASON_BITS


def test_v2_reject_keys_match_status_schema():
    status = contract_section("4.10 `/dev/aegis/status`")
    rej = re.search(r'"rejects":\{(.*?)\}', status, re.S).group(1)
    assert tuple(re.findall(r'"(\w+)":0', rej)) == proto.REJECT_KEYS
    # every receive-rule reason named in §3.9 is a status key
    rules = contract_section("3.9 Receive rules")
    named = set(re.findall(r"\(`(\w+)`", rules)) | set(re.findall(r"`(\w+)`/`(\w+)`", rules)[0])
    assert named - {"MSG_TRUNC"} <= set(proto.REJECT_KEYS), named - set(proto.REJECT_KEYS)


def test_v2_golden_table_matches_python():
    sec = contract_section("3.10 Golden vectors")
    rows = re.findall(r"\| (\w[\w ]*?) \| (\d+) \| `([0-9a-f]{32})` \| `([0-9a-f]{64})` \|", sec)
    assert len(rows) == 7
    gv = proto.golden_vectors()
    name = {"policy record P": "POLICY_RECORD_P", "policy record U": "POLICY_RECORD_U"}
    import hashlib
    for label, size, tag, sha in rows:
        _k, frame = gv[name.get(label, label)]
        assert (len(frame), frame[-16:].hex(), hashlib.sha256(frame).hexdigest()) == (int(size), tag, sha), label
    full = re.search(r"Full ESTOP_LATCH frame: `([0-9a-f]+)`", sec).group(1)
    assert gv["ESTOP_LATCH"][1].hex() == full
    fps = dict(re.findall(r"(plant|policy|cmd|estop|obs|policy_u) `([0-9a-f]{8})`", sec))
    assert fps == {n: proto.key_fp(k) for n, k in proto.vector_keys().items()}




# ======================================================================== C side (qnx-core's headers)
# shared/aegis_proto_v2.h and shared/aegis_params_v2.h are qnx-core's. They are run through the real C preprocessor
# (X-macro lists and array dims expanded), parsed, compared with Python, and compiled with gcc offsetof()/sizeof()
# asserts; enum names/priorities are read back by compiling and *running* a probe against the header's own name
# functions; and aegis_wire.h's aegis_v2_check() is differentially tested against aegis_proto.open_ on thousands of
# mutated frames. Until the qnx-core merge brings the headers into this tree, the in-tree tests warn loudly and the
# same functions run against a reference header rendered from Python in qnx-core's naming (parser self-test).
SRC_V2 = ROOT / "qnx_target" / "src" / "v2"
GCC = shutil.which("gcc") or shutil.which("cc")
C_SCALAR = {"uint8_t": ("B", 1), "int8_t": ("b", 1), "char": ("B", 1), "uint16_t": ("H", 2), "int16_t": ("h", 2),
            "uint32_t": ("I", 4), "int32_t": ("i", 4), "uint64_t": ("Q", 8), "int64_t": ("q", 8),
            "float": ("f", 4), "double": ("d", 8)}
C_FIELD_ALIAS = {"record": "policy_record"}       # C name -> Python name (the contract table leaves it unnamed)
PY_FIELD_ALIAS = {v: k for k, v in C_FIELD_ALIAS.items()}


def _strip_c(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return re.sub(r"//[^\n]*", " ", text)


def c_preprocess(header: Path, include_dirs=()) -> str:
    """`gcc -E -P -dD`: macros kept as #define lines, X-macro enums and array dims expanded."""
    assert GCC, "a host C compiler is required for the v2 sync test"
    r = subprocess.run([GCC, "-std=c11", "-E", "-P", "-dD", *[f"-I{d}" for d in include_dirs], "-x", "c",
                        str(header)], capture_output=True, text=True)
    assert r.returncode == 0, f"preprocessing {header} failed:\n{r.stderr}"
    return r.stdout


def _eval_int(expr: str, known: dict):
    e = re.sub(r"\(\s*(?:uint\d+_t|int\d+_t|unsigned(?:\s+int)?|int|long)\s*\)", "", expr.strip())
    for _ in range(5):
        e = re.sub(r"\b[A-Za-z_]\w*\b", lambda m: str(known.get(m.group(0), m.group(0))), e)
    e = re.sub(r"\b(0[xX][0-9a-fA-F]+|\d+)[uUlL]+\b", r"\1", e)
    if not e.strip() or not re.fullmatch(r"[\s0-9a-fA-FxX()+\-*/<>|&~]*", e) or "." in e:
        return None
    try:
        return int(eval(e.replace("/", "//"), {"__builtins__": {}}))   # digits and operators only (checked)
    except Exception:
        return None


def c_int_constants(text: str) -> dict[str, int]:
    """Integer #defines and enum constants (implicit increments handled)."""
    text = _strip_c(text)
    raw = dict(re.findall(r"^\s*#\s*define\s+(\w+)[ \t]+(.+?)\s*$", text, re.M))
    out: dict[str, int] = {}
    for _ in range(4):
        for k, v in raw.items():
            if k not in out:
                val = _eval_int(v, out)
                if val is not None:
                    out[k] = val
    for body in re.findall(r"\benum\b[^{;()]*\{([^{}]*)\}", text, re.S):
        nxt = 0
        body = re.sub(r"^\s*#.*$", "", body, flags=re.M)        # -dD keeps the X-macro #define/#undef lines
        for item in body.split(","):
            item = item.strip()
            if not item:
                continue
            if "=" in item:
                k, v = (x.strip() for x in item.split("=", 1))
                val = _eval_int(v, out)
                if val is None:
                    continue
            else:
                k, val = item, nxt
            out[k] = val
            nxt = val + 1
    return out


def c_float_constants(text: str) -> dict[str, float]:
    out = {}
    for k, v in re.findall(r"^\s*#\s*define\s+(\w+)[ \t]+(.+?)\s*$", _strip_c(text), re.M):
        m = re.fullmatch(r"\(?\s*([-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?)[fFuUlL]*\s*\)?", v.strip())
        if m:
            out[k] = float(m.group(1))
    return out


def c_structs(text: str) -> dict[str, list[tuple[str, str, list[str]]]]:
    """aegis_* typedef'd structs -> [(field, ctype, [dims])], in declaration order."""
    out = {}
    for body, name in re.findall(r"typedef\s+struct\s*(?:__attribute__\s*\(\(\s*\w+\s*\)\)\s*)?\w*\s*\{([^{}]*)\}"
                                 r"\s*(?:__attribute__\s*\(\(\s*\w+\s*\)\)\s*)?(\w+)\s*;", _strip_c(text), re.S):
        if not name.startswith(("aegis", "ref_")):
            continue
        fields = []
        for decl in body.split(";"):
            decl = " ".join(decl.split())
            if not decl:
                continue
            m = re.fullmatch(r"(?:const\s+)?(?:struct\s+)?(\w+)\s+(\w+)((?:\s*\[[^\]]+\])*)", decl)
            assert m, f"{name}: unparsed field {decl!r}"
            fields.append((m.group(2), m.group(1), re.findall(r"\[\s*([^\]]+?)\s*\]", m.group(3))))
        out[name] = fields
    return out


def c_layout(structs, consts, name) -> tuple[int, list[tuple[str, str, int, int]]]:
    """-> (size, [(field, ctype, count, offset)]) assuming packed (gcc confirms independently)."""
    off, rows = 0, []
    for fld, ctype, dims in structs[name]:
        cnt = 1
        for d in dims:
            v = _eval_int(d, consts)
            assert v is not None, f"{name}.{fld}: cannot evaluate array dim {d!r}"
            cnt *= v
        if ctype in C_SCALAR:
            sz = C_SCALAR[ctype][1]
        else:
            assert ctype in structs, f"{name}.{fld}: unknown type {ctype}"
            sz = c_layout(structs, consts, ctype)[0]
        rows.append((fld, ctype, cnt, off))
        off += sz * cnt
    return off, rows


SIGNATURE = {"header": "msg_type", "hsphere": "human_id", "policy_record": "rec_magic", "plant_state": "skin_normal_b",
             "safe_cmd": "ack_plant_seq", "estop_latch": "t_wall_ns", "obs": "obs_dim"}


def match_c_structs(structs) -> dict[str, str]:
    """Python layout name -> C typedef name, by a field only that message has."""
    found = {}
    for layout, sig in SIGNATURE.items():
        hits = [n for n, f in structs.items() if any(x[0] == sig for x in f)]
        assert len(hits) == 1, f"{layout}: expected exactly one C struct with field {sig!r}, got {hits}"
        found[layout] = hits[0]
    hits = [n for n, f in structs.items() if n not in found.values() and len(f) == 3
            and f[1][1] == found["policy_record"]]
    assert len(hits) == 1, f"policy_reply: expected one struct (hdr, policy_record, mac), got {hits}"
    found["policy_reply"] = hits[0]
    return found


PY_TO_C_CODE = {"B": "B", "H": "H", "I": "I", "Q": "Q", "f": "f", "s": "B", "d": "d"}


def assert_c_layouts_match_python(structs, consts) -> dict[str, str]:
    names = match_c_structs(structs)
    for layout, cname in names.items():
        size, rows = c_layout(structs, consts, cname)
        assert size == proto.layout_size(layout), f"{cname}: C size {size} != py {proto.layout_size(layout)}"
        py = proto.LAYOUTS[layout]
        assert [C_FIELD_ALIAS.get(r[0], r[0]) for r in rows] == [f for f, _c, _n in py], \
            f"{cname}: field names/order differ: C {[r[0] for r in rows]}"
        offs = proto.layout_offsets(layout)
        for (fld, ctype, cnt, off), (pf, code, pcnt) in zip(rows, py):
            assert off == offs[pf], f"{cname}.{fld}: C offset {off} != py {offs[pf]}"
            assert cnt == pcnt, f"{cname}.{fld}: C count {cnt} != py {pcnt}"
            if code in proto.LAYOUTS:
                assert ctype == names[code], f"{cname}.{fld}: type {ctype} != {names[code]}"
            else:
                assert C_SCALAR[ctype][0] == PY_TO_C_CODE[code], f"{cname}.{fld}: {ctype} vs py {code}"
    return names


def _find_const(consts: dict, patterns: list[str], what: str) -> int:
    hits = {k: v for k, v in consts.items() if any(re.fullmatch(p, k) for p in patterns)}
    assert hits, f"no C constant for {what} (looked for {patterns})"
    vals = set(hits.values())
    assert len(vals) == 1, f"{what}: conflicting C constants {hits}"
    return vals.pop()


V2 = r"AEGIS_(?:V2_)?"
C_VALUE_CHECKS = [  # (what, python value, C name patterns)
    ("magic", proto.MAGIC_V2, [V2 + "MAGIC"]), ("version", proto.VERSION_V2, [r"AEGIS_V2_VERSION"]),
    ("max joints", proto.MAX_JOINTS, [V2 + "MAX_JOINTS"]),
    ("max spheres", proto.MAX_SPHERES, [V2 + r"MAX_H?SPHERES"]), ("obs max", proto.OBS_MAX, [V2 + "OBS_MAX"]),
    ("mac len", proto.MAC_SIZE, [V2 + r"MAC_(?:LEN|SIZE)"]), ("key len", proto.KEY_SIZE, [V2 + r"KEY_(?:LEN|SIZE)"]),
    ("rec magic P", proto.REC_MAGIC_P, [V2 + "REC_MAGIC_P"]), ("rec magic U", proto.REC_MAGIC_U, [V2 + "REC_MAGIC_U"]),
    ("PSF has record", proto.PS_FLAG_HAS_POLICY_RECORD, [V2 + "PSF_HAS_POLICY_RECORD"]),
    ("PSF fault inj", proto.PS_FLAG_FAULT_INJECTION_ACTIVE, [V2 + "PSF_FAULT_INJECTION_ACTIVE"]),
    ("PSF payload", proto.PS_FLAG_PAYLOAD_DECLARED, [V2 + "PSF_PAYLOAD_DECLARED"]),
    ("PSF known", proto.KNOWN_HEADER_FLAGS[proto.MsgType.PLANT_STATE], [V2 + "PSF_KNOWN"]),
    ("OBSF twin U", proto.OBS_FLAG_TWIN_U, [V2 + "OBSF_TWIN_U"]),
    ("OBSF known", proto.KNOWN_HEADER_FLAGS[proto.MsgType.OBS], [V2 + "OBSF_KNOWN"]),
    ("sensor encoders", proto.SENSOR_ENCODERS, [V2 + "SENSOR_ENCODERS"]),
    ("sensor human", proto.SENSOR_HUMAN, [V2 + "SENSOR_HUMAN"]),
    ("sensor ft", proto.SENSOR_FORCE_TORQUE, [V2 + "SENSOR_FORCE_TORQUE"]),
    ("sensor known", proto.KNOWN_SENSOR_OK, [V2 + "SENSOR_KNOWN"]),
    ("rflags known", proto.KNOWN_RFLAGS, [V2 + "RF_KNOWN"]),
    ("clamp glow mask", proto.CLAMP_GLOW_REASONS, [V2 + r"REASONS_CLAMP_MASK"]),
    ("clamp upper", proto.CLAMP_UPPER, [V2 + "CLAMP_UPPER"]), ("clamp lower", proto.CLAMP_LOWER, [V2 + "CLAMP_LOWER"]),
    ("clamp sat", proto.CLAMP_TORQUE_SAT, [V2 + "CLAMP_TORQUE_SAT"]),
    ("clamp task", proto.CLAMP_TASK_ROW, [V2 + "CLAMP_TASK_ROW"]),
    ("out brake", proto.OUT_BRAKE_REQUEST, [V2 + "OUT_BRAKE_REQUEST"]), ("out sto", proto.OUT_STO, [V2 + "OUT_STO"]),
    ("out infeasible", proto.OUT_INFEASIBLE, [V2 + "OUT_INFEASIBLE"]),
    ("out ramp", proto.OUT_RECOVERY_RAMP, [V2 + "OUT_RECOVERY_RAMP"]),
    ("estop latch", int(proto.EstopAction.LATCH), [V2 + "ESTOP_ACTION_LATCH"]),
] + [(f"msg {t.name}", int(t), [V2 + rf"(?:MSG|MT)_{t.name}"]) for t in proto.MsgType] \
  + [(f"len {t.name}", proto.MSG_SIZE[t], [V2 + rf"LEN_{t.name}"]) for t in proto.MsgType] \
  + [(f"len {n}", proto.layout_size(n), [V2 + rf"LEN_{n.upper()}"]) for n in ("header", "hsphere", "policy_record")] \
  + [(f"robot {r.name}", int(r), [V2 + rf"ROBOT_{r.name}"]) for r in proto.RobotId] \
  + [(f"sphere {k.name}", int(k), [V2 + rf"(?:HK|SPHERE|KIND)_{k.name}"]) for k in proto.SphereKind] \
  + [(f"role {r.name}", int(r), [V2 + rf"ROLE_{r.name}"]) for r in proto.Role] \
  + [(f"stop {c.name}", int(c), [V2 + rf"STOP_{c.name}"]) for c in proto.StopCat] \
  + [(f"estop reason {r.name}", int(r), [V2 + rf"ESTOP_REASON_{r.name}"]) for r in proto.EstopReason] \
  + [(f"rflag {n}", 1 << i, [V2 + rf"RF_{n}"]) for i, n in enumerate(proto.RFLAG_NAMES)] \
  + [(f"state {s.name}", int(s), [V2 + rf"(?:STATE|ST)_{s.name}"]) for s in proto.State]


def assert_c_constants_match_python(consts: dict):
    for what, want, pats in C_VALUE_CHECKS:
        got = _find_const(consts, pats, what)
        assert got == want, f"{what}: C {got:#x} != py {want:#x}"
    for bit, name in proto.REASON_BITS.items():
        v = _find_const(consts, [V2 + rf"(?:REASON|RSN)_{name}(?:_BIT)?"], f"reason {name}")
        assert v in (bit, 1 << bit), f"reason {name}: C {v} is neither bit {bit} nor mask {1 << bit}"
    # reject causes: consecutive, in the status `rejects` key order, OK just below the first
    codes = [_find_const(consts, [V2 + rf"REJ_{k.upper()}"], f"reject {k}") for k in proto.REJECT_KEYS]
    assert codes == list(range(codes[0], codes[0] + len(codes))), f"REJ_* not consecutive in rejects order: {codes}"
    ok = [v for k, v in consts.items() if re.fullmatch(V2 + "REJ_OK", k)]
    assert ok and ok[0] == codes[0] - 1, f"REJ_OK must be the value just below REJ_LEN ({ok}, {codes[0]})"
    return codes[0] - 1


OFF_PREFIX = {"HDR": "header", "HS": "hsphere", "REC": "policy_record", "PS": "plant_state", "SC": "safe_cmd",
              "ES": "estop_latch", "OBS": "obs", "PR": "policy_reply"}


def assert_c_offset_defines_match_python(consts: dict) -> int:
    n = 0
    for k, v in consts.items():
        m = re.fullmatch(r"AEGIS_V2_OFF_([A-Z]+)_(\w+)", k)
        if not m:
            continue
        assert m.group(1) in OFF_PREFIX, f"{k}: unknown struct prefix"
        layout = OFF_PREFIX[m.group(1)]
        fld = C_FIELD_ALIAS.get(m.group(2).lower(), m.group(2).lower())
        offs = proto.layout_offsets(layout)
        assert fld in offs, f"{k}: no field {fld!r} in Python {layout}"
        assert v == offs[fld], f"{k} = {v} != py {offs[fld]}"
        n += 1
    return n


def gcc_check_offsets(header: Path, names: dict[str, str], structs, consts, tmp_path: Path, include_dirs=()):
    """Compile offsetof()/sizeof() asserts for every field with the real C compiler (independent of the parser)."""
    body = ["#include <stddef.h>", "#include <stdint.h>", f'#include "{header.name}"']
    for layout, cname in names.items():
        body.append(f"_Static_assert(sizeof({cname}) == {proto.layout_size(layout)}, \"{cname} size\");")
        offs = proto.layout_offsets(layout)
        for fld, _t, _d in structs[cname]:
            body.append(f"_Static_assert(offsetof({cname}, {fld}) == {offs[C_FIELD_ALIAS.get(fld, fld)]}, "
                        f"\"{cname}.{fld}\");")
    src = tmp_path / "sync_check.c"
    src.write_text("\n".join(body) + "\n")
    r = subprocess.run([GCC, "-std=c11", "-Wall", "-Werror", "-fsyntax-only", f"-I{header.parent}",
                        *[f"-I{d}" for d in include_dirs], str(src)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def c_runtime_probe(header: Path, tmp_path: Path, include_dirs=()) -> dict:
    """Compile and run a probe that asks the header's own name/priority/length functions."""
    code = f"""
#include <stdio.h>
#include "{header.name}"
int main(void) {{
    printf("{{\\"states\\":[");
    for (unsigned c = 0; c < 16; c++) printf("%s[\\"%s\\",%d]", c ? "," : "", aegis_v2_state_name(c),
                                             aegis_v2_state_priority(c));
    printf("],\\"reasons\\":[");
    for (unsigned b = 0; b < 32; b++) printf("%s\\"%s\\"", b ? "," : "", aegis_v2_reason_name(b));
    printf("],\\"rejects\\":[");
    for (int r = -1; r < 24; r++) printf("%s\\"%s\\"", r > -1 ? "," : "", aegis_v2_reject_name(r));
    printf("],\\"frame_len\\":[");
    for (unsigned t = 0; t < 8; t++) printf("%s%u", t ? "," : "", aegis_v2_frame_len(t));
    printf("]}}\\n");
    return 0;
}}
"""
    (tmp_path / "probe.c").write_text(code)
    exe = tmp_path / "probe"
    r = subprocess.run([GCC, "-std=c11", "-Wall", "-Werror", f"-I{header.parent}", *[f"-I{d}" for d in include_dirs],
                        "-o", str(exe), str(tmp_path / "probe.c")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return json.loads(subprocess.run([str(exe)], capture_output=True, text=True, check=True, timeout=10).stdout)


def assert_c_runtime_matches_python(probe: dict, rej_ok: int):
    states = probe["states"]
    assert [s[0] for s in states[:13]] == [s.name for s in sorted(proto.State)]
    assert all(s[0] == "UNKNOWN" for s in states[13:])
    by_prio = [name for name, _p in sorted(states[:13], key=lambda s: -s[1])]
    assert by_prio == [s.name for s in proto.STATE_PRIORITY], f"C priority order {by_prio}"
    assert len({p for _n, p in states[:13]}) == 13, "C state priorities must be distinct"
    assert probe["reasons"][:24] == [proto.REASON_BITS[b] for b in range(24)]
    assert all(r == "UNKNOWN" for r in probe["reasons"][24:])
    rej = probe["rejects"]                    # index 0 is code -1
    names = rej[rej_ok + 2: rej_ok + 2 + len(proto.REJECT_KEYS)]
    assert names == list(proto.REJECT_KEYS), names
    assert probe["frame_len"][1:6] == [proto.MSG_SIZE[t] for t in proto.MsgType], f"C frame_len {probe['frame_len']}"
    assert probe["frame_len"][0] == 0 and probe["frame_len"][6:] == [0, 0]


def check_proto_header(header: Path, tmp_path: Path, include_dirs=()) -> dict:
    """Everything that can be checked from shared/aegis_proto_v2.h alone. Returns a small summary."""
    text = header.read_text()
    pp = c_preprocess(header, include_dirs)
    structs, consts = c_structs(pp), c_int_constants(pp)
    names = assert_c_layouts_match_python(structs, consts)
    rej_ok = assert_c_constants_match_python(consts)
    n_off = assert_c_offset_defines_match_python(consts)
    gcc_check_offsets(header, names, structs, consts, tmp_path, include_dirs)
    for _layout, cname in names.items():
        assert re.search(rf"_Static_assert\s*\(\s*sizeof\s*\(\s*{cname}\s*\)", text), f"{cname}: no size assert"
    assert re.search(r"_Static_assert\s*\(\s*__BYTE_ORDER__\s*==\s*__ORDER_LITTLE_ENDIAN__", text), \
        "contract §0.5: byte-order _Static_assert missing"
    probe = None
    if "aegis_v2_state_priority" in text:
        probe = c_runtime_probe(header, tmp_path, include_dirs)
        assert_c_runtime_matches_python(probe, rej_ok)
    return {"structs": names, "offset_defines": n_off, "runtime_probe": probe is not None, "rej_ok": rej_ok}


# ---------------------------------------------------------------- reference header (parser self-test)
# TEST DOUBLE (contract §10.3)
def render_reference_header() -> str:
    """TEST DOUBLE (contract §10.3): a C rendering of the Python tables in qnx-core's naming scheme (X-macro lists,
    AEGIS_ST_/AEGIS_RSN_/AEGIS_REJ_ enums, AEGIS_V2_OFF_ defines, name functions). It exists only to prove the
    parser, gcc and probe path catch drift; it is never shipped. The real header is checked by the same code."""
    ctype = {"B": "uint8_t", "H": "uint16_t", "I": "uint32_t", "Q": "uint64_t", "f": "float", "s": "uint8_t"}
    tname = {k: f"ref_{k}_t" for k in proto.LAYOUTS}
    L = ["#include <stdint.h>", "#include <stddef.h>",
         "_Static_assert(__BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__, \"le\");",
         f"#define AEGIS_V2_MAGIC 0x{proto.MAGIC_V2:08X}u", "#define AEGIS_V2_VERSION 2u",
         "#define AEGIS_V2_MAX_JOINTS 8", "#define AEGIS_V2_MAX_HSPHERES 16", "#define AEGIS_V2_OBS_MAX 48",
         "#define AEGIS_V2_MAC_LEN 16", "#define AEGIS_V2_KEY_LEN 32"]
    for what, want, pats in C_VALUE_CHECKS:
        name = re.sub(r"\(\?:([A-Z]+)\|[^)]*\)", r"\1", pats[0]).replace(V2, "AEGIS_V2_").replace("?", "")
        name = name.replace("(", "").replace(")", "").replace("H_SPHERES", "HSPHERES").replace("|SIZE", "")
        if name.startswith("AEGIS_V2_STATE_") or f"#define {name} " in "\n".join(L):
            continue
        L.append(f"#define {name} {want}u")
    L.append("#define AEGIS_V2_STATE_LIST(X) " + " ".join(
        f"X({int(s)}, {s.name}, {len(proto.STATE_PRIORITY) - 1 - proto.STATE_PRIORITY.index(s)})"
        for s in sorted(proto.State)))
    L.append("enum aegis_v2_state {\n#define XS(c, n, p) AEGIS_ST_##n = c,\nAEGIS_V2_STATE_LIST(XS)\n#undef XS\n"
             "AEGIS_ST_COUNT = 13 };")
    L.append("#define AEGIS_V2_REASON_LIST(X) " + " ".join(f"X({b}, {n})" for b, n in proto.REASON_BITS.items()))
    L.append("enum aegis_v2_reason_bit {\n#define XR(b, n) AEGIS_RSN_##n = b,\nAEGIS_V2_REASON_LIST(XR)\n#undef XR\n"
             "AEGIS_RSN_COUNT = 24 };")
    L.append("#define AEGIS_V2_REJECT_LIST(X) " + " ".join(f"X({k.upper()}, {k})" for k in proto.REJECT_KEYS))
    L.append("enum aegis_v2_reject { AEGIS_REJ_OK = -1,\n#define XJ(E, s) AEGIS_REJ_##E,\n"
             "AEGIS_V2_REJECT_LIST(XJ)\n#undef XJ\nAEGIS_REJ_COUNT };")
    for layout in ("header", "hsphere", "policy_record", "plant_state", "safe_cmd", "estop_latch", "obs",
                   "policy_reply"):
        L.append("typedef struct __attribute__((packed)) {")
        for f, code, cnt in proto.LAYOUTS[layout]:
            t = tname[code] if code in proto.LAYOUTS else ctype[code]
            dim = "[AEGIS_V2_MAX_JOINTS]" if cnt == proto.MAX_JOINTS else (f"[{cnt}]" if cnt > 1 else "")
            L.append(f"    {t} {PY_FIELD_ALIAS.get(f, f)}{dim}; /* comment; with ; inside */")
        L.append(f"}} {tname[layout]};")
        L.append(f"_Static_assert(sizeof({tname[layout]}) == {proto.layout_size(layout)}, \"size\");")
    pre = {v: k for k, v in OFF_PREFIX.items()}
    for layout, offs in ((lay, proto.layout_offsets(lay)) for lay in OFF_PREFIX.values()):
        for f, off in offs.items():
            L.append(f"#define AEGIS_V2_OFF_{pre[layout]}_{PY_FIELD_ALIAS.get(f, f).upper()} {off}")
    L.append("static inline const char *aegis_v2_state_name(unsigned c) { switch (c) {\n"
             "#define XN(c, n, p) case c: return #n;\nAEGIS_V2_STATE_LIST(XN)\n#undef XN\n"
             "default: return \"UNKNOWN\"; } }")
    L.append("static inline int aegis_v2_state_priority(unsigned c) { switch (c) {\n"
             "#define XP(c, n, p) case c: return p;\nAEGIS_V2_STATE_LIST(XP)\n#undef XP\ndefault: return -1; } }")
    L.append("static inline const char *aegis_v2_reason_name(unsigned b) { switch (b) {\n"
             "#define XRN(b, n) case b: return #n;\nAEGIS_V2_REASON_LIST(XRN)\n#undef XRN\n"
             "default: return \"UNKNOWN\"; } }")
    L.append("static inline const char *aegis_v2_reject_name(int r) { switch (r) {\n"
             "#define XJN(E, s) case AEGIS_REJ_##E: return #s;\nAEGIS_V2_REJECT_LIST(XJN)\n#undef XJN\n"
             "default: return \"ok\"; } }")
    L.append("static inline unsigned aegis_v2_frame_len(unsigned t) { switch (t) { "
             + " ".join(f"case {int(t)}: return {proto.MSG_SIZE[t]};" for t in proto.MsgType)
             + " default: return 0; } }")
    return "\n".join(L) + "\n"


def test_v2_c_checks_on_reference_header(tmp_path):
    hdr = tmp_path / "ref_proto_v2.h"
    hdr.write_text(render_reference_header())
    summary = check_proto_header(hdr, tmp_path)
    assert summary["runtime_probe"] and summary["offset_defines"] == sum(
        len(proto.layout_offsets(lay)) for lay in OFF_PREFIX.values())


@pytest.mark.parametrize("mutation", [
    ("    float ood_score;", "    uint32_t ood_score;"),                          # type change, same size
    ("    uint32_t infer_us;", "    uint16_t infer_us;"),                         # shifted field
    ("X(11, RECOVERY,", "X(13, RECOVERY,"),                                      # state code
    ("X(4, FAILOVER, ", "X(4, FAILOVER, 99"),                                    # state priority
    ("X(16, INFEASIBLE)", "X(17, INFEASIBLE)"),                                  # reason bit
    ("X(SEQ_JUMP, seq_jump) X(NONFINITE, nonfinite)", "X(NONFINITE, nonfinite) X(SEQ_JUMP, seq_jump)"),  # order
    ("#define AEGIS_V2_OFF_SC_TICK 56", "#define AEGIS_V2_OFF_SC_TICK 57"),
    ("#define AEGIS_V2_PSF_KNOWN 7u", "#define AEGIS_V2_PSF_KNOWN 15u"),
    ("case 3: return 64;", "case 3: return 65;"),
], ids=["type", "shift", "state_code", "priority", "reason", "reject_order", "off_define", "flags", "frame_len"])
def test_v2_c_checks_catch_drift(tmp_path, mutation):
    old, new = mutation
    text = render_reference_header()
    assert old in text, old
    hdr = tmp_path / "ref_proto_v2.h"
    hdr.write_text(text.replace(old, new, 1))
    with pytest.raises(AssertionError):
        check_proto_header(hdr, tmp_path)


def test_v2_c_header_matches_python_when_present(tmp_path):
    """shared/aegis_proto_v2.h is qnx-core's (contract §3). Until the qnx-core merge it is absent on this branch;
    the Python side is then held to the contract tables above and this test warns loudly."""
    if not PROTO_V2_H.exists():
        pytest.fail(f"{PROTO_V2_H.relative_to(ROOT)} not in tree yet (qnx-core merge pending): C<->Python v2 "
                      "layout sync NOT exercised in this run; contract<->Python sync was."
                    + ' [integrator: after the qnx-core merge a missing C file is a failure, not a warning]')
    summary = check_proto_header(PROTO_V2_H, tmp_path)
    assert summary["runtime_probe"], "aegis_v2_state_priority()/name functions expected in the header"


def check_vectors_json(path: Path):
    data = json.loads(path.read_text())
    gv = proto.golden_vectors()
    got = {k: v for k, v in data.items() if not k.startswith("_")}
    assert set(got) == set(gv), set(got) ^ set(gv)
    for name, entry in got.items():
        key, frame = gv[name]
        assert entry["key_hex"] == key.hex(), name
        assert entry["frame_hex"] == frame.hex(), f"{name}: C frame differs from Python"


def test_v2_c_vectors_match_python_when_present():
    if not VECTORS_JSON.exists():
        pytest.fail(f"{VECTORS_JSON.relative_to(ROOT)} not in tree yet (qnx-core merge pending): C-generated "
                      "golden frames NOT compared in this run."
                    + ' [integrator: after the qnx-core merge a missing C file is a failure, not a warning]')
    check_vectors_json(VECTORS_JSON)


# ---------------------------------------------------------------- differential: aegis_v2_check (C) vs open_ (Py)
SHIM_C = r"""
#include "aegis_wire.h"
int shim_check(unsigned t, const uint8_t *key, const void *f, size_t len, unsigned n, unsigned robot) {
    return aegis_v2_check(t, key, f, len, n, robot);
}
int shim_seal(unsigned t, const uint8_t *key, void *buf, size_t len) { return aegis_v2_seal(t, key, buf, len); }
const char *shim_reject_name(int r) { return aegis_v2_reject_name(r); }
"""


def build_wire_shim(tmp_path: Path, include_dirs) -> "ctypes.CDLL":
    import ctypes
    (tmp_path / "shim.c").write_text(SHIM_C)
    so = tmp_path / "libwire_shim.so"
    r = subprocess.run([GCC, "-std=c11", "-O1", "-Wall", "-shared", "-fPIC", *[f"-I{d}" for d in include_dirs],
                        "-o", str(so), str(tmp_path / "shim.c"), "-lm"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    lib = ctypes.CDLL(str(so))
    lib.shim_check.argtypes = [ctypes.c_uint, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint,
                               ctypes.c_uint]
    lib.shim_seal.argtypes = [ctypes.c_uint, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t]
    lib.shim_reject_name.restype = ctypes.c_char_p
    return lib


def _c_check(lib, t, key, frame):
    import ctypes
    buf = ctypes.create_string_buffer(bytes(frame), len(frame))
    rc = lib.shim_check(int(t), key, buf, len(frame), 0, 0)
    return lib.shim_reject_name(rc).decode()


def _py_check(t, key, frame):
    try:
        proto.open_(t, key, frame)
        return "ok"
    except proto.ProtoError as e:
        return e.reason


def python_only_rule(t, frame) -> str | None:
    """Rules aegis_proto enforces that aegis_wire.h's stateless check (snapshot of 2026-12-15) does not.
    Each is filed in docs/mega/requests/proto-py.md; anything else that differs is drift and fails."""
    h = proto.Header.unpack(frame)
    if h.robot_id not in proto.ROBOT_NAMES or proto.ROBOT_N[proto.RobotId(h.robot_id)] != h.n_joints:
        return "robot_id/n consistency without an expected robot"
    if t in proto.EPOCH_ZERO_TYPES and h.epoch != 0:
        return "epoch must be 0"
    m = proto.UNPACK[t](frame)
    if t == proto.MsgType.SAFE_CMD:
        if any(c & ~proto.KNOWN_CLAMP_BITS for c in m.clamp) or m.out_flags & ~proto.KNOWN_OUT_FLAGS \
                or m.reasons & ~proto.KNOWN_REASONS or m.state not in proto.STATE_NAMES_V2 \
                or m.role not in (1, 2) or m.stop_cat not in (0, 1, 2, 3):
            return "SAFE_CMD enum/bit ranges"
    # ESTOP reason range: enforced by C too since the integrator merge (aegis_v2_padding_ok), so no longer
    # a Python-only rule.
    if t == proto.MsgType.POLICY_REPLY:
        rec = proto.unpack_policy_record(m.policy_record)
        if rec.n_joints != h.n_joints:
            return "POLICY_REPLY record n_joints"
    return None


def differential_corpus(seed=2026, per_type=3000):
    """(type, key, frame) triples: golden frames, random valid frames, and single/multi-byte mutations, both
    resealed (so the structural rule decides) and not resealed (so the MAC decides)."""
    import importlib
    gen = importlib.import_module("test_proto_v2")
    rng = __import__("random").Random(seed)
    key = bytes(range(32))
    for t in proto.MsgType:
        base = []
        for _ in range(per_type // 6):
            base.append(proto.pack_sealed(gen.rand_msg(rng, t), key))
        for _ in range(per_type):
            frame = bytearray(rng.choice(base))
            for _k in range(rng.choice([1, 1, 1, 2, 3])):
                i = rng.randrange(len(frame) - 16)
                frame[i] = rng.choice([0, 1, 2, 0x7F, 0x80, 0xFF, rng.randrange(256)])
            if rng.random() < 0.15:
                frame = frame[:rng.randrange(len(frame))] if rng.random() < 0.5 else frame + bytes(rng.randrange(1, 9))
            elif rng.random() < 0.85:
                frame[-16:] = proto.mac16(key, bytes(frame[:-16]))
            yield t, key, bytes(frame)
        for frame in base:
            yield t, key, frame


def run_differential(lib) -> tuple[int, dict, list]:
    n, classes, drift = 0, {}, []
    for t, key, frame in differential_corpus():
        n += 1
        c, p = _c_check(lib, t, key, frame), _py_check(t, key, frame)
        if c == p:
            continue
        # a Python-only rule explains the difference only if C accepted, or C rejected at a *later* stage of the
        # §3.9 order (MAC before padding etc.; estop_mac is the MAC stage of ESTOP_LATCH)
        stage = {k: i for i, k in enumerate(proto.REJECT_KEYS)}
        stage["estop_mac"] = stage["mac"]
        later = c == "ok" or (c in stage and p in stage and stage[c] > stage[p])
        rule = python_only_rule(t, frame) if later and len(frame) == proto.MSG_SIZE[t] else None
        if rule:
            classes[rule] = classes.get(rule, 0) + 1
        else:
            drift.append((t.name, c, p, frame.hex()[:96]))
    return n, classes, drift


def test_v2_c_wire_check_agrees_with_python_when_present(tmp_path):
    if not (SRC_V2 / "aegis_wire.h").exists() or not PROTO_V2_H.exists():
        pytest.fail("qnx_target/src/v2/aegis_wire.h not in tree yet (qnx-core merge pending): C<->Python "
                      "receive-rule differential NOT exercised in this run."
                    + ' [integrator: after the qnx-core merge a missing C file is a failure, not a warning]')
    lib = build_wire_shim(tmp_path, [SRC_V2, PROTO_V2_H.parent])
    key, frame = proto.golden_vectors()["SAFE_CMD"]
    import ctypes
    buf = ctypes.create_string_buffer(frame[:-16] + bytes(16), len(frame))
    assert lib.shim_seal(2, key, buf, len(frame)) == 0 and buf.raw == frame, "C seal != Python seal"
    n, classes, drift = run_differential(lib)
    assert not drift, f"{len(drift)} of {n} frames decided differently by C and Python, e.g. {drift[:5]}"


# ---------------------------------------------------------------- params block <-> aegis_params_v2.h
# Python key -> (C macro, factor to SI). Counts use factor None (exact integer compare).
C_PARAM_DEFINES = {
    "DT": ("AEGIS_P2_DT_S", 1), "LATENCY": ("AEGIS_P2_LATENCY_MS_DEFAULT", 1e-3),
    "WATCHDOG": ("AEGIS_P2_WATCHDOG_MS_DEFAULT", 1e-3), "T_T": ("AEGIS_P2_T_T_S", 1),
    "D_MIN_HEAD": ("AEGIS_P2_D_MIN_HEAD_M", 1), "D_MIN_BODY": ("AEGIS_P2_D_MIN_BODY_M", 1),
    "D_MIN_PROBE_CONTACT_OK": ("AEGIS_P2_D_MIN_PROBE_OK_M", 1), "D_STOP": ("AEGIS_P2_D_STOP_M", 1),
    "D_SLOW": ("AEGIS_P2_D_SLOW_M", 1), "T_STOP": ("AEGIS_P2_T_STOP_S", 1),
    "SSM_RESUME_MARGIN": ("AEGIS_P2_SSM_RESUME_MARGIN_M", 1), "SSM_RESUME_HOLD": ("AEGIS_P2_SSM_RESUME_MS", 1e-3),
    "F_SOFT": ("AEGIS_P2_F_SOFT_N", 1), "F_HARD": ("AEGIS_P2_F_HARD_N", 1), "F_HARD_DWELL": ("AEGIS_P2_F_HARD_MS", 1e-3),
    "K_F": ("AEGIS_P2_K_F", 1), "F_CLEAR": ("AEGIS_P2_F_CLEAR_N", 1), "F_CLEAR_HOLD": ("AEGIS_P2_F_CLEAR_MS", 1e-3),
    "FORCE_RETRACT": ("AEGIS_P2_FORCE_RETRACT_M", 1), "T_S": ("AEGIS_P2_T_S_S", 1),
    "SS1_DONE_DQ": ("AEGIS_P2_SS1_DONE_DQ", 1), "SS1_MAX": ("AEGIS_P2_SS1_MAX_MS", 1e-3),
    "STO_DQ": ("AEGIS_P2_ESTOP_STO_DQ", 1), "STO_TIMEOUT": ("AEGIS_P2_ESTOP_STO_MS", 1e-3),
    "RECOVERY_RAMP": ("AEGIS_P2_RECOVERY_RAMP_MS", 1e-3), "POLICY_FAULT_CLEAR": ("AEGIS_P2_POLICY_FAULT_CLEAR_MS", 1e-3),
    "ESTOP_RESET_WINDOW": ("AEGIS_P2_RESET_ENABLE_WINDOW_MS", 1e-3),
    "SENSOR_NO_STATE": ("AEGIS_P2_SENSOR_NOSTATE_MS", 1e-3), "SENSOR_CLEAR": ("AEGIS_P2_SENSOR_CLEAR_MS", 1e-3),
    "SESSION_SWITCH": ("AEGIS_P2_SESSION_SWITCH_MS", 1e-3), "PLAUS_Q_MARGIN": ("AEGIS_P2_Q_HARD_MARGIN", 1),
    "PLAUS_DQ_FACTOR": ("AEGIS_P2_DQ_FACTOR", 1), "PLAUS_STEP_SLACK": ("AEGIS_P2_DQ_JUMP_EXTRA", 1),
    "HANG": ("AEGIS_P2_HANG_MS_DEFAULT", 1e-3), "BIND_FAIL_EXIT": ("AEGIS_P2_BIND_DEADLINE_MS", 1e-3),
    "DEADLINE_MISS": ("AEGIS_P2_DEADLINE_MISS_US", 1e-6), "LOCKSTEP_TOL": ("AEGIS_P2_LOCKSTEP_TOL_NM", 1),
    "ROW_HORIZON": ("AEGIS_P2_ROW_HORIZON_M", 1),
    "TASK_ROWS_MAX": ("AEGIS_P2_MAX_ROWS", None), "RECOVERY_FRESH": ("AEGIS_P2_RECOVERY_FRESH", None),
    "SENSOR_FAULT_CONSEC": ("AEGIS_P2_SENSOR_BAD_STREAK", None), "SEQ_JUMP_MAX": ("AEGIS_P2_SEQ_JUMP_MAX", None),
    "POLICY_STALE_MAX": ("AEGIS_P2_POLICY_STALE_SEQ", None), "DRAIN_MAX": ("AEGIS_P2_MAX_DRAIN", None),
}
# C defines that are not a V2_FLOATS/V2_COUNTS entry but are checked against another Python value
C_PARAM_EXTRA = {
    "AEGIS_P2_LATENCY_MS_MIN": lambda: P.LATENCY_RANGE[0] * 1e3, "AEGIS_P2_LATENCY_MS_MAX": lambda: P.LATENCY_RANGE[1] * 1e3,
    "AEGIS_P2_WATCHDOG_MS_MIN": lambda: P.WATCHDOG_RANGE[0] * 1e3,
    "AEGIS_P2_WATCHDOG_MS_MAX": lambda: P.WATCHDOG_RANGE[1] * 1e3,
    "AEGIS_P2_T_EFF_DT_FACTOR": lambda: 2.0, "AEGIS_P2_T_EFF_L_FACTOR": lambda: 1.5,   # == P.t_eff() formula, below
    "AEGIS_P2_LIE_FF": lambda: P.LIE_FF,
}
# Python-side constants that are plantd/policy/UI concerns, not QNX shield params (listed so additions are explicit)
PY_ONLY = {"T_EFF", "D_MIN_CONTACT_OK", "POLICY_PERIOD", "SAFE_CMD_FRESH", "BRAKE_VISCOUS", "BRAKE_COULOMB_FRAC",
           "W_HEAD", "W_STAFF", "W_BODY", "PAYLOAD_CMD_MAX", "ACK_WINDOW", "HILDRETH_SWEEPS", "MAX_SPHERES",
           "STATUS_MAX", "CMD_MAX_LEN", "ESTOP_TICKS"}


def _brace_list(text: str, name: str) -> list[float]:
    m = re.search(rf"#\s*define\s+{name}\s+\{{([^}}]*)\}}", text)
    assert m, f"{name} not found"
    return [float(x) for x in m.group(1).split(",")]


def check_params_header(header: Path, include_dirs=()):
    text = _strip_c(header.read_text())
    pp = c_preprocess(header, [header.parent, *include_dirs])
    structs, consts, floats = c_structs(pp), c_int_constants(pp), c_float_constants(pp)
    cands = [n for n in structs if n in ("aegis_params_block_t", "aegis_params_v2_t")]
    assert len(cands) == 1, f"params block struct not found ({list(structs)})"
    size, rows = c_layout(structs, consts, cands[0])
    assert [(f, C_SCALAR[t][0], n) for f, t, n, _o in rows] == list(P.PARAMS_V2_LAYOUT), \
        f"{cands[0]} fields/order/types differ from PARAMS_V2_LAYOUT"
    assert size == P.PARAMS_V2_SIZE, f"C {size} != py {P.PARAMS_V2_SIZE}"
    for key, (macro, factor) in C_PARAM_DEFINES.items():
        assert macro in floats or macro in consts, f"{macro} missing"
        if factor is None:
            assert consts[macro] == P.V2_COUNTS[key], f"{macro}: C {consts[macro]} != py {P.V2_COUNTS[key]}"
        else:
            c = floats[macro] * factor
            assert c == pytest.approx(P.V2_FLOATS[key], rel=1e-12, abs=0), f"{macro}: C {c} != py {P.V2_FLOATS[key]}"
    for macro, want in C_PARAM_EXTRA.items():
        assert floats.get(macro) == pytest.approx(want(), rel=1e-12), f"{macro}: C {floats.get(macro)} != py {want()}"
    assert P.t_eff() == max(floats["AEGIS_P2_T_EFF_DT_FACTOR"] * P.V2_FLOATS["DT"],
                            floats["AEGIS_P2_T_EFF_L_FACTOR"] * P.V2_FLOATS["LATENCY"])
    assert _brace_list(text, "AEGIS_P2_KP_INIT")[:7] == list(P.KP_HOLD)
    assert _brace_list(text, "AEGIS_P2_KD_INIT")[:7] == list(P.KD_HOLD)
    mapped = {m for m, _f in C_PARAM_DEFINES.values()} | set(C_PARAM_EXTRA) | {"AEGIS_P2_KP_INIT", "AEGIS_P2_KD_INIT"}
    unmapped = sorted(k for k in re.findall(r"#\s*define\s+(AEGIS_P2_\w+)", text) if k not in mapped)
    assert not unmapped, f"C params without a Python mirror (add to aegis_params + C_PARAM_DEFINES): {unmapped}"
    assert set(P.V2_FLOATS) | set(P.V2_COUNTS) == set(C_PARAM_DEFINES) | PY_ONLY, \
        (set(P.V2_FLOATS) | set(P.V2_COUNTS)) ^ (set(C_PARAM_DEFINES) | PY_ONLY)
    # gcc agrees on the block size and that the header compiles at all
    return cands[0]


# TEST DOUBLE (contract §10.3)
def render_reference_params_header() -> str:
    """TEST DOUBLE (contract §10.3): C rendering of the Python params tables in qnx-core's naming (parser test)."""
    ct = {"B": "uint8_t", "H": "uint16_t", "I": "uint32_t", "f": "float", "d": "double"}
    out = ["#include <stdint.h>"]
    for key, (macro, factor) in C_PARAM_DEFINES.items():
        v = P.V2_COUNTS[key] if factor is None else P.V2_FLOATS[key] / factor
        out.append(f"#define {macro} {round(v, 9)!r}" if factor is not None else f"#define {macro} {v}u")
    out += [f"#define {m} {round(f(), 9)!r}" for m, f in C_PARAM_EXTRA.items()]
    out.append("#define AEGIS_P2_KP_INIT { " + ", ".join(str(int(x)) for x in P.KP_HOLD) + ", 20 }")
    out.append("#define AEGIS_P2_KD_INIT { " + ", ".join(str(int(x)) for x in P.KD_HOLD) + ", 2 }")
    out.append("typedef struct __attribute__((packed)) {")
    out += [f"    {ct[c]} {f}{'[AEGIS_V2_MAX_JOINTS]' if n == 8 else ''};" for f, c, n in P.PARAMS_V2_LAYOUT]
    out.append("} aegis_params_block_t;")
    out.append(f"_Static_assert(sizeof(aegis_params_block_t) == {P.PARAMS_V2_SIZE}, \"params block size\");")
    return "#define AEGIS_V2_MAX_JOINTS 8\n" + "\n".join(out) + "\n"


def _gcc_compiles(header: Path, include_dirs=()) -> subprocess.CompletedProcess:
    # the translation unit is fed on stdin so nothing is written next to a checked-in header (integrator: the old
    # version left shared/_compile_aegis_params_v2.c in the tree)
    return subprocess.run([GCC, "-std=c11", "-Wall", "-Werror", "-fsyntax-only", f"-I{header.parent}",
                           *[f"-I{d}" for d in include_dirs], "-x", "c", "-"],
                          input=f'#include "{header.name}"\nint aegis_sync_dummy;\n', capture_output=True, text=True)


def test_v2_params_checks_on_reference(tmp_path):
    hdr = tmp_path / "ref_params_v2.h"
    hdr.write_text(render_reference_params_header())
    check_params_header(hdr)
    assert _gcc_compiles(hdr).returncode == 0
    for old, new in [("#define AEGIS_P2_F_HARD_N 35.0", "#define AEGIS_P2_F_HARD_N 36.0"),
                     ("    double delta;\n    double payload_declared_kg;",
                      "    double payload_declared_kg;\n    double delta;"),
                     ("#define AEGIS_P2_HANG_MS_DEFAULT 20.0", "#define AEGIS_P2_HANG_MS_DEFAULT 25.0"),
                     ("#define AEGIS_P2_MAX_DRAIN 64u", "#define AEGIS_P2_MAX_DRAIN 64u\n#define AEGIS_P2_NEW_THING 1")]:
        text = render_reference_params_header()
        assert old in text, old
        hdr.write_text(text.replace(old, new))
        with pytest.raises(AssertionError):
            check_params_header(hdr)


def test_v2_params_header_matches_python_when_present():
    present = [p for p in PARAMS_V2_H_CANDIDATES if p.exists()]
    if not present:
        pytest.fail("aegis_params_v2.h not in tree yet (qnx-core merge pending): params block sync NOT "
                      "exercised in this run."
                    + ' [integrator: after the qnx-core merge a missing C file is a failure, not a warning]')
    assert len(present) == 1, f"two aegis_params_v2.h copies: {present}"
    r = _gcc_compiles(present[0])
    assert r.returncode == 0, f"{present[0]} does not compile:\n{r.stderr}"
    check_params_header(present[0])
