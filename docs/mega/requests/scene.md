# Requests from the scene stream (for the integrator and the named owners)

The scene stream changed only `host_sim/world/scene/**` and its own docs. Each item below asks for a change outside those paths.

## R1 Evidence and notices location (integrator)
The task told this stream to own only `host_sim/world/scene/**`. So the evidence is in
`host_sim/world/scene/evidence/<run_id>/` and the licence notes are in `host_sim/world/scene/NOTICE.md`.
Contract §8 gives each stream `codelab/evidence/<stream>/**` and `third_party/notices/<stream>.md`. If you want them
there, move them unchanged (`git mv`); the manifest sha256 values stay valid. `render_check --out <dir>` writes
anywhere.

## R2 Integrator option conflict when Gen3 is attached (world compose / robot)
`spec.attach(gen3, site="robot_mount", prefix="r_")` warns: *"integrator: parent has 0 (default), child has 3,
keeping parent value"*. The composed model therefore runs **Euler**, not Gen3's `implicitfast`. The scene does not
set `<option>` because the contract does not give it to the scene. Whoever composes (world.compose / robot) should
set `spec.option.integrator = mjINT_IMPLICITFAST` (and the timestep) on the parent spec after `build_scene`.

## R3 Tests collection (harden)
The tests are in `host_sim/world/scene/tests/` and have a local `conftest.py` that puts `host_sim/` on `sys.path`.
Add `world/scene/tests` to the `make test` / CI pytest paths. Render test runs only when `MUJOCO_GL=egl` is set
(GPU 1).

## R4 `empty` variant with planar2 (robot / scenarios)
`empty` puts `robot_mount` at z = 0.74 (contract-exact) with no cart under it (contract says floor, light,
robot_mount, cam_hero, cam_top only). The legacy 0.9 m planar2 pendulum hanging from 0.74 m would reach below the
floor plane (z = 0). Not tested here because planar2 is not on this branch. Either planar2's attach adds its own
pedestal/offset, or `legacy_pendulum` disables floor collision for the pendulum.

## R5 Free gel bottle (human stream `handover`, scenarios)
`scene_gel_bottle` is a static, top-level body by default. `world.scene.enable_free_gel_bottle(spec)` adds a free
joint `scene_gel_bottle_free` (tested: stays on the cart, < 2 mm drift, upright, over 2 s). It is opt-in because a
free joint placed in the world body before the robot shifts the robot's qpos addresses by 7. Callers that use it
must index joints by name (`m.joint("r_joint_1").qposadr`), not by `qpos[:7]`.

## R6 Ultrasound cart vs nurse path (human / scenarios)
`scene_us_machine` is at the contract position (1.05, −1.10). The nurse's walk from `nurse_door` (2.05, −2.0) to the
stop point (−0.10, −1.05) passes close to it: the straight segment comes within 0.42 m of the cart's centre
(computed), and the cart is about 0.55 × 0.50 m, so a body-width walker clips it. The human stream should route
the spline around it, e.g. via (1.6, −1.6) and (0.6, −1.55) (0.74 m and 0.64 m from the cart centre). Not checked here: the
nurse does not exist on this branch.

## R7 Robot/human/scan-window test doubles to replace after merge
`host_sim/world/scene/robot_double.py` attaches the unmodified Menagerie Gen3 (`/tmp/claude-1000/r3d/dl/...` or
`$AEGIS_MENAGERIE_GEN3`) and uses its own DLS IK. `checks.ASSUMED_WINDOWS_W` are assumed scan-window centres.
`robot_double.attach_gen3` already prefers `world.robot.load_robot("gen3")` when it is importable. After the robot
and human merges, re-run `python -m world.scene.render_check --all-cameras` and swap `ASSUMED_WINDOWS_W` for
`world.human.SCAN_WINDOWS`.

## R8 THIRD_PARTY.md (integrator)
Add a line from `host_sim/world/scene/NOTICE.md`: all scene textures and geometry are project-authored (procedural,
`texgen.py`); Pillow (HPND) is a build-time tool; Menagerie Gen3 (BSD-3) is used only as a test double.
