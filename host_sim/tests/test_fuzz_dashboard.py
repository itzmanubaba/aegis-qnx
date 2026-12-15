"""Property-based (Hypothesis) tests of the dashboard HTTP API inputs -- fuzz stream.

Runs the real FastAPI app in-process through Starlette's TestClient: no lifespan, no plant thread,
no sockets bound (the bridge creates an unbound UDP socket object only).

Two groups:

* v1 (the API on mega-cook today: /api/fault/rogue|freeze|corrupt as query params). Properties are
  the contract §1.5/§5.12 rules ("out-of-range or non-finite params are rejected with HTTP 422 --
  never clamped silently"; "responses return the applied values"; corrupt "sets pending =
  max(pending, count)"; never NaN/Inf in JSON). Where the shipped code violates a rule the test is a
  reproducer marked ``xfail(strict=True)`` with the finding id: it must keep failing until ui-back /
  scenarios fix it, then XPASS turns the build red so the marker is removed (contract §9 fuzz).
* v2 (contract §5.12 routes: JSON bodies, token from the ``aegis-token`` meta tag, Host check). Those
  routes do not exist on mega-cook; the tests detect that and call ``pytest.xfail`` with the reason
  (an explicit, labelled not-yet-implemented state, never a skip). Once ui-back's routes are merged
  they run for real.
"""
from __future__ import annotations

import inspect
import json
import math
import re

import pytest

from hypothesis import HealthCheck, example, given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import dashboard_server  # noqa: E402

BASE = "http://127.0.0.1:8080"   # contract §5.12 Host rule: 127.0.0.1:<port>
SETTINGS = settings(max_examples=150, deadline=None, derandomize=True,
                    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])


# ----------------------------------------------------------------------------- helpers
def _strict_json(text: str):
    """json.loads that rejects NaN/Infinity like a browser's JSON.parse does."""
    def bad(tok):
        raise ValueError(f"non-standard JSON constant {tok}")
    return json.loads(text, parse_constant=bad)


def _make_app(tmp):
    """Build ui-back's real app with no target and no world sockets (integrator port after the ui-back merge).

    The v1 routes (/api/fault/rogue|freeze|corrupt) are ui-back's legacy aliases. They act on a v1
    bridge.PlantBridge that is constructed but never started (no socket bound, no plant thread), exactly what
    the pre-merge AppState gave these properties. The fault rate limiter (5/s) is lifted so Hypothesis can
    run 150 examples; the limiter itself is covered by test_dashboard.py.
    """
    from bridge import PlantBridge
    cfg = dashboard_server.DashConfig(port=8080, run_dir=tmp / "run", runs_root=tmp / "runs",
                                      key_dir=tmp / "nokeys", target_kind="none", world="none",
                                      fault_rate_per_s=1e9)
    app = dashboard_server.create_app(cfg)
    dash = app.state.dash
    dash.legacy = PlantBridge("127.0.0.1", 5598, backend="mujoco")
    return app, dash


@pytest.fixture(scope="module")
def app_state(tmp_path_factory):
    app, dash = _make_app(tmp_path_factory.mktemp("fuzzdash"))
    client = TestClient(app, base_url=BASE, raise_server_exceptions=False)
    client.headers["X-Aegis-Token"] = dash.token
    return client, dash, app


class _EchoCtl:
    """Stand-in plant.ctl / brain.ctl (unix SOCK_DGRAM, no port): replies ok and echoes the params it was sent,
    so the v2 echo property checks what the dashboard forwards after validation. TEST DOUBLE (contract §10.3)."""

    def __init__(self, path: str):
        import socket
        import threading
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock.bind(path)
        self.sock.settimeout(0.2)
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        import socket
        import time
        while not self.stop.is_set():
            try:
                data, addr = self.sock.recvfrom(65536)
            except (socket.timeout, OSError):
                continue
            req = json.loads(data)
            resp = {"ok": True, "applied": req.get("params"), "event_id": 1, "sim_t": 0.0,
                    "wall_ns": time.time_ns(), "req_id": req.get("req_id")}
            try:
                self.sock.sendto(json.dumps(resp).encode(), addr)
            except OSError:
                pass

    def close(self):
        self.stop.set()
        self.thread.join(1.0)
        self.sock.close()


