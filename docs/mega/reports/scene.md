# Scene stream report (`mega/scene`)

SIMULATED ENVIRONMENT. Every image here is a MuJoCo render of a modelled ICU bay, not a photograph. Not certified.
Not a medical device.

## What was built (all in `host_sim/world/scene/`)

| File | What it does |
|---|---|
| `__init__.py` | Contract §5.2 API: `build_scene(spec, variant)`, `SCENE_SITES`, `SCENE_CAMERAS`, `SCENE_VARIANTS == ("icu_bay", "empty")`. Extras: `EMPTY_CAMERAS`, `SCENE_MASSES_KG`, opt-in `enable_free_gel_bottle(spec)`. Unknown variant raises `ValueError`. |
| `layout.py` | All contract §1.2 numbers in one place (room, bed, cart, robot_mount, IV pole/pump, monitor, ventilator, ultrasound, light, door, window), the site table, and 27 design-value masses. |
| `build.py` | The builder, from primitives plus two procedural quad meshes. |
| `_kit.py` | Helpers: name-prefixed materials, textures, bodies with explicit inertia, geoms, `look_at_quat`. |
| `texgen.py` | Deterministic procedural textures (15 PNGs, 3.5 MB, seeded FFT spectral noise, seamless). `--check` regenerates them and compares byte-for-byte. |
| `checks.py` | Measurements on the compiled model: site pose error, reach-sphere distances, robot-vs-scene contacts, minimum clearance (`mj_geomDistance`) at home and along an IK scan path, `mj_step` cost. |
| `robot_double.py` | **Test double.** Attaches the unmodified Menagerie Gen3 at `robot_mount` with prefix `r_` and runs damped-least-squares IK. Prefers `world.robot` when it is importable. |
| `render_check.py` | Acceptance run. Renders with native EGL on GPU 1 and writes `evidence/<run_id>/` (`manifest.json` in `aegis.evidence.v2`, `stats.json`, JPEG stills). Exit 1 on any FAIL. |
| `tests/` | 16 pytest tests. |
| `NOTICE.md` | Provenance and licences. Everything in the scene is project-authored; the Gen3 test double is BSD-3. |

**`icu_bay` contents (as compiled):** 31 bodies, 544 geoms (110 collidable), 8 lights (2 cast shadows), 50 materials, 16 textures, 6 cameras.
- **Room and building:**
  - 5.0 × 4.5 × 2.8 m bay with a 12 cm wall shell.
  - Textured terrazzo-linoleum floor, painted walls, and a 0.6 m ceiling-tile grid with troffers, a diffuser, a smoke detector, sprinklers and a ceiling lift rail.
  - Cove base and crash rails.
  - Door opening on y = −2.25 with an open sliding glass leaf, a sign, a sanitizer dispenser and a corridor strip.
  - Window on +X with a venetian blind and an emissive night-city backdrop (a "skybox through the window"), plus a night gradient skybox.
- **Bed and robot cart:**
  - ICU bed: mattress top z = 0.70, 2.05 × 0.92, head end x = −1.02. Head- and footboards, column lift, casters, pillow, blanket.
  - Patient-side (+Y) rails raised 0.28 m above the mattress; robot-side (−Y) rails lowered below it.
  - Robot cart with locked casters, drawer, handle and a decorative e-stop. `robot_mount` is at (0.15, −0.66, 0.74), quat (0.7071, 0, 0, 0.7071) exactly.
  - 0.28 kg gel bottle on the cart.
- **Clinical equipment:**
  - IV pole (5-leg base) with IV bag, infusion pump and giving set; `iv_pump` site at z 1.2.
  - Patient monitor on a headwall arm, with emissive screen material `scene_monitor_screen` (bezel and grid only: no waveforms, no numbers).
  - Ventilator with humidifier and parked circuit hoses.
  - Ultrasound cart with console, probe cable, gel warmer and a DECORATIVE speckle screen `scene_us_screen`.
  - Headwall gas panel (O2/air/vac, flowmeter, suction canister).
  - Overhead exam light and crash cart.
- **Furniture and fittings:** curtains, sink, recliner chair, bin, sharps container, counter with wall cabinets, bedside cabinet, overbed table, and a clock reading 03:12.
- **Cameras:** `cam_hero`, `cam_bedside`, `cam_top`, `cam_door`, `cam_monitor`, `cam_wide`.
- **Visual settings:** 1920 × 1080 offscreen buffer, 4096 shadow map, 8× MSAA, haze.

**`empty` variant:** checker floor, 2 lights, `robot_mount`, `cam_hero`, `cam_top`.

All scene bodies are static (no joints, no mocap), so `build_scene` adds 0 to nq/nv/nmocap. Decorative geoms are
group 1 with contype = conaffinity = 0. Physical geoms are group 0.

## Commands run and real results

Python is `/home/cc/work/aegis-qnx/host_sim/.venv/bin/python` (mujoco 4.1.0). All commands ran from `host_sim/`.
None of them bind ports, so `flock` was not needed.

1. `python -m world.scene.texgen --check` → 15 × `ok`, exit 0. The committed PNGs match a fresh regeneration byte-for-byte.
2. `MUJOCO_GL=egl MUJOCO_EGL_DEVICE_ID=1 taskset -c 8-47 python -m pytest world/scene/tests -q -p no:cacheprovider`
   → `16 passed, 1 warning in 22.71s` at 486da57. The warning is the Gen3 attach integrator conflict; see requests R2.
