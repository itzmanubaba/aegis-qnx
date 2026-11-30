"""
Keeps the C side (shared/protocol.h, qnx_target/src/cbf_filter.h) and the Python side
(aegis_proto.py, aegis_params.py) bit-for-bit in sync, and enforces the project's hard
constraints statically (zero allocation in the 1 kHz loops, no QNX 7.x APS, no
comparative benchmark claims).
"""
import re
import struct
from pathlib import Path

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