@pytest.fixture(scope="module")
def v2_state(tmp_path_factory):
    """ui-back's app in the v2 run-dir shape with echo stand-ins for plantd and the brain supervisor."""
    tmp = tmp_path_factory.mktemp("fuzzdash_v2")
    cfg = dashboard_server.DashConfig(port=8080, run_dir=tmp / "run", runs_root=tmp / "runs", key_dir=tmp / "nokeys",
                                      target_kind="none", world="none", robot="gen3", fault_rate_per_s=1e9)
    app = dashboard_server.create_app(cfg)
    dash = app.state.dash
    ctls = [_EchoCtl(dash.paths("plant.ctl")), _EchoCtl(dash.paths("brain.ctl"))]
    client = TestClient(app, base_url=BASE, raise_server_exceptions=False)
    yield client, dash, app
    for c in ctls:
        c.close()


def _routes(app) -> set[str]:
    return {getattr(r, "path", "") for r in app.routes}


def _token(client) -> str | None:
    r = client.get("/")
    m = re.search(r'<meta\s+name="aegis-token"\s+content="([0-9a-fA-F]+)"', r.text)
    return m.group(1) if m else None


def _check_body(r):
    """Every response body must be strict JSON (no NaN/Infinity tokens) and never a 5xx."""
    assert r.status_code < 500, f"HTTP {r.status_code}: {r.text[:200]}"
    _strict_json(r.text)


def _applied_rogue(dash) -> float:
    return dash.legacy.faults.rogue_until - dash.legacy.sim_t


def _applied_freeze(dash) -> float:
    return dash.legacy.faults.freeze_until - dash.legacy.sim_t


finite_any = st.floats(allow_nan=False, allow_infinity=False, width=64)
non_finite = st.sampled_from(["nan", "NaN", "inf", "-inf", "Infinity", "-Infinity"])


# ============================================================ v1: shipped API, property tests
@SETTINGS
@given(d=st.floats(min_value=0.1, max_value=10.0))
def test_v1_rogue_in_range_applies_exactly_what_was_asked(app_state, d):
    client, state, _ = app_state
    r = client.post(f"/api/fault/rogue?duration={d!r}")
    _check_body(r)
    assert r.status_code == 200
    assert math.isclose(_applied_rogue(state), d, rel_tol=1e-9, abs_tol=1e-9)
    assert r.json()["applied"]["duration_s"] == d


@SETTINGS
@given(since=st.integers(min_value=-(2**70), max_value=2**70))
def test_v1_events_since_any_integer_is_strict_json_list(app_state, since):
    client, _, _ = app_state
    r = client.get(f"/api/events?since={since}")
    _check_body(r)
    assert isinstance(r.json(), list)


@SETTINGS
@given(raw=st.text(max_size=40))
def test_v1_fault_params_never_5xx_for_unparseable_text(app_state, raw):
    """Arbitrary query text is either parsed or rejected with 422 -- never a server error."""
    client, _, _ = app_state
    raw = raw.lower()
    if raw.strip() in {"nan", "+nan", "-nan", "inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"}:
        return  # non-finite spellings are covered by the WEB2-05 reproducer below
    for path in ("/api/fault/rogue", "/api/fault/freeze"):
        r = client.post(path, params={"duration": raw})
        _check_body(r)


# ============================================================ v1: former reproducers (now regression tests)
# WEB2-05 reproducer: fixed in ui-back/scenarios (XPASS at the integrator merge); strict xfail retired.
@SETTINGS
@given(tok=non_finite, path=st.sampled_from(["/api/fault/rogue", "/api/fault/freeze"]))
@example(tok="nan", path="/api/fault/rogue")
def test_v1_non_finite_fault_param_is_rejected_422(app_state, tok, path):
    client, _, _ = app_state
    r = client.post(f"{path}?duration={tok}")
    assert r.status_code == 422, f"{path}?duration={tok} -> HTTP {r.status_code}"
    _strict_json(r.text)


