"""Scene stream tests (contract §9 'scene'). Run: cd host_sim && .venv/bin/python -m pytest world/scene/tests -q"""
from __future__ import annotations

import math
import os

import mujoco
import numpy as np
import pytest

from world.scene import EMPTY_CAMERAS, SCENE_CAMERAS, SCENE_SITES, SCENE_VARIANTS, build_scene
from world.scene import checks as C
from world.scene import layout as L
from world.scene import texgen


def _compiled(variant):
    s = mujoco.MjSpec()
    build_scene(s, variant)
    m = s.compile()
    d = mujoco.MjData(m)
    mujoco.mj_forward(m, d)
    return m, d


@pytest.fixture(scope="module")
def icu():
    return _compiled("icu_bay")


@pytest.fixture(scope="module")
def robot_icu():
    try:
        return C.compose("icu_bay", robot=True)
    except C.RobotUnavailable as e:
        pytest.skip(str(e))


def test_api_constants():
    assert SCENE_VARIANTS == ("icu_bay", "empty")
    assert SCENE_CAMERAS == ("cam_hero", "cam_bedside", "cam_top", "cam_door", "cam_monitor", "cam_wide")
    for k in ("robot_mount", "iv_pump", "nurse_door"):
        assert k in SCENE_SITES
    assert SCENE_SITES["robot_mount"][0] == (0.15, -0.66, 0.74)
    np.testing.assert_allclose(SCENE_SITES["robot_mount"][1], (0.70710678, 0, 0, 0.70710678), atol=1e-8)


def test_unknown_variant():
    with pytest.raises(ValueError):
        build_scene(mujoco.MjSpec(), "operating_theatre")


@pytest.mark.parametrize("variant", SCENE_VARIANTS)
def test_variant_compiles_static_and_prefixed(variant):
    m, d = _compiled(variant)
    assert m.nq == 0 and m.nv == 0 and m.nmocap == 0 and m.nu == 0
    for objtype, n in ((mujoco.mjtObj.mjOBJ_BODY, m.nbody), (mujoco.mjtObj.mjOBJ_GEOM, m.ngeom),
                       (mujoco.mjtObj.mjOBJ_LIGHT, m.nlight), (mujoco.mjtObj.mjOBJ_MATERIAL, m.nmat),
                       (mujoco.mjtObj.mjOBJ_TEXTURE, m.ntex), (mujoco.mjtObj.mjOBJ_MESH, m.nmesh)):
        for i in range(n):
            nm = mujoco.mj_id2name(m, objtype, i)
            assert nm is None or nm == "world" or nm.startswith("scene_"), nm
    cams = tuple(m.cam(i).name for i in range(m.ncam))
    assert cams == (SCENE_CAMERAS if variant == "icu_bay" else EMPTY_CAMERAS)
    assert (m.vis.global_.offwidth, m.vis.global_.offheight) == (1920, 1080)


@pytest.mark.parametrize("variant", SCENE_VARIANTS)
def test_sites(variant):
    m, d = _compiled(variant)
    errs = C.site_errors(m, d, variant)
    assert errs["robot_mount"]["pos_err_m"] <= 0.005 and errs["robot_mount"]["quat_err"] < 1e-6
    for k, e in errs.items():
        assert e["pos_err_m"] <= 0.10, k


def test_contract_layout(icu):
    m, d = icu
    # mattress top z = 0.70, size 2.05 x 0.92, head end x = -1.02 (±0.10)
    g = m.geom("scene_mattress_core").id
    top = d.geom_xpos[g][2] + m.geom_size[g][2]
    assert abs(top - 0.70) <= 0.10
    assert abs(2 * m.geom_size[g][0] - 2.05) <= 0.10 and abs(2 * m.geom_size[g][1] - 0.92) <= 0.10
    assert abs((d.geom_xpos[g][0] - m.geom_size[g][0]) - (-1.02)) <= 0.10
    # room shell
    for b, want in (("scene_iv_pole", (-0.70, 0.62)), ("scene_ventilator", (-1.60, -0.75)),
                    ("scene_us_machine", (1.05, -1.10))):
        np.testing.assert_allclose(d.xpos[m.body(b).id][:2], want, atol=0.10, err_msg=b)
    np.testing.assert_allclose(d.xpos[m.body("scene_monitor").id], L.MONITOR_POS, atol=0.10)
    np.testing.assert_allclose(d.xpos[m.body("scene_overhead_light").id], L.OVERHEAD_LIGHT_POS, atol=0.10)
    # the patient-side rail (y > 0) is raised; the robot-side rail (y < 0) is lowered below the mattress top
    for seg in ("head", "foot"):
        gp, gr = m.geom(f"scene_bed_rail_p_{seg}").id, m.geom(f"scene_bed_rail_r_{seg}").id
        up = d.geom_xpos[gp][2] + m.geom_size[gp][2]
        down = d.geom_xpos[gr][2] + m.geom_size[gr][2]
        assert abs(up - (0.70 + L.RAIL_ABOVE_MATTRESS)) <= 0.10
        assert d.geom_xpos[gp][1] > 0 and d.geom_xpos[gr][1] < 0
        assert down < 0.70


