"""
Robot / scene / human providers for the World (contract §5.1-§5.3).

`default_providers()` imports the peer streams' real modules (`world.robot`, `world.scene`,
`world.human`). If any is missing it raises ProviderMissing with the module name: there is no
silent fallback (contract §0.6). Tests and the fixture generator pass the TEST DOUBLE providers
from `world.scenarios.tests.doubles` explicitly, and the World records `providers.label` in its
manifest so every artifact says which ones built it.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass
from types import ModuleType

import numpy as np


class ProviderMissing(ImportError):
    pass


@dataclass
class Providers:
    robot: object   # module-like: load_robot(name) -> RobotSpec, Kin(spec, payload_kg)
    scene: object   # build_scene(spec, variant), SCENE_SITES, SCENE_CAMERAS
    human: object   # attach_humans(spec, cast), HumanAnimator(model, seed), SCAN_WINDOWS, Sphere
    label: str = "peer-modules"


class _RobotAdapter:
    """Integrator glue (merge of mega/robot): the World was written against contract §5.1 as scenarios read it.
    The real `world.robot.Kin` keeps its params in `.p` and its base pose as a rotation matrix; the World also uses
    `kin.spec` (the RobotSpec, for `.params`) and `kin.bpos` / `kin.bquat` (base pose in the world). This adds
    those three attributes on top of the real class without changing any of its numbers."""

    def __init__(self, mod: ModuleType):
        self._mod = mod
        self.load_robot = mod.load_robot
        real_kin = mod.Kin

        class Kin(real_kin):  # type: ignore[misc, valid-type]
            def __init__(self, spec, payload_kg: float = 0.0):
                super().__init__(spec, payload_kg=payload_kg)
                self.spec = spec
                bw = self.p["base_in_world"]
                self.bpos = np.asarray(bw["pos"], float)
                self.bquat = np.asarray(bw["quat"], float)

        self.Kin = Kin

    def __getattr__(self, name):
        return getattr(self._mod, name)


def default_providers() -> Providers:
    mods: dict[str, ModuleType] = {}
    for name in ("robot", "scene", "human"):
        try:
            mods[name] = importlib.import_module(f"world.{name}")
        except ImportError as exc:
            raise ProviderMissing(
                f"world.{name} is not available ({exc}). The World needs the {name} stream's module; "
                "tests use world.scenarios.tests.doubles.providers() explicitly.") from exc
    return Providers(_RobotAdapter(mods["robot"]), mods["scene"], mods["human"], label="peer-modules")
