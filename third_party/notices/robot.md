## Robot models (robot stream)

### MuJoCo Menagerie — Kinova Gen3 (`kinova_gen3`)

- Source: https://github.com/google-deepmind/mujoco_menagerie, commit
  `c78175e250ba36b0c131b8886bdce64eb77bb22a`, directory `kinova_gen3/`.
- Vendored **unmodified** in `third_party/menagerie/kinova_gen3/` (`gen3.xml`, `scene.xml`, `LICENSE`,
  `README.md`, `CHANGELOG.md`, `assets/*.stl`). Byte identity is pinned by
  `third_party/menagerie/MANIFEST.sha256` and tested (`host_sim/world/robot/tests/test_vendor.py`).
- Licence: **BSD-3-Clause**, `Copyright (c) 2018, Kinova inc.` — full text in
  `third_party/menagerie/kinova_gen3/LICENSE` (kept verbatim, as the licence requires for redistribution).
- The upstream README states the MJCF is derived from Kinova's public `ros_kortex` URDF.
- Derived work (project-authored, SIMULATION): `host_sim/world/robot/gen3/gen3_torque.xml` is generated
  from the vendored file by `python -m world.robot.build`: position servos replaced by torque motors,
  joint hard stops (simulated ±2.90 rad stops on the continuous joints 1/3/5/7), damping/friction design
  values, a base/shoulder contact exclude, and a project-authored ultrasound probe, payload body,
  force/torque sensors and tool camera. The probe is not a model of any real product.

### MuJoCo Menagerie — MS-Human-700 (`ms_human_700`), Tier B, VISUAL ONLY

- Source: same repository and commit (`c78175e250ba36b0c131b8886bdce64eb77bb22a`), directory
  `ms_human_700/`; upstream origin https://github.com/LNSGroup/MS-Human-700 (Zuo, He, Shao, Sui,
  ICRA 2024 — cite as in its README).
- Vendored **unmodified** in `third_party/menagerie/ms_human_700/` (`MS-Human-700.xml`, `scene.xml`,
  `LICENSE`, `README.md`, `CHANGELOG.md`, `assets/**`; the preview PNGs and the locomotion/manipulation
  variants are not vendored). Pinned by the same `MANIFEST.sha256`.
- Licence: **Apache-2.0** (full text in `third_party/menagerie/ms_human_700/LICENSE`; no NOTICE file upstream).
- Intended use: x-ray skeleton visual for the human/render streams. It is a simulated musculoskeletal
  model, not patient anatomy data.

### planar2

Project-authored 2-DOF pendulum (`host_sim/world/robot/planar2/planar2.xml`), ported from the v1
`host_sim/plant.py`. No third-party content.
