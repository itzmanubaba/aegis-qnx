"""codelab/FEATURE_MAP.md must describe exactly the controls the dashboard ships.

Two dashboard generations are supported until the integrator retires v1:
  v1  `$("btnX").onclick = () => act("/api/...")` wiring inside index.html
  v2  every control carries `data-action` from the closed list of contract §5.13; `fault:<name>` uses only the
      §1.5 catalogue names. Both lists are parsed from docs/mega/CONTRACT.md, so the contract stays the single
      source of truth.
"""
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
HTML = (ROOT / "host_sim" / "static" / "index.html").read_text()
JS_DIR = ROOT / "host_sim" / "static" / "js"
SERVER = (ROOT / "host_sim" / "dashboard_server.py").read_text()
MAP = (ROOT / "codelab" / "FEATURE_MAP.md").read_text()
CONTRACT = (ROOT / "docs" / "mega" / "CONTRACT.md").read_text()
IS_V2 = "data-action=" in HTML


# ------------------------------------------------------------------------------ contract lists
def contract_faults() -> set[str]:
    sec = CONTRACT.split("### 1.5", 1)[1].split("### 1.6", 1)[0]
    return set(re.findall(r"^\| `([a-z_]+)` \|", sec, flags=re.M))


def contract_actions() -> tuple[set[str], set[str]]:
    """(plain actions, parameterised prefixes) of the §5.13 closed list."""
    sec = CONTRACT.split("### 5.13", 1)[1].split("### 5.14", 1)[0]
    m = re.search(r"Every control carries `data-action` from this closed list: (.*?)\.\n- ", sec, flags=re.S)
    assert m, "§5.13 data-action list not found in the contract"
    items = [i.strip().strip("`") for i in re.sub(r"\(.*?\)", "", m.group(1).replace("\n", " ")).split(",")]
    plain = {i for i in items if i and ":" not in i}
    prefixes = {i.split(":")[0] for i in items if ":" in i}
    return plain, prefixes


def test_contract_lists_parse():
    faults = contract_faults()
    plain, prefixes = contract_actions()
    assert {"rogue_torque", "slay_primary", "estop", "spoof_packets"} <= faults
    assert {"estop", "estop-reset", "slay", "mark"} <= plain
    assert prefixes == {"fault", "camera", "overlay", "quality"}


def is_allowed_action(action: str, faults: set[str], plain: set[str], prefixes: set[str]) -> bool:
    if action in plain:
        return True
    head, _, tail = action.partition(":")
    if head not in prefixes or not re.fullmatch(r"[a-z0-9_]+", tail or "-"):
        return False
    return tail in faults if head == "fault" else True


def test_action_validator_rejects_unknown_names():
    faults = contract_faults()
    plain, prefixes = contract_actions()
    assert is_allowed_action("fault:rogue_torque", faults, plain, prefixes)
    assert is_allowed_action("camera:cam_hero", faults, plain, prefixes)
    assert not is_allowed_action("fault:made_up", faults, plain, prefixes)
    assert not is_allowed_action("reboot", faults, plain, prefixes)
    assert not is_allowed_action("camera:", faults, plain, prefixes)


# ---------------------------------------------------------------------------------------- v1
def v1_dashboard_controls() -> dict[str, str]:
    """button id -> API route wired in index.html."""
    wired = dict(re.findall(r'\$\("(\w+)"\)\.onclick\s*=.*?act\("(/api/[\w/]+)', HTML))
    buttons = set(re.findall(r'<button[^>]*\bid="(\w+)"', HTML))
    assert buttons == set(wired), f"buttons without an API action: {buttons ^ set(wired)}"
    return wired


def v1_mapped_controls() -> dict[str, str]:
    rows = re.findall(r"^\| `(btn\w+)` \|[^|]*\| `POST (/api/[\w/]+)` \|", MAP, flags=re.M)
    return dict(rows)


def server_routes() -> set[str]:
    return set(re.findall(r'@app\.(?:get|post)\("(/api/[\w/<>{}]+)"', SERVER))


# Each test checks whichever generation index.html is (no skips: the conftest skip gate forbids them).
def test_every_control_is_mapped():
    if IS_V2:
        mapped = set(re.findall(r"^\| `data-action=([^`]+)` \|", MAP, flags=re.M))
        shipped = v2_actions_in_ui()
        assert mapped == shipped, (f"FEATURE_MAP.md vs UI: only in map {sorted(mapped - shipped)}, "
                                   f"only in UI {sorted(shipped - mapped)}")
    else:
        assert v1_mapped_controls() == v1_dashboard_controls()


def test_every_control_is_allowed_and_served():
    if IS_V2:
        faults = contract_faults()
        plain, prefixes = contract_actions()
        bad = sorted(a for a in v2_actions_in_ui() if not is_allowed_action(a, faults, plain, prefixes))
        assert not bad, f"data-action values outside contract §5.13/§1.5: {bad}"
    else:
        missing = set(v1_mapped_controls().values()) - server_routes()
        assert not missing, f"FEATURE_MAP routes not served: {missing}"


def test_read_only_surfaces_exist():
    if IS_V2:
        sec = CONTRACT.split("### 5.13", 1)[1].split("### 5.14", 1)[0]
        ids = re.findall(r"#(\w+)", sec.split("DOM ids:", 1)[1].split(".\n", 1)[0])
        assert len(ids) >= 20, ids
    else:
        surfaces = re.findall(r"^\| `(\w+)`(?:, `(\w+)`)? \| [^|]*\| [^|]*\|$",
                              MAP.split("## Read-only surfaces", 1)[1], flags=re.M)
        ids = {i for pair in surfaces for i in pair if i}
        assert ids, "no read-only surfaces parsed"
    missing = [i for i in ids if f'id="{i}"' not in HTML]
    assert not missing, f"surfaces missing from index.html: {missing}"


def v2_actions_in_ui() -> set[str]:
    texts = [HTML]
    if JS_DIR.is_dir():
        texts += [p.read_text() for p in JS_DIR.rglob("*.js") if "vendor" not in p.parts]
    acts = set()
    for t in texts:
        # skip JS template lookups such as querySelector(`[data-action="${map[lk]}"]`) (not a shipped value)
        acts |= {a for a in re.findall(r'data-action="([^"]+)"', t) if "${" not in a}
        acts |= set(re.findall(r"dataset\.action\s*=\s*['\"`]([^'\"`$]+)['\"`]", t))
    return acts
