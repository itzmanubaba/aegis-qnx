"""robot_params.json: schema aegis.robot.v1, digest, computed a_brake/e_tau, dyn_samples.csv (§2.4)."""
import csv
import json

import numpy as np
import pytest

from _util import HOST_SIM

from world.robot import Kin, load_robot  # noqa: E402
from world.robot.build import digest  # noqa: E402

KEYS = ["schema", "robot", "robot_id", "n", "source", "joint_names", "link_bodies", "q_min", "q_max",
        "q_hard_min", "q_hard_max", "limit_kind", "delta", "dq_max", "tau_max", "tau_cont", "armature", "damping",
        "frictionloss", "a_brake", "e_tau", "payload_nominal_kg", "payload_max_kg", "chain", "base", "tool",
        "spheres", "base_in_world", "home_q", "reach_check", "verification", "verified", "digest"]


@pytest.mark.parametrize("robot,rid,n", [("gen3", 2, 7), ("planar2", 1, 2)])
def test_schema_and_digest(robot, rid, n):
    p = load_robot(robot).params
    for k in KEYS:
        assert k in p, k
    assert p["robot_id"] == rid and p["n"] == n
    assert p["digest"] == digest(p)
    for k in ("q_min", "q_max", "q_hard_min", "q_hard_max", "dq_max", "tau_max", "tau_cont", "armature", "damping",
              "frictionloss", "a_brake", "e_tau", "home_q"):
        assert len(p[k]) == n and all(np.isfinite(p[k])), k
    assert len(p["chain"]) == n and len(p["spheres"]) == len(p["link_bodies"]) == n + 1
    assert all(1 <= len(s) <= 4 for s in p["spheres"])
    assert np.all(np.array(p["q_hard_min"]) < np.array(p["q_min"]) - p["delta"])
    assert np.all(np.array(p["q_hard_max"]) > np.array(p["q_max"]) + p["delta"])
    json.dumps(p, allow_nan=False)


@pytest.mark.parametrize("robot", ["gen3", "planar2"])
def test_verification_and_brake(robot):
    p = load_robot(robot).params
    v = p["verification"]
    assert v["ok"] and v["grid_samples"] == 4096
    assert v["max_rel_err_M"] < 1e-6 and max(v["max_abs_err_bias_nm"]) < 1e-6
    assert min(p["a_brake"]) >= 2.0, "contract §2.2: a_brake >= 2.0 rad/s^2 required"
    assert all(e > 0 for e in p["e_tau"])


def test_gen3_tool():
    t = load_robot("gen3").params["tool"]
    assert t["mass"] == pytest.approx(0.25)
    assert t["parent"] == "bracelet_link" and t["probe_normal"] == [0.0, 0.0, 1.0]
    assert t["probe_tip"] == pytest.approx([0, 0, 0.14])


@pytest.mark.parametrize("robot", ["gen3", "planar2"])
def test_dyn_samples_csv_matches_kin(robot):
    spec = load_robot(robot)
    n = spec.n
    rows = list(csv.reader((HOST_SIM / "world" / "robot" / robot / "dyn_samples.csv").open()))
    hdr, body = rows[0], rows[1:]
    assert len(body) == 256 and len(hdr) == 2 * n + 1 + n * n + 2 * n
    for r in body[::8]:
        v = np.array(r, float)
        q, dq, pk = v[:n], v[n:2 * n], v[2 * n]
        M = v[2 * n + 1:2 * n + 1 + n * n].reshape(n, n)
        b = v[2 * n + 1 + n * n:2 * n + 1 + n * n + n]
        g = v[-n:]
        kin = Kin(spec, pk)
        assert np.max(np.abs(kin.mass(q) - M)) < 1e-9
        assert np.max(np.abs(kin.bias(q, dq) - b)) < 1e-9
        assert np.max(np.abs(kin.gravity(q) - g)) < 1e-9


def test_reach_check_fields():
    rc = load_robot("gen3").params["reach_check"]
    for k in ("reach_m", "base_to_head_m", "base_to_nurse_hand_m", "head_reachable", "nurse_reachable"):
        assert k in rc
    assert rc["base_to_head_m"] == pytest.approx(np.linalg.norm(
        Kin(load_robot("gen3")).world_to_base([-0.78, 0.0, 0.82])))


@pytest.mark.xfail(strict=True, reason="MEASURED: with the contract §1.2 robot_mount (0.15,-0.66,0.74) the closest "
                   "robot sphere stays ~1.4 cm outside the 0.10 m head radius and ~8 cm from the nurse hand point; "
                   "see docs/mega/requests/robot.md (mount move proposal). Flip when scene/human move the mount.")
def test_contract_acceptance_head_and_nurse_reachable():
    rc = load_robot("gen3").params["reach_check"]
    assert rc["head_reachable"] and rc["nurse_reachable"]
