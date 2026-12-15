"""Storyboard data model shared by the v1 (variant B) and v2 (contract §11.3) storyboards.

Text fields are templates (templating.py). Rules enforced by demo/tests/test_storyboard.py:
  * no digit is typed into any template; numbers come only from `{{verdict.…}}` placeholders;
  * `live_*` templates may reference only `verdict.facts.*` (they are shown before the gates ran);
  * every beat lists what it depends on; a beat whose dependency is missing is dropped, never faked.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable


@dataclass
class Beat:
    id: str
    title: str
    t: float                     # storyboard start, seconds into the raw take (film pace)
    end: float                   # storyboard end (next beat starts here)
    depends: tuple[str, ...]     # feature flags / fault names the running dashboard must offer
    live_kicker: str
    live_caption: str
    live_sub: str
    subtitle: str                # post-production caption (numbers allowed via placeholders)
    narration: str               # voice-over line (numbers allowed via placeholders)
    run: Callable | None = None  # (take, ctx) -> list[Gate]
    chapter: str = ""            # YouTube chapter title
    replay_after: bool = False   # the edit inserts the 0.25x native replay after this beat

    def missing(self, features: dict) -> list[str]:
        have = set(k for k, v in features.items() if v is True) | set(features.get("faults", []))
        return [d for d in self.depends if d not in have]


@dataclass
class Storyboard:
    name: str
    beats: list[Beat]
    total: float                 # raw take length incl. the post-card hold
    labels_note: str = ""
    global_gates: Callable | None = None
    extra: dict = field(default_factory=dict)


def text_fields(b: Beat) -> dict[str, str]:
    return {"live_kicker": b.live_kicker, "live_caption": b.live_caption, "live_sub": b.live_sub,
            "subtitle": b.subtitle, "narration": b.narration, "title": b.title, "chapter": b.chapter}
