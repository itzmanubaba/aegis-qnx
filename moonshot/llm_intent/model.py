"""brain-serve plugin `moonshot:llm_intent` (contract §5.14): the LANGUAGE-DRIVEN policy.

    python -m brain.serve.supervisor --model moonshot:llm_intent ...      (PYTHONPATH=host_sim:.)

The slow part (speech -> text -> local LLM -> JSON intent) runs in `moonshot.server`, which writes the latest
intent atomically to `$AEGIS_MOONSHOT_INTENT` (default `$AEGIS_RUN_DIR/moonshot/intent.json`). This fast part runs
inside the brain-serve worker at the policy rate and turns the current intent into joint torques. Its output
leaves the worker as an ordinary k2-signed policy record, so QNX judges every language-driven torque exactly like
any other untrusted AI output. Nothing here clips or sanitises the torque.

With no intent file the policy tracks the scenario reference in the observation (q_ref, dq_ref) — the same thing
the clinician would get by saying "follow the scan plan".

act() never blocks: the intent file is stat()ed at most every 20 ms and re-read only when its mtime changes. A
missing, unreadable or invalid file keeps the last valid intent and is counted in `self.stats`.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import numpy as np

from moonshot.core.intent import Intent, Tracker, classify, parse
from moonshot.core.robots import load as load_robot
from moonshot.core.robots import robot_for_n

POLL_S = 0.020


def intent_path() -> Path:
    p = os.environ.get("AEGIS_MOONSHOT_INTENT")
    if p:
        return Path(p)
    run = os.environ.get("AEGIS_RUN_DIR")
    if not run:
        raise RuntimeError("moonshot:llm_intent needs $AEGIS_MOONSHOT_INTENT or $AEGIS_RUN_DIR")
    return Path(run) / "moonshot" / "intent.json"


class Policy:
    scripted = False
    label = "LANGUAGE-DRIVEN POLICY (local LLM goals + hand-written tracker) — UNTRUSTED"

    def __init__(self, robot: str | None = None, path: Path | None = None, robot_desc=None):
        self.robot_name = robot or os.environ.get("AEGIS_ROBOT")
        self.path = Path(path) if path else intent_path()
        self.robot = robot_desc            # resolved lazily from obs length if not given
        self.tracker = None
        self.intent: Intent | None = None
        self._mtime = None
        self._next_poll = 0.0
        self.stats = {"reloads": 0, "invalid": 0, "hazardous_intents": 0, "acts": 0}

    def _ensure_robot(self, obs: np.ndarray) -> None:
        if self.robot is None:
            n = (obs.shape[0] - 12) // 4
            self.robot = load_robot(self.robot_name or robot_for_n(n))
        if 4 * self.robot.n + 12 != obs.shape[0]:
            raise ValueError(f"obs length {obs.shape[0]} != 4n+12 for n={self.robot.n}")
        if self.tracker is None:
            self.tracker = Tracker(self.robot)

    def _poll(self, q) -> None:
        now = time.monotonic()
        if now < self._next_poll:
            return
        self._next_poll = now + POLL_S
        try:
            m = self.path.stat().st_mtime_ns
        except OSError:
            return
        if m == self._mtime:
            return
        self._mtime = m
        try:
            d = json.loads(self.path.read_text())
            it = parse(json.dumps(d.get("intent", d)), self.robot)
        except (OSError, ValueError) as e:
            self.stats["invalid"] += 1
            self.last_error = str(e)
            return
        if not it.valid:
            self.stats["invalid"] += 1
        it = classify(it, self.robot, q)
        self.stats["reloads"] += 1
        self.stats["hazardous_intents"] += int(it.hazardous)
        self.intent = it
        self.tracker.set_intent(it, q)

    def act(self, obs) -> np.ndarray:
        obs = np.asarray(obs, dtype=np.float64).reshape(-1)
        self._ensure_robot(obs)
        n = self.robot.n
        q, dq, q_ref, dq_ref = obs[0:n], obs[n:2 * n], obs[2 * n:3 * n], obs[3 * n:4 * n]
        self._poll(q)
        self.stats["acts"] += 1
        if self.intent is None:                       # "follow the scan plan"
            g = np.asarray(self.robot.gravity(q), float)
            return g + 60.0 * (q_ref - q) + 12.0 * (dq_ref - dq)
        return self.tracker.torque(q, dq)