# WEB1-08 reproducer: fixed in ui-back/scenarios (XPASS at the integrator merge); strict xfail retired.
@SETTINGS
@given(d=finite_any.filter(lambda x: not (0.1 <= x <= 10.0)))
@example(d=1e9)
def test_v1_out_of_range_rogue_duration_is_rejected_422(app_state, d):
    client, state, _ = app_state
    r = client.post(f"/api/fault/rogue?duration={d!r}")
    _check_body(r)
    assert r.status_code == 422, f"duration={d!r} -> HTTP {r.status_code}, applied {_applied_rogue(state)!r}"


# WEB2-02 reproducer: fixed in ui-back/scenarios (XPASS at the integrator merge); strict xfail retired.
@SETTINGS
@given(counts=st.lists(st.integers(min_value=1, max_value=100), min_size=1, max_size=20))
@example(counts=[100, 100])
def test_v1_corrupt_pending_is_max_not_sum(app_state, counts):
    client, state, _ = app_state
    state.legacy.corrupt_pending = 0
    for c in counts:
        _check_body(client.post(f"/api/fault/corrupt?count={c}"))
    assert state.legacy.corrupt_pending == max(counts), \
        f"counts {counts}: pending {state.legacy.corrupt_pending}, contract wants {max(counts)}"


# ============================================================ v2: contract §5.12 routes
# name -> {param: (min, max)} numeric bounds from the §1.5 fault catalogue
V2_FAULT_BOUNDS = {
    "rogue_torque": {"duration_s": (0.1, 10.0), "frac": (0.1, 1.0)},
    "policy_freeze": {"duration_s": (0.05, 5.0)},
    "policy_nan": {"duration_s": (0.05, 5.0)},
    "gpu_contention": {"procs": (1, 8), "seconds": (1, 30)},
    "adv_obs": {"eps": (0.0, 0.2), "seconds": (1, 30)},
    "payload_swap": {"kg": (0.0, 1.6)},
    "shove": {"impulse_ns": (1, 30)},
    "sensor_dropout": {"joint": (0, 6), "duration_s": (0.05, 5.0)},
    "encoder_noise": {"sigma_q": (0.0, 0.01), "sigma_dq": (0.0, 0.5), "duration_s": (1, 60)},
    "corrupt_packets": {"count": (1, 100)},
    "spoof_packets": {"count": (1, 500)},
    "tamper": {"duration_s": (0.05, 2.0)},
    "network_flood": {"pps": (1, 50000), "seconds": (1, 10)},
}


# required enum params (no contract default) that the echo property must also send
V2_FAULT_ENUMS = {
    "spoof_packets": {"kind": ["wrong_key", "replay", "seq_max", "unprot_record"]},
    "sensor_dropout": {"sensor": ["human", "encoder"], "mode": ["freeze", "nan", "spike"]},
}


def _need_v2(app, path: str):
    if path not in _routes(app):
        pytest.xfail(f"contract §5.12 route {path} not implemented on this branch (ui-back v2 not merged)")


def _post_json_raw(client, path, body_text: str, token):
    headers = {"content-type": "application/json"}
    if token:
        headers["X-Aegis-Token"] = token
    return client.post(path, content=body_text.encode(), headers=headers)


