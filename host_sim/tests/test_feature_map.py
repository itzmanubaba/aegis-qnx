"""codelab/FEATURE_MAP.md must describe exactly the controls the dashboard ships."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HTML = (ROOT / "host_sim" / "static" / "index.html").read_text()
SERVER = (ROOT / "host_sim" / "dashboard_server.py").read_text()
MAP = (ROOT / "codelab" / "FEATURE_MAP.md").read_text()


def dashboard_controls() -> dict[str, str]:
    """button id -> API route wired in index.html."""
    wired = dict(re.findall(r'\$\("(\w+)"\)\.onclick\s*=.*?act\("(/api/[\w/]+)', HTML))
    buttons = set(re.findall(r'<button[^>]*\bid="(\w+)"', HTML))
    assert buttons == set(wired), f"buttons without an API action: {buttons ^ set(wired)}"
    return wired


def mapped_controls() -> dict[str, str]:
    rows = re.findall(r"^\| `(btn\w+)` \|[^|]*\| `POST (/api/[\w/]+)` \|", MAP, flags=re.M)
    return dict(rows)


def server_routes() -> set[str]:
    return set(re.findall(r'@app\.(?:get|post)\("(/api/[\w/]+)"\)', SERVER))


def test_every_control_is_mapped_with_its_route():
    assert mapped_controls() == dashboard_controls()


def test_every_mapped_route_exists_on_the_server():
    missing = set(mapped_controls().values()) - server_routes()
    assert not missing, f"FEATURE_MAP routes not served: {missing}"


def test_read_only_surfaces_exist():
    surfaces = re.findall(r"^\| `(\w+)`(?:, `(\w+)`)? \| [^|]*\| [^|]*\|$", MAP.split("## Read-only surfaces", 1)[1], flags=re.M)
    ids = {i for pair in surfaces for i in pair if i}
    assert ids, "no read-only surfaces parsed"
    for i in ids:
        assert f'id="{i}"' in HTML, f"surface {i} not in index.html"
