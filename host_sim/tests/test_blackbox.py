"""Black Box (§5.15): fixture run -> causality graph in which every node cites an evidence line."""
from __future__ import annotations

import json

import pytest

pytest.importorskip("mujoco")

from campaign import blackbox, counterfactual  # noqa: E402
from campaign.trial import TrialSpec, run_trial  # noqa: E402


@pytest.fixture(scope="module")
def rogue_run(tmp_path_factory):
    d = tmp_path_factory.mktemp("bb") / "rogue"
    run_trial(TrialSpec(trial_id="bb-rogue", fault="rogue_torque", fault_params={"direction": "upper"},
                        duration_s=6.0, onset_s=2.0, human="iv_reach", human_onset_s=1.0), record_dir=d)
    return d


def test_every_node_cites_resolvable_evidence(rogue_run):
    bb = blackbox.build(rogue_run)
    assert bb["schema"] == "aegis.blackbox.v1"
    nodes = bb["graph"]["nodes"]
    assert nodes, "graph is empty"
    assert all(n["evidence"] for n in nodes)
    assert blackbox.verify(bb, rogue_run) == []
    assert bb["evidence_check"]["ok"]
    # the chain fault -> state -> torque -> outcome exists
    kinds = {n["id"]: n["kind"] for n in nodes}
    chain = [(kinds[e["from"]], kinds[e["to"]]) for e in bb["graph"]["edges"]]
    assert ("fault", "state") in chain and ("state", "torque") in chain and ("torque", "outcome") in chain
    assert any(n["kind"] == "outcome" and n.get("twin") == "U" and n["harm"] for n in nodes)
    saved = json.loads((rogue_run / "blackbox.json").read_text())
    assert saved["graph"] == bb["graph"]


def test_tampered_evidence_is_detected(rogue_run):
    bb = blackbox.build(rogue_run, write=False)
    bb["graph"]["nodes"][0]["evidence"] = "events.jsonl:99999"
    assert blackbox.verify(bb, rogue_run)


def test_counterfactual_matches_unprotected_twin(rogue_run):
    out = counterfactual.run(rogue_run)
    assert out["label"] == "COUNTERFACTUAL (re-simulated without shield)"
    assert out["matches_recorded_unprotected"] is True
    assert out["counterfactual"]["P"]["violation_steps"] > 0
    assert (rogue_run / "counterfactual.npz").exists()