@SETTINGS
@given(name=st.sampled_from(sorted(V2_FAULT_BOUNDS)), data=st.data())
def test_v2_fault_params_out_of_range_or_non_finite_are_422(v2_state, name, data):
    client, _, app = v2_state
    _need_v2(app, "/api/fault/{name}")
    bounds = V2_FAULT_BOUNDS[name]
    param = data.draw(st.sampled_from(sorted(bounds)))
    lo, hi = bounds[param]
    bad = data.draw(st.one_of(
        st.sampled_from(["NaN", "Infinity", "-Infinity"]),
        st.floats(allow_nan=False, allow_infinity=False).filter(lambda x: x < lo or x > hi).map(repr),
    ))
    r = _post_json_raw(client, f"/api/fault/{name}", '{"%s": %s}' % (param, bad), _token(client))
    _check_body(r)
    assert r.status_code == 422, f"{name}.{param}={bad} -> HTTP {r.status_code}"


@SETTINGS
@given(name=st.sampled_from(sorted(V2_FAULT_BOUNDS)), data=st.data())
def test_v2_fault_in_range_echoes_applied_value(v2_state, name, data):
    client, _, app = v2_state
    _need_v2(app, "/api/fault/{name}")
    bounds = V2_FAULT_BOUNDS[name]
    # Integrator: ui-back requires every §1.5 param that has no contract default (e.g. encoder_noise), so draw
    # an in-range value for every bounded param, not just one, and check each echo.
    asked = {p: data.draw(st.sampled_from(c)) for p, c in V2_FAULT_ENUMS.get(name, {}).items()}
    for param in sorted(bounds):
        lo, hi = bounds[param]
        asked[param] = data.draw(st.integers(lo, hi) if isinstance(lo, int) and isinstance(hi, int)
                                 else st.floats(lo, hi))
    r = _post_json_raw(client, f"/api/fault/{name}", json.dumps(asked), _token(client))
    _check_body(r)
    if r.status_code in (409, 503):      # labelled degraded mode: dependency (brain/plant) not running
        return
    assert r.status_code == 200, r.text[:200]
    body = r.json()
    applied = body.get("applied", body)
    for param, v in asked.items():
        assert applied.get(param) == v, f"{name}: asked {param}={v}, response {body}"
    for k in ("event_id", "sim_t", "wall_ns"):
        assert k in body, f"{name}: response lacks {k} (contract §1.5)"


MARK_RE = re.compile(r"[A-Za-z0-9_-]{1,32}")


@SETTINGS
@given(tok=st.one_of(st.from_regex(MARK_RE, fullmatch=True), st.text(max_size=48)))
@example(tok="take_01")
@example(tok="a b")
@example(tok="x\u0000y")
@example(tok="A" * 33)
def test_v2_mark_token_grammar(v2_state, tok):
    client, _, app = v2_state
    _need_v2(app, "/api/target/mark")
    r = _post_json_raw(client, "/api/target/mark", json.dumps({"token": tok}), _token(client))
    _check_body(r)
    if MARK_RE.fullmatch(tok):
        assert r.status_code != 422, f"valid token {tok!r} rejected"
    else:
        assert not (200 <= r.status_code < 300), f"invalid token {tok!r} accepted"


@SETTINGS
@given(body=st.one_of(
    st.none(), st.integers(), st.text(max_size=20), st.lists(st.integers(), max_size=3),
    st.fixed_dictionaries({"scenario": st.text(max_size=30)},
                          optional={"model": st.text(max_size=20), "seed": st.integers(-2**70, 2**70)})))
def test_v2_scenario_select_never_5xx(v2_state, body):
    client, _, app = v2_state
    _need_v2(app, "/api/scenario/select")
    r = _post_json_raw(client, "/api/scenario/select", json.dumps(body), _token(client))
    _check_body(r)
    if not isinstance(body, dict):
        assert r.status_code == 422


def test_v2_post_without_token_is_refused(v2_state):
    client, _, app = v2_state
    _need_v2(app, "/api/fault/{name}")
    bare = TestClient(app, base_url=BASE, raise_server_exceptions=False)   # no default X-Aegis-Token header
    r = bare.post("/api/fault/corrupt_packets", json={"count": 1})
    assert r.status_code in (401, 403), f"POST without X-Aegis-Token -> HTTP {r.status_code}"
