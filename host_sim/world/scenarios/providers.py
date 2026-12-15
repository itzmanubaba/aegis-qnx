"""
Robot / scene / human providers for the World (contract §5.1-§5.3).

`default_providers()` imports the peer streams' real modules (`world.robot`, `world.scene`,
`world.human`). If any is missing it raises ProviderMissing with the module name: there is no
silent fallback (contract §0.6). Tests and the fixture generator pass the TEST DOUBLE providers
from `world.scenarios.testing.doubles` explicitly, and the World records `providers.label` in its
manifest so every artifact says which ones built it.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass
from types import ModuleType


class ProviderMissing(ImportError):
    pass


@dataclass
class Providers:
    robot: object   # module-like: load_robot(name) -> RobotSpec, Kin(spec, payload_kg)
    scene: object   # build_scene(spec, variant), SCENE_SITES, SCENE_CAMERAS
    human: object   # attach_humans(spec, cast), HumanAnimator(model, seed), SCAN_WINDOWS, Sphere
    label: str = "peer-modules"


def default_providers() -> Providers:
    mods: dict[str, ModuleType] = {}
    for name in ("robot", "scene", "human"):
        try:
            mods[name] = importlib.import_module(f"world.{name}")
        except ImportError as exc:
            raise ProviderMissing(
                f"world.{name} is not available ({exc}). The World needs the {name} stream's module; "
                "tests use world.scenarios.testing.doubles.providers() explicitly.") from exc
    return Providers(mods["robot"], mods["scene"], mods["human"], label="peer-modules")
