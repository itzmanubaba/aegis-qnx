"""`{{verdict.<path>|filter}}` placeholders: the only way a number enters captions or narration.

Static template text must not contain digits (``static_digits``); every value comes from the
verdict dict (or another explicitly passed context), and ``numbers_not_in`` checks after rendering
that each number on screen is a value of the verdict.
"""
from __future__ import annotations

import math
import re
from typing import Any, Iterable

PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_\-]+)*)\s*(?:\|\s*([a-z0-9_]+))?\s*\}\}")
NUMBER = re.compile(r"(?<![A-Za-z_])[-+]?\d+(?:[.,]\d+)*")


class TemplateError(KeyError):
    """A placeholder points at a path the context does not have (the beat is not captioned)."""


def resolve(ctx: dict, path: str) -> Any:
    cur: Any = ctx
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and re.fullmatch(r"\d+", part) and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            raise TemplateError(path)
    if cur is None:
        raise TemplateError(f"{path} is null")
    return cur


def _num(v: Any) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise TemplateError(f"not a finite number: {v!r}")
    return float(v)


FILTERS = {
    "int": lambda v: f"{round(_num(v)):d}",
    "comma": lambda v: f"{round(_num(v)):,d}",
    "f1": lambda v: f"{_num(v):.1f}",
    "f2": lambda v: f"{_num(v):.2f}",
    "f3": lambda v: f"{_num(v):.3f}",
    "ms": lambda v: f"{round(_num(v) * 1000):d}",       # seconds -> integer milliseconds
    "mm": lambda v: f"{_num(v) * 1000:.0f}",            # metres -> millimetres
    "pct": lambda v: f"{_num(v) * 100:.0f}",            # ratio -> percent
    "upper": lambda v: str(v).upper(),
    "str": str,
}


def fmt(v: Any, flt: str | None) -> str:
    if flt is None:
        if isinstance(v, bool):
            return "yes" if v else "no"
        if isinstance(v, float):
            return f"{v:.3f}".rstrip("0").rstrip(".") if math.isfinite(v) else _num(v)
        return str(v)
    if flt not in FILTERS:
        raise TemplateError(f"unknown filter {flt}")
    return FILTERS[flt](v)


def render(template: str, ctx: dict) -> str:
    return PLACEHOLDER.sub(lambda m: fmt(resolve(ctx, m.group(1)), m.group(2)), template)


def can_render(template: str, ctx: dict) -> bool:
    try:
        render(template, ctx)
        return True
    except TemplateError:
        return False


def static_digits(template: str) -> list[str]:
    """Digits typed into the template itself (outside placeholders). Must be empty."""
    return re.findall(r"\d", PLACEHOLDER.sub("", template))


def _leaves(obj: Any) -> Iterable[Any]:
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _leaves(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _leaves(v)
    else:
        yield obj


def allowed_numbers(ctx: dict) -> set[str]:
    """Every textual form a verdict value can take through the filters, plus numbers inside strings."""
    out: set[str] = set()
    for v in _leaves(ctx):
        if isinstance(v, str):
            out.update(NUMBER.findall(v))
        elif isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
            out.add(fmt(v, None))
            for name in ("int", "comma", "f1", "f2", "f3", "ms", "mm", "pct"):
                out.add(FILTERS[name](v))
    return {s.lstrip("+") for s in out}


def numbers_not_in(text: str, ctx: dict) -> list[str]:
    allowed = allowed_numbers(ctx)
    bad = []
    for tok in NUMBER.findall(text):
        t = tok.lstrip("+")
        if t not in allowed and t.lstrip("-") not in allowed:
            bad.append(tok)
    return bad
