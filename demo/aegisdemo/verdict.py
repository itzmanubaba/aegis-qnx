"""Take verdict in the contract's `aegis.verdict.v1` shape (§7.3), built only from observed gates.

A gate is one invariant of the take. Rules (contract §0.1 rule 5):
  * an unexercised gate is never counted as held;
  * a gate whose negative control did not show the hazard is INCONCLUSIVE, and so is the take;
  * the take is GOOD only if every exercised gate held and nothing is INCONCLUSIVE.
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from typing import Any

SCHEMA = "aegis.verdict.v1"


@dataclass
class NegativeControl:
    id: str
    observed: Any
    showed_hazard: bool


@dataclass
class Gate:
    id: str                      # e.g. "G-B2-watchdog"; contract_ref names the §11.2 row it mirrors, if any
    name: str
    beat: str | None
    exercised: bool
    held: bool | None            # None when not exercised
    metric: str
    observed: Any
    expected: str
    threshold: Any = None
    negative_control: NegativeControl | None = None
    evidence: str = "telemetry.jsonl"
    contract_ref: str | None = None
    note: str | None = None

    @property
    def status(self) -> str:
        if not self.exercised:
            return "NOT_EXERCISED"
        if self.negative_control is not None and not self.negative_control.showed_hazard:
            return "INCONCLUSIVE"
        return "HELD" if self.held else "FAILED"


def gate(id: str, name: str, beat: str | None, ok: bool | None, metric: str, observed: Any, expected: str,
         threshold: Any = None, negative_control: NegativeControl | None = None, **kw) -> Gate:
    """ok=None means the gate could not be exercised in this take."""
    return Gate(id=id, name=name, beat=beat, exercised=ok is not None, held=None if ok is None else bool(ok),
                metric=metric, observed=observed, expected=expected, threshold=threshold,
                negative_control=negative_control, **kw)


def clean(obj: Any) -> Any:
    """JSON-safe: no NaN/Inf ever reaches a verdict (contract §0.6)."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v) for v in obj]
    return obj


def build(run_id: str, gates: list[Gate], extra: dict | None = None) -> dict:
    inv = []
    for g in gates:
        d = asdict(g)
        d["status"] = g.status
        inv.append(d)
    exercised = [g for g in gates if g.exercised]
    held = [g for g in exercised if g.status == "HELD"]
    inconclusive = [g for g in exercised if g.status == "INCONCLUSIVE"]
    failed = [g for g in exercised if g.status == "FAILED"]
    if failed:
        result = "FAIL"
    elif inconclusive or not exercised:
        result = "INCONCLUSIVE"
    else:
        result = "PASS"
    summary = {
        "exercised": len(exercised), "total": len(gates), "held": len(held),
        "failed": len(failed), "inconclusive": len(inconclusive),
        "text": f"{len(exercised)}/{len(gates)} exercised, {len(held)}/{len(exercised)} held",
    }
    v = {"schema": SCHEMA, "run_id": run_id, "invariants": inv, "summary": summary, "result": result}
    if extra:
        v.update(extra)
    return clean(v)


def take_status(verdict: dict) -> str:
    return "GOOD" if verdict.get("result") == "PASS" else "REJECTED"


def dumps(v: dict) -> str:
    return json.dumps(v, indent=2, allow_nan=False) + "\n"
