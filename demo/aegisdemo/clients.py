"""Dashboard clients.

* ``V1Client`` speaks the dashboard that ships on ``mega-cook`` today (2-DOF pendulum, query-string
  POSTs, ``/api/state`` snapshot with host ground-truth metrics, ``/api/events`` feed stamped with
  the server's sim time). It is the client the variant-B storyboard runs on.
* ``V2Client`` speaks contract §5.12 (token header, JSON bodies, ``/api/fault/<name>`` returning
  ``event_id``/``sim_t``/``wall_ns``). It is written against the contract and exercised only against
  a test double in demo/tests until ui-back merges; see docs/mega/reports/demo.md.

Every action returns an ``Action`` record carrying both host-side times (dispatch / response, take
clock) and the **server-side** sim time of the event the server logged for it (DEMO2-02/HONESTY2-02).
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable


class Unsupported(RuntimeError):
    """The running dashboard does not offer this action: the beat that needs it is dropped."""


class ApiError(RuntimeError):
    pass


@dataclass
class Action:
    name: str
    params: dict
    t_dispatch: float               # take clock (s) right before the HTTP request
    t_response: float               # take clock (s) when the response body was parsed
    ok: bool
    body: dict
    server_event: dict | None = None    # the server's own event for this action (id, sim t, text)
    server_sim_t: float | None = None

    def to_json(self) -> dict:
        return {"action": self.name, "params": self.params, "t_dispatch": round(self.t_dispatch, 3),
                "t_response": round(self.t_response, 3), "ok": self.ok, "server_sim_t": self.server_sim_t,
                "server_event": self.server_event, "response": self.body}


def _http(method: str, url: str, body: bytes | None = None, headers: dict | None = None,
          timeout: float = 60.0) -> tuple[int, Any]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            code = r.status
    except urllib.error.HTTPError as e:
        raw, code = e.read(), e.code
    try:
        return code, json.loads(raw.decode() or "null")
    except ValueError:
        return code, {"raw": raw.decode(errors="replace")[:500]}


class V1Client:
    api = "v1"
    # contract fault name -> (method, path, query builder)
    FAULTS: dict[str, tuple[str, Callable[[dict], dict]]] = {
        "rogue_torque": ("/api/fault/rogue", lambda p: {"duration": p.get("duration_s", 3.0)}),
        "policy_freeze": ("/api/fault/freeze", lambda p: {"duration": p.get("duration_s", 0.3)}),
        "corrupt_packets": ("/api/fault/corrupt", lambda p: {"count": p.get("count", 20)}),
        "chaos_storm": ("/api/target/chaos", lambda p: {"on": "true"}),
        "slay_primary": ("/api/target/slay", lambda p: {}),
    }
    # server event text that marks each action in the v1 feed
    EVENT_MARK = {"rogue_torque": "rogue AI torque", "policy_freeze": "inference freeze",
                  "corrupt_packets": "corrupted", "chaos_storm": "chaos_hog CPU storm ON",
                  "slay_primary": "slay -9", "estop": "/dev/aegis/estop <- 1",
                  "estop_release": "/dev/aegis/estop <- 0", "reset_counters": "RESET_COUNTERS",
                  "sim_reset": "simulation reset"}

    def __init__(self, base: str, clock: Callable[[], float] = time.monotonic) -> None:
        self.base = base.rstrip("/")
        self.clock = clock
        self._config: dict | None = None

    # ---------------------------------------------------------------- reads
    def get(self, path: str) -> Any:
        code, body = _http("GET", self.base + path, timeout=10)
        if code != 200:
            raise ApiError(f"GET {path}: HTTP {code} {body}")
        return body

    def config(self) -> dict:
        if self._config is None:
            self._config = self.get("/api/config")
        return self._config

    def state(self) -> dict:
        return self.get("/api/state")

    def events(self, since: int = 0) -> list[dict]:
        return self.get(f"/api/events?since={since}")

    def last_event_id(self) -> int:
        ev = self.events(0)
        return ev[-1]["id"] if ev else 0

    def features(self) -> dict:
        return {"v2": False, "scene3d": False, "native_render": False, "brain": False, "humans": False,
                "moonshot": False, "twin_split": True, "faults": sorted(self.FAULTS) + ["estop"]}

    def target_kind(self) -> str:
        return (self.config().get("target") or {}).get("kind", "none")

    def labels(self) -> dict:
        """Honest labels for the v1 stack. The contract's §1.6 strings name the Gen3/ICU world, which v1
        does not have, so the v1 equivalents keep the same wording pattern with the true contents."""
        kind = self.target_kind()
        backend = self.config().get("backend", "unknown")
        return {
            "target": "QNX OS 8.0 TARGET (QEMU/KVM guest)" if kind == "qnx" else "LINUX MOCK TARGET — NOT QNX",
            "physics": f"SIMULATED ROBOT PHYSICS ({backend}, 2-DOF planar arm) on Linux host",
            "policy": "SCRIPTED REFERENCE POLICY (hand-written)",
            "disclaimer": "Design vocabulary only. Not certified. Not a medical device.",
        }

    # ---------------------------------------------------------------- writes
    def _post(self, path: str, query: dict | None = None) -> tuple[int, Any]:
        q = ("?" + urllib.parse.urlencode(query)) if query else ""
        return _http("POST", self.base + path + q)

    def _act(self, name: str, path: str, query: dict, mark: str | None) -> Action:
        since = self.last_event_id()
        t0 = self.clock()
        code, body = self._post(path, query)
        t1 = self.clock()
        ok = code == 200 and isinstance(body, dict) and body.get("ok", True)
        ev = None
        if mark:
            for e in self.events(since):
                if mark in e.get("msg", ""):
                    ev = e
                    break
        body = body if isinstance(body, dict) else {"raw": body}
        body.setdefault("http_status", code)
        return Action(name, query, t0, t1, bool(ok), body, ev, ev.get("t") if ev else None)

    def fault(self, name: str, **params) -> Action:
        if name not in self.FAULTS:
            raise Unsupported(f"v1 dashboard has no fault '{name}'")
        path, build = self.FAULTS[name]
        return self._act(name, path, build(params), self.EVENT_MARK.get(name))

    def estop(self, on: bool) -> Action:
        return self._act("estop" if on else "estop_release", "/api/target/estop",
                         {"on": "true" if on else "false"}, self.EVENT_MARK["estop" if on else "estop_release"])

    def reset_counters(self) -> Action:
        return self._act("reset_counters", "/api/target/reset_counters", {}, self.EVENT_MARK["reset_counters"])

    def sim_reset(self) -> Action:
        return self._act("sim_reset", "/api/sim/reset", {}, self.EVENT_MARK["sim_reset"])

    # ---------------------------------------------------------------- normalised counters
    @staticmethod
    def counters(state: dict) -> dict:
        """Flatten one /api/state into the numbers the gates compare before/after a beat."""
        m = state.get("metrics", {})
        st = (state.get("target") or {}).get("status") or {}
        out = {
            "sim_t": state.get("t"), "state": state.get("state"), "role": state.get("role"),
            "rogue": state.get("rogue"), "freeze": state.get("freeze"), "link_ok": state.get("link_ok"),
            "steps": m.get("steps", 0), "replies": m.get("replies", 0),
            "qnx_violation_steps": m.get("qnx_violation_steps", 0),
            "raw_violation_steps": m.get("raw_violation_steps", 0), "raw_crashes": m.get("raw_crashes", 0),
            "qnx_min_limit_distance": m.get("qnx_min_limit_distance"),
            "drive_fallback_ticks": m.get("drive_fallback_ticks", 0),
            "host_stalls_20ms": m.get("host_stalls_20ms", 0), "corrupt_sent": m.get("corrupt_sent", 0),
            "failover_transitions": m.get("failover_transitions", 0),
            "handback_transitions": m.get("handback_transitions", 0),
            "states_seen": dict(m.get("states_seen", {})), "roles_seen": dict(m.get("roles_seen", {})),
            "chaos_on": (state.get("target") or {}).get("chaos_on"),
            "target_error": (state.get("target") or {}).get("error"),
        }
        for k in ("platform", "active_role", "estop", "clamp_events", "watchdog_events", "estop_events",
                  "failover_count", "crc_rejects", "limit_violations", "primary_pid", "primary_alive",
                  "shadow_pid", "shadow_alive", "shadow_active", "lockstep_checks", "lockstep_mismatch",
                  "respawn_count", "ticks"):
            out["t_" + k] = st.get(k)
        return out


class V2Client:
    """Contract §5.12 client. Untested against the real ui-back (not merged on this branch)."""
    api = "v2"

    def __init__(self, base: str, token: str | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self.base = base.rstrip("/")
        self.clock = clock
        self.token = token or self._scrape_token()
        self._config: dict | None = None

    def _scrape_token(self) -> str:
        req = urllib.request.Request(self.base + "/")
        with urllib.request.urlopen(req, timeout=10) as r:
            html = r.read().decode(errors="replace")
        m = re.search(r'<meta\s+name="aegis-token"\s+content="([0-9a-f]{64})"', html)
        if not m:
            raise ApiError("v2 dashboard: no aegis-token meta tag in /")
        return m.group(1)

    def _hdr(self) -> dict:
        return {"X-Aegis-Token": self.token, "Content-Type": "application/json"}

    def get(self, path: str) -> Any:
        code, body = _http("GET", self.base + path, headers=self._hdr(), timeout=10)
        if code != 200:
            raise ApiError(f"GET {path}: HTTP {code} {body}")
        return body

    def config(self) -> dict:
        if self._config is None:
            self._config = self.get("/api/config")
        return self._config

    def state(self) -> dict:
        return self.get("/api/state")

    def events(self, since: int = 0) -> list[dict]:
        return self.get(f"/api/events?since={since}")

    def features(self) -> dict:
        f = dict(self.config().get("features") or {})
        f["v2"] = True
        f["faults"] = sorted((self.config().get("faults") or {}).keys())
        return f

    def target_kind(self) -> str:
        return self.config().get("target", "none")

    def labels(self) -> dict:
        return dict(self.config().get("labels") or {})

    def _post(self, path: str, payload: dict) -> Action:
        t0 = self.clock()
        code, body = _http("POST", self.base + path, json.dumps(payload).encode(), self._hdr())
        t1 = self.clock()
        body = body if isinstance(body, dict) else {"raw": body}
        body.setdefault("http_status", code)
        ok = code == 200 and body.get("ok", True)
        ev = {"id": body.get("event_id"), "sim_t": body.get("sim_t"), "wall_ns": body.get("wall_ns")} \
            if body.get("event_id") is not None else None
        return Action(path.rsplit("/", 1)[-1], payload, t0, t1, bool(ok), body, ev, body.get("sim_t"))

    def fault(self, name: str, **params) -> Action:
        if name not in self.features()["faults"]:
            raise Unsupported(f"v2 dashboard does not offer fault '{name}'")
        if name == "chaos_storm":
            return self._post("/api/target/chaos", {"seconds": params.get("seconds", 25)})
        if name == "slay_primary":
            return self._post("/api/target/slay", {})
        return self._post(f"/api/fault/{name}", params)

    def estop(self, on: bool) -> Action:
        return self._post("/api/estop", {}) if on else self._post("/api/estop/reset", {"step": "RESET"})

    def estop_enable(self) -> Action:
        return self._post("/api/estop/reset", {"step": "ENABLE"})

    def reset_counters(self) -> Action:
        return self._post("/api/target/reset_counters", {})

    def mark(self, token: str) -> Action:
        return self._post("/api/target/mark", {"token": token})

    @staticmethod
    def counters(state: dict) -> dict:
        telem = state.get("telem") or state
        st = state.get("status") or {}
        q = telem.get("qnx") or {}
        link = telem.get("link") or {}
        out = {"sim_t": telem.get("sim_t"), "state": q.get("state"), "role": q.get("role"), "epoch": q.get("epoch"),
               "faults_active": telem.get("faults_active") or [], "steps": link.get("steps", 0),
               "replies": link.get("replies", 0), "drive_fallback_ticks": link.get("drive_fallback_ticks", 0),
               "host_stalls_20ms": link.get("host_stalls_20ms", 0)}
        for k, v in st.items():
            if isinstance(v, (int, float, str, bool)) or v is None:
                out["t_" + k] = v
        return out


def detect(base: str, clock: Callable[[], float] = time.monotonic):
    """v2 if /api/config carries the contract's `labels`+`features`, else v1."""
    code, cfg = _http("GET", base.rstrip("/") + "/api/config", timeout=10)
    if code in (401, 403):
        # contract §5.12 needs the token only for POST/WS, but a stricter server may want it on GET too
        c = V2Client(base, clock=clock)
        cfg, code = c.config(), 200
        if "features" in cfg and "labels" in cfg:
            return c
    if code == 200 and isinstance(cfg, dict) and "features" in cfg and "labels" in cfg:
        return V2Client(base, clock=clock)
    if code == 200:
        return V1Client(base, clock=clock)
    raise ApiError(f"dashboard at {base}: /api/config HTTP {code}")
