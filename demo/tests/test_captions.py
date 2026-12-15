"""Accept criterion: captions contain no number absent from the verdict."""
import json
from pathlib import Path

import pytest

from aegisdemo import cards, captions, cutplan, narration, publish, storyboard_v1
from aegisdemo.templating import numbers_not_in

from fixtures import synthetic_verdict

ROOT = Path(__file__).resolve().parents[2]


def _check(v, replay=None):
    sb = storyboard_v1.storyboard()
    segs = cutplan.plan(v, replay)
    for s in segs:
        if s.kind == "replay":
            s.label = "REPLAY of run {} · {:g}x".format(v["run_id"], 0.25)
    cs, skipped = captions.cues(v, sb, segs)
    ctx = {"verdict": {**v, "_replay_speed": 0.25}}
    for c in cs:
        assert numbers_not_in(c.text, ctx) == [], c.text
    for ln in narration.lines(v, sb):
        if ln["text"]:
            assert numbers_not_in(ln["text"], ctx) == [], ln["text"]
    card = cards.card_data(v)
    for row in card["score_rows"]:
        for cell in row[1:]:
            assert numbers_not_in(cell, ctx) == [], cell
    assert numbers_not_in(card["summary"], ctx) == []
    return cs, skipped, segs


def test_captions_numbers_subset_of_verdict_synthetic():
    v = synthetic_verdict()
    cs, skipped, segs = _check(v, replay=12.0)
    assert skipped == []
    assert any(c.text.startswith("REPLAY of run") for c in cs)
    assert cutplan.total(segs) == pytest.approx(v["take_end_s"] + 12.0)


def test_unmeasured_value_drops_the_cue():
    v = synthetic_verdict()
    del v["measured"]["freeze"]
    cs, skipped, _ = _check(v)
    assert [s["beat"] for s in skipped] == ["B2"]


def test_dropped_beat_has_no_caption_or_chapter():
    v = synthetic_verdict(beats_played=("B0", "B1", "B3", "B4", "B5", "B6"))
    cs, _, segs = _check(v)
    sb = storyboard_v1.storyboard()
    names = [n for _, n in publish.chapters(v, sb, segs)]
    assert not any("Stuck inference" in n for n in names)


def test_cutplan_maps_after_replay():
    v = synthetic_verdict()
    segs = cutplan.plan(v, 10.0)
    b3_end = [b for b in v["beats"] if b["id"] == "B3"][0]["t_end"]
    assert cutplan.out_time(segs, b3_end + 1.0) == pytest.approx(b3_end + 1.0 + 10.0)
    assert cutplan.out_time(segs, 5.0) == pytest.approx(5.0)


def _real_takes():
    d = ROOT / "demo" / "out" / "takes"
    return sorted(p for p in d.glob("*_GOOD") if (p / "verdict.json").exists()) if d.exists() else []


@pytest.mark.skipif(not _real_takes(), reason="no recorded GOOD take in demo/out/takes")
def test_captions_numbers_subset_of_verdict_real_take():
    for take in _real_takes():
        v = json.loads((take / "verdict.json").read_text())
        if v.get("storyboard", "").startswith("v1"):
            _check(v, replay=12.0)
