"""Tests for world.human (contract §5.3 API, §9 human acceptance). Run: pytest host_sim/world/human/tests"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path

import mujoco
import numpy as np
import pytest

import world.human as H
from world.human import (SCAN_WINDOWS, SKIN_FORCE_CURVE, HumanAnimator, Sphere, attach_humans)
from world.human.body import PEOPLE
from world.human.spheres import SEGMENT_SPHERES, sample_geom_surface
from world.human.tests.tools import testbed

REPO = Path(__file__).resolve().parents[4]


@pytest.fixture(scope="module")
def model():
    s = mujoco.MjSpec()
    s.worldbody.add_geom(name="floor", type=mujoco.mjtGeom.mjGEOM_PLANE, size=[5, 5, 0.1])
    s.worldbody.add_geom(name="mattress", type=mujoco.mjtGeom.mjGEOM_BOX, size=[1.025, 0.46, 0.09],
                         pos=[0.005, 0, 0.61])  # TEST DOUBLE (contract §10.3)
    attach_humans(s)
    return mujoco.MjSpec, s.compile()


def _anim(m, seed=0):
    a = HumanAnimator(m, seed=seed)
    a.start("iv_reach", 1.0)
    a.trigger("cough", 2.0)
    a.trigger("arm_lift", 3.0)
    return a


def test_api_names():
    for n in ("attach_humans", "HumanAnimator", "SCAN_WINDOWS", "SKIN_FORCE_CURVE", "Sphere"):
        assert hasattr(H, n)
    assert Sphere._fields == ("c_w", "r", "v_w", "human_id", "kind")
    assert set(SCAN_WINDOWS) == {"RUQ", "LUQ", "SUBX", "SUPRA"}
    for w, v in SCAN_WINDOWS.items():
        assert v["site"] == f"patient_scan_{w}"
        assert abs(np.linalg.norm(v["normal_w"]) - 1) < 1e-5 and abs(np.linalg.norm(v["axis_w"]) - 1) < 1e-5
        assert abs(np.dot(v["normal_w"], v["axis_w"])) < 1e-5
        assert v["normal_w"][2] > 0.3  # faces up, out of the patient


def test_model_structure(model):
    _, m = model
    for who, person in PEOPLE.items():
        for seg in person.segments:
            b = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, f"{person.prefix}_{seg}")
            assert b >= 0 and m.body_mocapid[b] >= 0
    for w in SCAN_WINDOWS:
        assert mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_SITE, f"patient_scan_{w}") >= 0
    assert m.nq == 0  # humans add no DOFs


def test_partial_cast():
    s = mujoco.MjSpec()
    attach_humans(s, cast=("patient",))
    m = s.compile()
    a = HumanAnimator(m)
    assert a.cast == ("patient",)
    assert all(sp.human_id == 1 for sp in a.spheres(0.0))


def test_no_contacts_with_static_world_or_each_other(model):
    _, m = model
    d = mujoco.MjData(m)
    a = _anim(m)
    for t in np.arange(0, 20, 0.25):
        a.apply(float(t), d)
        mujoco.mj_forward(m, d)
        assert d.ncon == 0, f"t={t}: {d.ncon} contacts between humans/static geoms"


def test_deterministic_and_order_independent(model):
    _, m = model
    d1, d2 = mujoco.MjData(m), mujoco.MjData(m)
    a1, a2 = _anim(m, 7), _anim(m, 7)
    ts = np.linspace(0, 16, 97)
    out1 = []
    for t in ts:
        a1.apply(float(t), d1)
        out1.append((d1.mocap_pos.copy(), d1.mocap_quat.copy()))
    for i in reversed(range(len(ts))):  # reverse order, fresh animator
        a2.apply(float(ts[i]), d2)
        assert np.array_equal(d2.mocap_pos, out1[i][0]) and np.array_equal(d2.mocap_quat, out1[i][1])
    # different seed -> different gait details
    a3 = _anim(m, 8)
    a3.apply(2.5, d2)
    a1.apply(2.5, d1)
    assert not np.allclose(d1.mocap_pos, d2.mocap_pos)


def test_interpolation_error_small(model):
    _, m = model
    a = _anim(m)
    worst = 0.0
    for t in np.arange(0.0013, 16, 0.0371):
        I = a.poses(float(t))
        E = a.exact_poses(float(t))
        for who in I:
            for seg, (p, R) in I[who].items():
                worst = max(worst, float(np.linalg.norm(p - E[who][seg][0])))
    assert worst < 2.0e-3, worst


def test_apply_is_fast(model):
    _, m = model
    d = mujoco.MjData(m)
    a = _anim(m)
    for t in np.arange(0, 1.0, 0.001):  # warm the cache like a 1 kHz plant would
        a.apply(4.0 + t, d)
    t0 = time.perf_counter()
    n = 2000
    for k in range(n):
        a.apply(6.0 + k * 0.001, d)
    per = (time.perf_counter() - t0) / n
    assert per < 1e-3, f"{per * 1e3:.3f} ms per apply"


def test_patient_breathing_and_cough(model):
    _, m = model
    a = HumanAnimator(m, seed=0)
    a.trigger("cough", 5.0)
    z = [a.poses(float(t))["patient"]["abdomen"][0][2] for t in np.arange(0, 4.3, 0.01)]
    amp = (max(z) - min(z)) / 2
    assert 0.005 < amp < 0.007, amp  # +-6 mm
    zc = [a.poses(float(t))["patient"]["abdomen"][0][2] for t in np.arange(4.9, 5.6, 0.005)]
    base = [a.poses(float(t))["patient"]["abdomen"][0][2] for t in np.arange(4.9, 5.6, 0.005)]
    b = HumanAnimator(m, seed=0)
    base = [b.poses(float(t))["patient"]["abdomen"][0][2] for t in np.arange(4.9, 5.6, 0.005)]
    jump = max(np.subtract(zc, base))
    assert 0.012 < jump < 0.018, jump  # +15 mm cough


def test_arm_lift_passes_ruq(model):
    _, m = model
    a = HumanAnimator(m, seed=0)
    a.trigger("arm_lift", 1.0)
    ruq = np.asarray(SCAN_WINDOWS["RUQ"]["pos_w"])
    dmin = min(np.linalg.norm(a.poses(float(t))["patient"]["r_hand"][0] - ruq) for t in np.arange(1.0, 2.3, 0.01))
    assert dmin < 0.10, dmin
    # back at rest after the lift
    r0 = a.poses(0.5)["patient"]["r_hand"][0]
    r1 = a.poses(3.0)["patient"]["r_hand"][0]
    assert np.linalg.norm(r1 - r0) < 0.02


def test_nurse_iv_reach_timeline(model):
    _, m = model
    a = HumanAnimator(m, seed=0)
    t_start = a.start("iv_reach", 38.0)
    ev = a.events(0, 100)
    kinds = [e["kind"] for e in ev]
    assert kinds == ["human_enter", "human_reach_peak", "human_exit"]
    assert 38.0 < ev[0]["t"] < 39.0
    assert ev[2]["t"] <= 52.0 + 1e-6, ev[2]["t"]
    peak = a.poses(ev[1]["t"] + 1.0)["nurse"]["r_hand"][0]
    assert np.linalg.norm(peak - np.asarray(H.REACH_PEAK)) < 0.10
    stop = a.poses(ev[1]["t"] - 2.5)["nurse"]["pelvis"][0]
    # outside the room before/after
    assert a.poses(30.0)["nurse"]["pelvis"][0][1] < -2.25
    assert a.poses(53.0)["nurse"]["pelvis"][0][1] < -2.25
    assert t_start == 38.0


def test_script_queueing_and_variants(model):
    _, m = model
    a = HumanAnimator(m, seed=0)
    t1 = a.start("iv_reach", 0.0)
    t2 = a.start("handover", 5.0)  # overlaps -> queued after iv_reach
    assert t1 == 0.0 and t2 > 5.0
    with pytest.raises(ValueError):
        a.start("moonwalk", 1.0)
    with pytest.raises(ValueError):
        a.trigger("sneeze", 1.0)
    from world.human.scripts import CART_DROP, NurseScript, seed_params
    fast = NurseScript("fast_lean", seed_params(0))
    slow = NurseScript("iv_reach", seed_params(0))
    assert fast.tm.lean == pytest.approx(slow.tm.lean / 2)
    b = HumanAnimator(m, seed=0)
    b.start("handover", 0.0)
    ev = {e["kind"]: e["t"] for e in b.events(-1, 100)}
    hand = b.poses(ev["human_reach_peak"] + 0.3)["nurse"]["r_hand"][0]
    assert np.linalg.norm(hand - CART_DROP) < 0.08


def test_spheres_cover_every_collidable_geom(model):
    _, m = model
    a = _anim(m)
    for t in (0.0, 2.1, 3.6, 7.0):
        sph = a.spheres(t)
        P = a.poses(t)
        assert all(math.isfinite(s.r) and np.all(np.isfinite(s.c_w)) and np.all(np.isfinite(s.v_w)) for s in sph)
        for who, person in PEOPLE.items():
            hid = H.body.HUMAN_IDS[who]
            C = np.array([s.c_w for s in sph if s.human_id == hid])
            R = np.array([s.r for s in sph if s.human_id == hid])
            for seg in person.segments.values():
                p, Rm = P[who][seg.name]
                for g in seg.geoms:
                    if not g.collide:
                        continue
                    pts = p + sample_geom_surface(g, 30) @ Rm.T
                    gap = np.min(np.linalg.norm(pts[:, None, :] - C[None], axis=2) - R[None], axis=1)
                    assert gap.max() < 0.02, (t, who, g.name, float(gap.max()))


def test_sphere_kinds_and_velocity(model):
    _, m = model
    a = _anim(m)
    sph = a.spheres(2.0)
    kinds = {s.kind for s in sph if s.human_id == 1}
    assert kinds == {2, 3, 4}
    assert {s.kind for s in sph if s.human_id == 2} == {1}
    # nurse walking at ~1.1 m/s -> pelvis sphere speed in a sane range
    sp = [np.linalg.norm(s.v_w) for s, seg in zip(sph, a.sphere_segments()) if seg == "nurse_pelvis"]
    assert 0.6 < max(sp) < 1.8, sp
    # CONTACT_OK spheres sit under the skin at the scan windows (inscribed, <= 5 mm inside)
    ok = [s for s in a.spheres(0.0) if s.kind == 4]
    for w in ("RUQ", "LUQ", "SUBX"):
        pw = np.asarray(SCAN_WINDOWS[w]["pos_w"])
        gap = min(np.linalg.norm(pw - s.c_w) - s.r for s in ok)
        assert -0.001 < gap < 0.012, (w, gap)


def test_skin_force_curve_measured():
    assert len(SKIN_FORCE_CURVE) >= 3
    xs = [x for x, _ in SKIN_FORCE_CURVE]
    fs = [f for _, f in SKIN_FORCE_CURVE]
    assert xs == sorted(xs) and fs == sorted(fs)
    f6 = np.interp(0.006, xs, fs)
    assert 6.0 < f6 < 10.0, f6
    ev = json.loads((REPO / "codelab/evidence/human/skin_force_curve.json").read_text())
    rows = ev["config_A_gen3_probe"]["RUQ"]
    assert [(r["indentation_m"], r["contact_force_n"]) for r in rows] == [tuple(p) for p in SKIN_FORCE_CURVE]


needs_gen3 = pytest.mark.skipif(not testbed.have_gen3(), reason="Menagerie Gen3 clone not available")


@needs_gen3
def test_staged_contact_nonzero_force():
    from world.human.tests.tools.measure_skin import measure_gen3
    rows = measure_gen3(("RUQ",), (8.0,))["RUQ"]
    assert rows[0]["contact_force_n"] > 7.0 and rows[0]["indentation_m"] > 0.003


@needs_gen3
def test_iv_reach_within_0p15_of_robot_forearm():
    from world.human.tests.tools.measure_proximity import run
    res = run("iv_reach", 0, dt=0.02, windows=("RUQ",))
    best = res["windows"]["RUQ"]["min_hand_forearm_to_robot_forearm"]["min_m"]
    assert 0.0 < best <= 0.15, best


def test_bake_is_bit_identical(model):
    _, m = model
    a, b = _anim(m, 3), _anim(m, 3)
    a.bake(0.0, 6.0, processes=4)
    d1, d2 = mujoco.MjData(m), mujoco.MjData(m)
    for t in np.arange(0.0, 6.0, 0.0013):
        a.apply(float(t), d1)
        b.apply(float(t), d2)
        assert np.array_equal(d1.mocap_pos, d2.mocap_pos) and np.array_equal(d1.mocap_quat, d2.mocap_quat)


def test_no_pose_pops(model):
    """Segment speeds stay human-scale everywhere (catches IK flips / script-boundary jumps)."""
    _, m = model
    a = HumanAnimator(m, seed=0)
    a.start("iv_reach", 0.5)
    a.start("handover", 15.0)
    a.trigger("arm_lift", 2.0)
    a.trigger("cough", 4.0)
    prev, vmax = None, 0.0
    for t in np.arange(0.0, 26.0, 0.002):
        P = a.exact_poses(float(t))
        cur = np.array([v[0] for w in P for v in P[w].values()])
        if prev is not None:
            vmax = max(vmax, float(np.max(np.linalg.norm(cur - prev, axis=1))) / 0.002)
        prev = cur
    assert vmax < 6.5, vmax


def test_sphere_arrays_equal_spheres(model):
    """Integrator fast path (World calls sphere_arrays at 500 Hz): exactly the values of spheres()."""
    an = _anim(model[1], seed=3)
    for t in np.arange(0.0, 9.0, 0.173):
        sp = an.spheres(float(t))
        C, R, V, Hid, K = an.sphere_arrays(float(t))
        assert np.array_equal(C, np.array([s.c_w for s in sp]))
        assert np.array_equal(V, np.array([s.v_w for s in sp]))
        assert np.array_equal(R, np.array([s.r for s in sp]))
        assert np.array_equal(Hid, np.array([s.human_id for s in sp]))
        assert np.array_equal(K, np.array([s.kind for s in sp]))