def test_real_masses(icu):
    m, _ = icu
    for b, kg in L.MASSES_KG.items():
        assert m.body_mass[m.body(b).id] == pytest.approx(kg), b
        assert (m.body_inertia[m.body(b).id] > 0).all(), b
    assert m.body_mass[m.body("scene_gel_bottle").id] == pytest.approx(0.28)


def test_lights_materials(icu):
    m, _ = icu
    names = [m.light(i).name for i in range(m.nlight)]
    for need in ("scene_light_overhead", "scene_light_window", "scene_light_monitor"):
        assert need in names
    assert m.light_castshadow[m.light("scene_light_overhead").id]
    mats = [m.mat(i).name for i in range(m.nmat)]
    assert "scene_monitor_screen" in mats and "scene_us_screen" in mats
    assert m.mat_emission[m.mat("scene_monitor_screen").id] > 0
    assert sum(m.mat_reflectance > 0) >= 3
    assert sum((m.mat_texid >= 0).any(axis=1)) >= 8


def test_free_objects_outside_reach_sphere(icu):
    m, d = icu
    for k, v in C.reach_sphere_distances(m, d).items():
        assert v > L.REACH_KEEPOUT_R, (k, v)


def test_textures_reproducible():
    assert texgen.check() == []


def test_robot_home_no_scene_contact(robot_icu):
    m, d, _ = robot_icu
    assert C.scene_contacts(m, d) == []
    clr = C.min_clearance(m, d, C.robot_collision_geoms(m), C._near_scene_geoms(m, d))
    assert clr[0] > 0.02, clr


def test_robot_scan_path_no_scene_contact(robot_icu):
    m, d, _ = robot_icu
    r = C.scan_path_check(m, d, steps_per_leg=15)
    assert r.contacts == 0 and r.min_clearance_m > 0, r
    for name, w in r.windows.items():
        assert w["ik_err_contact_m"] < 2e-3, (name, w)


def test_robot_attached_keeps_scene_static(robot_icu):
    m, _, _ = robot_icu
    assert m.nq == 7 and m.nmocap == 0     # scene adds no DOF


@pytest.mark.gpu
@pytest.mark.skipif(os.environ.get("MUJOCO_GL") != "egl", reason="needs MUJOCO_GL=egl (GPU 1)")
def test_render_cam_hero():
    from world.scene.render_check import non_background_fraction
    m, d = _compiled("icu_bay")
    r = mujoco.Renderer(m, 270, 480)
    r.update_scene(d, "cam_hero")
    img = r.render()
    opt = mujoco.MjvOption()
    opt.geomgroup[:] = 0
    r.update_scene(d, "cam_hero", scene_option=opt)
    bg = r.render()
    assert non_background_fraction(img, bg) > 0.30
    assert math.isfinite(float(img.mean())) and 30 < img.mean() < 220


def test_free_gel_bottle_settles_on_cart():
    from world.scene import enable_free_gel_bottle
    s = mujoco.MjSpec()
    build_scene(s, "icu_bay")
    enable_free_gel_bottle(s)
    enable_free_gel_bottle(s)          # idempotent
    m = s.compile()
    d = mujoco.MjData(m)
    assert m.nq == 7 and m.joint("scene_gel_bottle_free").type == mujoco.mjtJoint.mjJNT_FREE
    b = m.body("scene_gel_bottle").id
    assert m.body_mass[b] == pytest.approx(0.28)
    mujoco.mj_forward(m, d)
    p0 = d.xpos[b].copy()
    for _ in range(int(2.0 / m.opt.timestep)):
        mujoco.mj_step(m, d)
    assert np.linalg.norm(d.xpos[b] - p0) < 2e-3          # stays on the cart top
    assert d.xmat[b].reshape(3, 3)[2, 2] > 0.999           # stays upright
    with pytest.raises(ValueError):
        enable_free_gel_bottle(mujoco.MjSpec())
