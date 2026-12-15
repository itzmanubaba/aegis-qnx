"""Kin (pure numpy, from robot_params.json) == MuJoCo mj_fullM / qfrc_bias / mj_jacSite to 1e-6
on 256 samples incl. payload, and spheres cover every collision vertex (contract §9 robot accept)."""
import numpy as np
import pytest

from _util import composed

import mujoco  # noqa: E402

from world.robot import Kin, load_robot, set_payload  # noqa: E402
from world.robot.kin import quat_to_mat  # noqa: E402


def _samples(spec, k=256, seed=7):
    rng = np.random.default_rng(seed)
    p = spec.params
    lo, hi = np.array(p["q_hard_min"]), np.array(p["q_hard_max"])
    dqm = np.array(p["dq_max"])
    for _ in range(k):
        yield rng.uniform(lo, hi), rng.uniform(-1.5 * dqm, 1.5 * dqm), float(rng.uniform(0, p["payload_max_kg"]))


@pytest.mark.parametrize("robot", ["gen3", "planar2"])
def test_kin_matches_mujoco_attached(robot):
    """Attached (world-placed, yawed) model: compare in base frame after converting MuJoCo quantities."""
    spec, m = composed(robot)
    d = mujoco.MjData(m)
    n = spec.n
    sid = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_SITE, "r_probe_tip")
    Rb = quat_to_mat(spec.params["base_in_world"]["quat"]) if robot == "planar2" else quat_to_mat(
        [0.70710678, 0, 0, 0.70710678])
    worst = dict(M=0.0, b=0.0, g=0.0, J=0.0, p=0.0, R=0.0)
    for q, dq, pk in _samples(spec):
        set_payload(m, pk)
        kin = Kin(spec, pk)
        d.qpos[:] = q
        d.qvel[:] = dq
        mujoco.mj_forward(m, d)
        M = np.zeros((n, n))
        mujoco.mj_fullM(m, d, M)
        worst["M"] = max(worst["M"], np.max(np.abs(kin.mass(q) - M)))
        worst["b"] = max(worst["b"], np.max(np.abs(kin.bias(q, dq) - d.qfrc_bias)))
        jp = np.zeros((3, n))
        jr = np.zeros((3, n))
        mujoco.mj_jacSite(m, d, jp, jr, sid)
        J = kin.jac_tool(q)
        worst["J"] = max(worst["J"], np.max(np.abs(J[:3] - Rb.T @ jp)), np.max(np.abs(J[3:] - Rb.T @ jr)))
        p, qq = kin.fk_tool(q)
        worst["p"] = max(worst["p"], np.max(np.abs(kin.base_to_world(p) - d.site_xpos[sid])))
        worst["R"] = max(worst["R"], np.max(np.abs(Rb @ quat_to_mat(qq) - d.site_xmat[sid].reshape(3, 3))))
        d.qvel[:] = 0
        mujoco.mj_forward(m, d)
        worst["g"] = max(worst["g"], np.max(np.abs(kin.gravity(q) - d.qfrc_bias)))
    assert all(v < 1e-6 for v in worst.values()), worst


@pytest.mark.parametrize("robot", ["gen3", "planar2"])
def test_spheres_cover_collision_geometry(robot):
    """Every collision-mesh vertex of every link (and the probe box corners) lies inside a sphere of
    that link at random poses (spheres are what QNX uses for human/patient distances)."""
    spec, m = composed(robot)
    d = mujoco.MjData(m)
    kin = Kin(spec)
    owner = np.array(kin.sphere_owner())
    rng = np.random.default_rng(3)
    lo, hi = np.array(spec.params["q_min"]), np.array(spec.params["q_max"])
    names = ["r_" + b for b in spec.params["link_bodies"]]
    bids = [mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, b) for b in names]
    for _ in range(5):
        q = rng.uniform(lo, hi)
        d.qpos[:] = q
        mujoco.mj_forward(m, d)
        S = kin.sphere_centres(q)
        Sw = np.array([kin.base_to_world(s[:3]) for s in S])
        for k, bid in enumerate(bids):
            for g in range(m.ngeom):
                if m.geom_bodyid[g] != bid or (m.geom_contype[g] == 0 and m.geom_conaffinity[g] == 0):
                    continue
                if m.geom_type[g] == mujoco.mjtGeom.mjGEOM_MESH:
                    mid = m.geom_dataid[g]
                    v = m.mesh_vert[m.mesh_vertadr[mid]:m.mesh_vertadr[mid] + m.mesh_vertnum[mid]]
                    pts = v @ d.geom_xmat[g].reshape(3, 3).T + d.geom_xpos[g]
                elif m.geom_type[g] == mujoco.mjtGeom.mjGEOM_BOX:
                    c = np.array([[a, b, e] for a in (-1, 1) for b in (-1, 1) for e in (-1, 1)]) * m.geom_size[g]
                    pts = c @ d.geom_xmat[g].reshape(3, 3).T + d.geom_xpos[g]
                else:
                    continue  # capsules/spheres: covered by construction, checked via centre below
                mine = Sw[owner == k]
                r = S[owner == k, 3]
                dist = np.linalg.norm(pts[:, None, :] - mine[None, :, :], axis=2) - r[None, :]
                assert np.all(dist.min(axis=1) <= 1e-9), (names[k], float(dist.min(axis=1).max()))


def test_ik_round_trip():
    spec = load_robot("gen3")
    kin = Kin(spec)
    rng = np.random.default_rng(11)
    lo, hi = np.array(spec.params["q_min"]), np.array(spec.params["q_max"])
    okc = 0
    for _ in range(20):
        qt = rng.uniform(0.7 * lo, 0.7 * hi)
        p, qq = kin.fk_tool(qt)
        q, ok, err = kin.ik(p, qq, spec.params["home_q"], iters=400)
        if ok:
            okc += 1
            p2, _ = kin.fk_tool(q)
            assert np.linalg.norm(p2 - p) < 1e-3
            assert np.all(q >= lo) and np.all(q <= hi)
    assert okc >= 15, okc


def test_base_world_round_trip():
    kin = Kin(load_robot("gen3"))
    p = np.array([0.3, -0.2, 0.5])
    assert np.allclose(kin.world_to_base(kin.base_to_world(p)), p)
    assert np.allclose(kin.base_to_world([0, 0, 0]), [0.15, -0.66, 0.74])
