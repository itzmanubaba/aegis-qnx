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
    for path in list(SRC.glob("*")) + list((ROOT / "qnx_target" / "compat").glob("*")):
        text = path.read_text()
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


# ---------------------------------------------------------------- C header parser (for shared/aegis_proto_v2.h)
C_SCALAR = {"uint8_t": ("B", 1), "int8_t": ("b", 1), "char": ("B", 1), "uint16_t": ("H", 2), "int16_t": ("h", 2),
            "uint32_t": ("I", 4), "int32_t": ("i", 4), "uint64_t": ("Q", 8), "int64_t": ("q", 8),
            "float": ("f", 4), "double": ("d", 8)}


def _strip_c(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    return re.sub(r"//[^\n]*", " ", text)


def c_int_constants(text: str) -> dict[str, int]:
    """All integer #defines and enum constants (implicit enum increments handled)."""
    text = _strip_c(text)
    raw = dict(re.findall(r"^\s*#\s*define\s+(\w+)\s+(.+?)\s*$", text, re.M))
    out: dict[str, int] = {}

    def ev(expr: str):
        e = re.sub(r"(?<=[0-9a-fA-F])[uUlL]+\b", "", expr.strip())
        e = re.sub(r"\(\s*(uint\d+_t|int\d+_t|unsigned|int)\s*\)", "", e)
        for _ in range(5):
            e = re.sub(r"\b[A-Za-z_]\w*\b", lambda m: str(out[m.group(0)]) if m.group(0) in out else m.group(0), e)
        if not re.fullmatch(r"[\s0-9a-fA-FxX()+\-*/<>|&~]*", e) or not e.strip():
            return None
        try:
            return int(eval(e.replace("/", "//"), {"__builtins__": {}}))   # digits/operators only (checked)
        except Exception:
            return None
    for _ in range(3):
        for k, v in raw.items():
            if k not in out:
                val = ev(v)
                if val is not None:
                    out[k] = val
    for body in re.findall(r"\benum\b[^{;]*\{(.*?)\}", text, re.S):
        nxt = 0
        for item in body.split(","):
            item = item.strip()
            if not item:
                continue
            if "=" in item:
                k, v = (s.strip() for s in item.split("=", 1))
                val = ev(v)
                if val is None:
                    continue
            else:
                k, val = item, nxt
            out[k] = val
            nxt = val + 1
    return out


def c_structs(text: str) -> dict[str, list[tuple[str, str, int]]]:
    """typedef'd structs -> [(field, ctype, count)], in declaration order."""
    text = _strip_c(text)
    out = {}
    for body, name in re.findall(r"typedef\s+struct\s*(?:__attribute__\s*\(\(\s*\w+\s*\)\)\s*)?\w*\s*\{(.*?)\}"
                                 r"\s*(?:__attribute__\s*\(\(\s*\w+\s*\)\)\s*)?(\w+)\s*;", text, re.S):
        fields = []
        for decl in body.split(";"):
            decl = " ".join(decl.split())
            if not decl:
                continue
            m = re.fullmatch(r"(?:const\s+)?(?:struct\s+)?(\w+)\s+(\w+)((?:\s*\[\s*[\w\s*+()]+\s*\])*)", decl)
            assert m, f"{name}: unparsed field {decl!r}"
            dims = re.findall(r"\[\s*([\w\s*+()]+?)\s*\]", m.group(3))
            fields.append((m.group(2), m.group(1), dims))
        out[name] = fields
    return out


def c_layout(structs, consts, name) -> tuple[int, list[tuple[str, str, int, int]]]:
    """-> (size, [(field, ctype, count, offset)]) for a packed struct (nested typedefs resolved)."""
    off, rows = 0, []
    for fld, ctype, dims in structs[name]:
        cnt = 1
        for d in dims:
            val = c_int_constants(f"#define __X ({d})\n" + "".join(f"#define {k} {v}\n" for k, v in consts.items()))
            cnt *= val["__X"]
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


def match_c_structs(structs, consts) -> dict[str, str]:
    """Python layout name -> C typedef name, by a field only that message has."""
    found = {}
    for layout, sig in SIGNATURE.items():
        hits = [n for n, f in structs.items() if any(x[0] == sig for x in f)]
        assert len(hits) == 1, f"{layout}: expected exactly one C struct with field {sig!r}, got {hits}"
        found[layout] = hits[0]
    rec_t = found["policy_record"]
    hits = [n for n, f in structs.items() if n not in found.values() and [x[1] for x in f][1:2] == [rec_t]
            and len(f) == 3]
    assert len(hits) == 1, f"policy_reply: expected one struct (hdr, policy_record, mac), got {hits}"
    found["policy_reply"] = hits[0]
    return found


PY_TO_C_CODE = {"B": "B", "H": "H", "I": "I", "Q": "Q", "f": "f", "s": "B"}


def assert_c_layouts_match_python(header_text: str):
    structs, consts = c_structs(header_text), c_int_constants(header_text)
    names = match_c_structs(structs, consts)
    for layout, cname in names.items():
        size, rows = c_layout(structs, consts, cname)
        assert size == proto.layout_size(layout), f"{cname}: C size {size} != py {proto.layout_size(layout)}"
        py = proto.LAYOUTS[layout]
        assert [r[0] for r in rows] == [f for f, _c, _n in py], f"{cname}: field names/order differ"
        offs = proto.layout_offsets(layout)
        for (fld, ctype, cnt, off), (_f, code, pcnt) in zip(rows, py):
            assert off == offs[fld], f"{cname}.{fld}: C offset {off} != py {offs[fld]}"
            assert cnt == pcnt, f"{cname}.{fld}: C count {cnt} != py {pcnt}"
            if code in proto.LAYOUTS:
                assert ctype == names[code], f"{cname}.{fld}: type {ctype} != {names[code]}"
            else:
                assert C_SCALAR[ctype][0] == PY_TO_C_CODE[code], f"{cname}.{fld}: {ctype} vs py {code}"
    # explicit _Static_asserts in the header must agree with Python (and so with gcc, see compile test)
    for t, n in re.findall(r"_Static_assert\s*\(\s*sizeof\s*\(\s*(\w+)\s*\)\s*==\s*(\d+)", header_text):
        inv = {v: k for k, v in names.items()}
        if t in inv:
            assert int(n) == proto.layout_size(inv[t]), t
    return names, consts


def _find_const(consts: dict, patterns: list[str], what: str) -> int:
    hits = {k: v for k, v in consts.items() if any(re.fullmatch(p, k) for p in patterns)}
    assert hits, f"no C constant for {what} (looked for {patterns})"
    vals = set(hits.values())
    assert len(vals) == 1, f"{what}: conflicting C constants {hits}"
    return vals.pop()


def assert_c_constants_match_python(consts: dict):
    P2 = r"AEGIS_(?:V2_|PROTO_V2_)?"
    assert _find_const(consts, [P2 + r"MAGIC(?:_V2)?"], "magic") == proto.MAGIC_V2
    assert _find_const(consts, [P2 + r"REC_MAGIC_P", P2 + r"REC(?:ORD)?_MAGIC_P\w*"], "rec magic P") == \
        proto.REC_MAGIC_P
    assert _find_const(consts, [P2 + r"REC_MAGIC_U", P2 + r"REC(?:ORD)?_MAGIC_U\w*"], "rec magic U") == \
        proto.REC_MAGIC_U
    assert _find_const(consts, [r"AEGIS_MAX_JOINTS"], "AEGIS_MAX_JOINTS") == proto.MAX_JOINTS
    for t in proto.MsgType:
        assert _find_const(consts, [P2 + rf"(?:MSG|MT|MSG_TYPE)_{t.name}"], f"msg type {t.name}") == int(t)
    for s in proto.State:
        assert _find_const(consts, [P2 + rf"(?:STATE|ST)_{s.name}"], f"state {s.name}") == int(s)
    for bit, name in proto.REASON_BITS.items():
        v = _find_const(consts, [P2 + rf"(?:REASON|RSN|R)_{name}(?:_BIT)?"], f"reason {name}")
        assert v in (bit, 1 << bit), f"reason {name}: C {v} is neither bit {bit} nor mask {1 << bit}"
    for key in proto.REJECT_KEYS:
        _find_const(consts, [P2 + rf"REJ_{key.upper()}"], f"reject {key}")


def render_reference_header() -> str:
    """A C rendering of the Python layouts (TEST DOUBLE (contract §10.3): used only to exercise the parser and gcc
    path; it is never shipped). qnx-core's real header is checked by the same functions once it exists."""
    ctype = {"B": "uint8_t", "H": "uint16_t", "I": "uint32_t", "Q": "uint64_t", "f": "float", "s": "uint8_t"}
    tname = {k: f"ref_{k}_t" for k in proto.LAYOUTS}
    lines = ["#include <stdint.h>", "#include <stddef.h>", "#define AEGIS_MAX_JOINTS 8u",
             f"#define AEGIS_V2_MAGIC 0x{proto.MAGIC_V2:08X}u",
             f"#define AEGIS_V2_REC_MAGIC_P 0x{proto.REC_MAGIC_P:08X}u",
             f"#define AEGIS_V2_REC_MAGIC_U 0x{proto.REC_MAGIC_U:08X}u",
             "enum { " + ", ".join(f"AEGIS_V2_MSG_{t.name} = {int(t)}" for t in proto.MsgType) + " };",
             "enum { " + ", ".join(f"AEGIS_V2_STATE_{s.name} = {int(s)}" for s in proto.State) + " };",
             "\n".join(f"#define AEGIS_V2_REASON_{n} (1u << {b})" for b, n in proto.REASON_BITS.items()),
             "enum { AEGIS_V2_REJ_OK = 0, " + ", ".join(f"AEGIS_V2_REJ_{k.upper()}" for k in proto.REJECT_KEYS)
             + " };"]
    for layout in ("header", "hsphere", "policy_record", "plant_state", "safe_cmd", "estop_latch", "obs",
                   "policy_reply"):
        lines.append("typedef struct __attribute__((packed)) {")
        for f, code, cnt in proto.LAYOUTS[layout]:
            t = tname[code] if code in proto.LAYOUTS else ctype[code]
            dim = "[AEGIS_MAX_JOINTS]" if cnt == proto.MAX_JOINTS else (f"[{cnt}]" if cnt > 1 else "")
            lines.append(f"    {t} {f}{dim}; /* comment; with ; inside */")
        lines.append(f"}} {tname[layout]};")
        lines.append(f"_Static_assert(sizeof({tname[layout]}) == {proto.layout_size(layout)}, \"size\");")
    return "\n".join(lines) + "\n"


def gcc_check_offsets(header_text: str, names: dict[str, str], tmp_path: Path, include_dir: Path | None = None):
    """Compile offsetof()/sizeof() asserts for every field with the real C compiler (independent of our parser)."""
    gcc = shutil.which("gcc") or shutil.which("cc")
    assert gcc, "a host C compiler is required for the v2 sync test"
    src = tmp_path / "sync_check.c"
    hdr = tmp_path / "hdr_under_test.h"
    hdr.write_text(header_text)
    body = ["#include <stddef.h>", "#include <stdint.h>", f'#include "{hdr.name}"']
    for layout, cname in names.items():
        body.append(f"_Static_assert(sizeof({cname}) == {proto.layout_size(layout)}, \"{cname} size\");")
        for fld, off in proto.layout_offsets(layout).items():
            body.append(f"_Static_assert(offsetof({cname}, {fld}) == {off}, \"{cname}.{fld}\");")
    src.write_text("\n".join(body) + "\n")
    cmd = [gcc, "-std=c11", "-Wall", "-Werror", "-fsyntax-only", f"-I{tmp_path}", str(src)]
    if include_dir:
        cmd.insert(-1, f"-I{include_dir}")
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r


def test_v2_c_parser_and_gcc_path_on_reference_header(tmp_path):
    ref = render_reference_header()
    names, consts = assert_c_layouts_match_python(ref)
    assert_c_constants_match_python(consts)
    gcc_check_offsets(ref, names, tmp_path)
    # the checks are not vacuous: a shifted field must fail both the parser and gcc
    broken = ref.replace("    uint32_t infer_us;", "    uint16_t infer_us;", 1)
    with pytest.raises(AssertionError):
        assert_c_layouts_match_python(broken)
    with pytest.raises(AssertionError):
        gcc_check_offsets(broken, names, tmp_path)
    renamed = ref.replace("AEGIS_V2_STATE_RECOVERY = 11", "AEGIS_V2_STATE_RECOVERY = 13", 1)
    with pytest.raises(AssertionError):
        assert_c_constants_match_python(c_int_constants(renamed))


def test_v2_c_header_matches_python_when_present(tmp_path):
    """shared/aegis_proto_v2.h is qnx-core's (contract §3). Until the qnx-core merge it is absent on this branch;
    the Python side is then held to the contract tables above, and this test says so loudly in the warnings."""
    if not PROTO_V2_H.exists():
        warnings.warn(f"{PROTO_V2_H.relative_to(ROOT)} not in tree yet (qnx-core merge pending): C<->Python v2 "
                      "layout sync NOT exercised in this run; contract<->Python sync was.", stacklevel=1)
        return
    text = PROTO_V2_H.read_text()
    names, consts = assert_c_layouts_match_python(text)
    assert_c_constants_match_python(consts)
    gcc_check_offsets(text, names, tmp_path, include_dir=PROTO_V2_H.parent)
    for layout, cname in names.items():
        assert re.search(rf"_Static_assert\s*\(\s*sizeof\s*\(\s*{cname}\s*\)", text), f"{cname}: no size assert"
    assert re.search(r"_Static_assert\s*\(\s*__BYTE_ORDER__\s*==\s*__ORDER_LITTLE_ENDIAN__", text), \
        "contract §0.5: byte-order _Static_assert missing"


def test_v2_c_vectors_match_python_when_present():
    if not VECTORS_JSON.exists():
        warnings.warn(f"{VECTORS_JSON.relative_to(ROOT)} not in tree yet (qnx-core merge pending): C-generated "
                      "golden frames NOT compared in this run.", stacklevel=1)
        return
    data = json.loads(VECTORS_JSON.read_text())
    gv = proto.golden_vectors()
    assert set(data) == set(gv), set(data) ^ set(gv)
    for name, entry in data.items():
        key, frame = gv[name]
        assert entry["key_hex"] == key.hex(), name
        assert entry["frame_hex"] == frame.hex(), f"{name}: C frame differs from Python"


# ---------------------------------------------------------------- params block <-> aegis_params_v2.h
def assert_c_params_match_python(text: str):
    structs, consts = c_structs(text), c_int_constants(text)
    assert "aegis_params_v2_t" in structs, "aegis_params_v2_t not found"
    size, rows = c_layout(structs, consts, "aegis_params_v2_t")
    assert size == P.PARAMS_V2_SIZE, f"C {size} != py {P.PARAMS_V2_SIZE}"
    assert [(f, C_SCALAR[t][0], n) for f, t, n, _o in rows] == \
        [(f, code, n) for f, code, n in P.PARAMS_V2_LAYOUT], "aegis_params_v2_t fields/order/types differ"
    floats = dict(re.findall(r"#\s*define\s+AEGIS_PV2_(\w+)\s+\(?\s*([-+\d.eE]+)f?\s*\)?", _strip_c(text)))
    for k, v in P.V2_FLOATS.items():
        assert k in floats or k in consts, f"AEGIS_PV2_{k} missing"
        c = float(floats[k]) if k in floats else consts[f"AEGIS_PV2_{k}"]
        assert struct.pack("<f", c) == struct.pack("<f", v), f"AEGIS_PV2_{k}: C {c} != py {v}"
    for k, v in P.V2_COUNTS.items():
        assert consts.get(f"AEGIS_PV2_{k}") == v, f"AEGIS_PV2_{k}: C {consts.get(f'AEGIS_PV2_{k}')} != py {v}"
    assert consts.get("AEGIS_PV2_MAGIC") == P.PARAMS_V2_MAGIC
    assert consts.get("AEGIS_PV2_LAYOUT_VERSION") == P.PARAMS_V2_LAYOUT_VERSION


def render_reference_params_header() -> str:
    """TEST DOUBLE (contract §10.3): C rendering of PARAMS_V2_LAYOUT + AEGIS_PV2_* constants (parser self-test)."""
    ct = {"B": "uint8_t", "H": "uint16_t", "I": "uint32_t", "f": "float"}
    out = ["#include <stdint.h>", f"#define AEGIS_PV2_MAGIC 0x{P.PARAMS_V2_MAGIC:08X}u",
           f"#define AEGIS_PV2_LAYOUT_VERSION {P.PARAMS_V2_LAYOUT_VERSION}u"]
    out += [f"#define AEGIS_PV2_{k} ({v!r}f)" for k, v in P.V2_FLOATS.items()]
    out += [f"#define AEGIS_PV2_{k} {v}u" for k, v in P.V2_COUNTS.items()]
    out.append("typedef struct __attribute__((packed)) {")
    out += [f"    {ct[c]} {f}{'[' + str(n) + ']' if n > 1 else ''};" for f, c, n in P.PARAMS_V2_LAYOUT]
    out.append("} aegis_params_v2_t;")
    return "\n".join(out) + "\n"


def test_v2_params_header_parser_on_reference(tmp_path):
    ref = render_reference_params_header()
    assert_c_params_match_python(ref)
    with pytest.raises(AssertionError):
        assert_c_params_match_python(ref.replace("#define AEGIS_PV2_F_HARD (35.0f)", "#define AEGIS_PV2_F_HARD (36.0f)"))
    with pytest.raises(AssertionError):
        assert_c_params_match_python(ref.replace("    float delta;\n    float payload_max_kg;",
                                                 "    float payload_max_kg;\n    float delta;"))
    gcc = shutil.which("gcc") or shutil.which("cc")
    (tmp_path / "p.h").write_text(ref)
    (tmp_path / "p.c").write_text(f'#include "p.h"\n_Static_assert(sizeof(aegis_params_v2_t) == {P.PARAMS_V2_SIZE},'
                                  ' "size");\n')
    r = subprocess.run([gcc, "-std=c11", "-Werror", "-fsyntax-only", str(tmp_path / "p.c")], capture_output=True,
                       text=True)
    assert r.returncode == 0, r.stderr


def test_v2_params_header_matches_python_when_present():
    present = [p for p in PARAMS_V2_H_CANDIDATES if p.exists()]
    if not present:
        warnings.warn("aegis_params_v2.h not in tree yet (qnx-core merge pending): params block sync NOT "
                      "exercised in this run.", stacklevel=1)
        return
    assert len(present) == 1, f"two aegis_params_v2.h copies: {present}"
    assert_c_params_match_python(present[0].read_text())