3. `MUJOCO_GL=egl MUJOCO_EGL_DEVICE_ID=1 taskset -c 8-47 python -m world.scene.render_check --all-cameras`
   → **24/24 PASS** on a clean tree at 4e8b350. Evidence: `host_sim/world/scene/evidence/20261215T120243Z_4e8b350_21e7/`
   (manifest + stats + 6 stills, 1.4 MB). Values from `stats.json`:

| Measurement | Value |
|---|---|
| `cam_hero` non-background fraction | 0.966 (threshold 0.30) |
| Other cameras, non-background fraction | 0.974–0.994 |
| `cam_hero` render time, 1920×1080 | 0.015 s |
| `robot_mount` site error | 0.0 m, quat 1.7e-9 |
| Every other site | 0.0 m |
| Total scene mass | 765.33 kg, every body equal to its design value |
| Distance from `robot_mount` to listed free objects | min 1.56 m (`scene_bin`), all > 1.0 m |
| Gen3 at home | 0 robot–scene contacts; min clearance 0.159 m (shoulder link to cart top) |
| Scan path | 520 samples: home → above/contact/above for RUQ, LUQ, SUBX, SUPRA → home |
| Scan path, robot–scene contacts | 0 |
| Scan path, min clearance | 0.159 m |
| Scan path, IK residual | < 1e-4 m at every window |

   RUQ and SUPRA were reached tool-down. LUQ and SUBX were not reachable tool-down from this mount (residual 0.05–0.07 m), so the check used a probe tilted 45° toward +Y, which converges.

4. `mj_step` cost, best of 7 × 1000 steps, pinned to one core: **icu_bay + Gen3 57.9 µs, empty + Gen3 28.8 µs** (from the evidence run; an earlier run gave 57.3 / 28.4). The host is shared, so this is a rough figure only.
5. GPU check: during an EGL render with `MUJOCO_EGL_DEVICE_ID=1`, `nvidia-smi pmon` showed the graphics context (type G) on GPU 1 and nothing from this process on GPU 0.
6. Opt-in free gel bottle: with `enable_free_gel_bottle`, after 2 s of `mj_step` it drifted 0.11 mm, stayed upright (R33 = 0.99999993) with 4 contacts on the cart top. This is a test. The first attempt failed: the bottle slid off because its COM was at the contact plane. Fixed by putting the COM at mid-height.
7. Lint: `pyflakes` reports one intentional re-export (`RobotUnavailable` in `checks.py`). A grep found none of the banned words except the required "Not certified. Not a medical device." line.

The stills were inspected by eye during development. Camera poses, troffer fill light, key light cone, overbed-table position and the ultrasound screen yaw were tuned from those looks.

## Findings addressed
- **3D1-03 (rendering):** a separate visual scene gives lights, textured floor, skybox, named cameras and a 1920×1080 offscreen buffer. The native EGL render on GPU 1 was measured (cam_hero 0.966 non-background, mean luma 93).
- **L-23 (room part):** the medical setting is a concrete, labelled-simulated ICU bay with real clinical equipment placement. The probe task, hazards and standards vocabulary belong to other streams.
- **REALISM1-07 (environment part):** the bed, cart, equipment and furniture are collidable MuJoCo geoms with real masses, so robot contacts with them are real MuJoCo contacts. Keep-out CBFs, the patient and the nurse belong to qnx-core and human.

## What does not work yet / not tested
- **No patient or nurse in any test or still.** The human stream is not on this branch. The scan windows are assumed centres (`checks.ASSUMED_WINDOWS_W`, labelled TEST DOUBLE). The clearance check covers robot vs scene only, not robot vs patient.
- **Robot is the Menagerie Gen3 test double**, loaded from the read-only clone at `/tmp/claude-1000/r3d/dl/mujoco_menagerie`, not from `world.robot`. Tests skip the robot checks if no Gen3 file is found.
- **The composed model runs Euler,** not Gen3's implicitfast, unless the composer sets it (R2).
- **`empty` + planar2 not tested** (planar2 not on this branch). A hanging 0.9 m pendulum from z 0.74 m would reach below the floor (R4).
- **Ultrasound cart vs nurse walk:** the straight-line path comes within 0.42 m of the cart centre, so the human stream needs to route around it (R6).
- **Not photoreal:**
  - Primitive geometry and MuJoCo's native renderer. Metallic/roughness are set on the materials, but I did not check whether the native renderer uses them; the look relies on specular, shininess and reflectance.
  - Textures are procedural.
  - The pillow is a flat ellipsoid.
  - The monitor shows no vitals by design; the renderers must draw them.
- **Evidence and notices location:** they are under `host_sim/world/scene/` rather than `codelab/evidence/scene/` and `third_party/notices/scene.md` (R1).

## Commits on `mega/scene`
- fab9f00 textures
- d0e1925 builder
- 72f4a15 checks / test double / render_check / tests
- b427021 free gel bottle
- 4e8b350 cam_hero reframe
- 486da57 evidence
- f550704 this report and `docs/mega/requests/scene.md`
