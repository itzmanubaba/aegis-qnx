import pytest

from aegisdemo import storyboard_v1, storyboard_v2
from aegisdemo.storyboard import text_fields
from aegisdemo.templating import TemplateError, numbers_not_in, render, static_digits


def test_render_and_filters():
    ctx = {"verdict": {"a": {"b": 0.03912, "n": 2185, "s": "QNX OS 8.0"}}}
    assert render("{{verdict.a.b|f3}} rad, {{verdict.a.n|comma}} on {{verdict.a.s}}", ctx) == \
        "0.039 rad, 2,185 on QNX OS 8.0"


def test_missing_or_null_value_is_an_error_not_a_guess():
    with pytest.raises(TemplateError):
        render("{{verdict.nope}}", {"verdict": {}})
    with pytest.raises(TemplateError):
        render("{{verdict.x}}", {"verdict": {"x": None}})
    with pytest.raises(TemplateError):
        render("{{verdict.x|f2}}", {"verdict": {"x": float("nan")}})


def test_numbers_not_in_flags_invented_numbers():
    ctx = {"verdict": {"x": 0.5}}
    assert numbers_not_in("held for 0.50 s", ctx) == []
    assert numbers_not_in("held for 0.50 s, 99 times", ctx) == ["99"]


@pytest.mark.parametrize("sb", [storyboard_v1.storyboard(), storyboard_v2.storyboard()], ids=["v1", "v2"])
def test_no_hand_typed_number_in_any_beat_text(sb):
    """Contract §9 demo: every number spoken or shown comes from a placeholder, never typed by hand."""
    for b in sb.beats:
        for field, text in text_fields(b).items():
            assert static_digits(text) == [], f"{sb.name} {b.id}.{field}: {text!r}"
