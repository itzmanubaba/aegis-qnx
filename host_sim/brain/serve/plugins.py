"""Plugin loader for policy models living outside brain-serve (contract §5.14).

`load("moonshot:<name>")` imports `moonshot/<name>/model.py` (run with PYTHONPATH=host_sim:.), instantiates
`Policy()` and wraps it so its torques leave the worker as ordinary signed k2 records that QNX judges like any
untrusted AI.  The plugin's file sha256 is the model hash.  A plugin may set `scripted = True` on its class.
"""
from __future__ import annotations

import importlib
import re
from pathlib import Path

import numpy as np

from .models import Model, ModelError, RobotInfo, file_sha256

_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class PluginModel(Model):
    def __init__(self, robot: RobotInfo, spec: str, policy, path: Path):
        super().__init__(robot)
        self.name = spec
        self.policy = policy
        self.scripted = bool(getattr(policy, "scripted", False))
        self.arch = f"plugin:{spec}"
        self.sha256 = file_sha256(path)

    def act(self, obs):
        out = np.zeros((obs.shape[0], self.n))
        for i, o in enumerate(np.asarray(obs, dtype=np.float32)):
            t = np.asarray(self.policy.act(o), dtype=np.float64).reshape(-1)
            if t.shape[0] != self.n:
                raise ModelError(f"plugin {self.name} returned {t.shape[0]} torques, expected {self.n}")
            out[i] = t          # not clipped, not sanitised: the shield judges it
        return out


def load(spec: str, *, robot: RobotInfo) -> Model:
    kind, _, name = spec.partition(":")
    if kind != "moonshot" or not _NAME.match(name):
        raise ModelError(f"bad plugin spec {spec!r} (expected moonshot:<name>)")
    modname = f"moonshot.{name}.model"
    try:
        mod = importlib.import_module(modname)
    except Exception as e:
        raise ModelError(f"cannot import {modname} ({type(e).__name__}: {e}); run with PYTHONPATH=host_sim:.") from e
    if not hasattr(mod, "Policy"):
        raise ModelError(f"{modname} has no class Policy")
    return PluginModel(robot, spec, mod.Policy(), Path(mod.__file__))
