# render-native report (branch `mega/render-native`)

## What was built

`host_sim/render/native/` is a MuJoCo 4.1 offscreen renderer using EGL on GPU 1. Contract §5.11 CLI:

| command | what it does |
|---|---|
| `python -m render.native replay --run-dir RUN [--t0 --t1] --speed 0.25 --camera cam_hero --twins split --out OUT.mp4 [--label "REPLAY of run <id> · 0.25x"]` | Renders a recorded run to H.264 yuv420p (ffmpeg libx264, `+faststart`). Writes to `.part.mp4`, then does an atomic rename. Checks the result with ffprobe and writes the `OUT.json` sidecar. |
| `python -m render.native still --run-dir RUN --t S --camera C --out OUT.png` | Renders one instant to PNG and writes a sidecar. |
| `python -m render.native live --run-dir RUN --cameras cam_hero,cam_side --fps 15 --size 1280x720` | Binds `$RUN/sub/render_native.sock` (unix DGRAM) and reads `aegis.pose.v1`/`aegis.telem.v2` frames. Each drain is capped by `--max-drain`. Writes `$RUN/render/snapshot_<cam>.jpg` with an atomic rename, plus `live_status.json` and `live.json`. Burns in `STALE · no pose frame for X s` when frames stop arriving. Exits cleanly on SIGTERM or SIGINT. |
| `python -m render.native selftest --gpu 1` | Orientation self-test (3D3-09) and GPU placement. |
| `python -m render.native bench --mjcf X.xml` | Measures render fps of any MJCF with the quality settings, e.g. Menagerie. |
| `python -m render.native capture-v1 --target mock --scenario full --out RUN` | Records a **real** v1 run (`plant_bridge.run()` unchanged) into a contract-shaped run dir (plantlog npz, events.jsonl, manifest.json, result.json). |
| `python -m render.native.evidence` | Runs selftest, a 0.25x failover replay and stills, then writes an `aegis.evidence.v2` manifest. |

Features:
- **Quality tiers:**
  - high: 8x MSAA, 8192 shadow map, haze 0.15
  - medium: 4x MSAA, 4096 shadow map
  - low: no MSAA
  - Shadows, reflections, skybox and haze are switched on per pane. The scene flags are recorded in every sidecar.
- **Twins:** in `split` mode, U "AEGIS OFF (same AI, no shield)" is on the left and P "AEGIS ON (QNX)" is on the right. `ghost` draws U as a translucent overlay on P. `P` and `U` render a single twin.
- **State FX (3D3-06):**
  - Colour overrides are applied to `scene.geoms` after every `update_scene`. Shared `mat_rgba` is never mutated.
  - P colours: amber for CBF clamp (per joint when `qnx_clamp` or reason bits 0–6 are present, else the whole arm), violet for FAILOVER, orange for stop states, red for ESTOP.
  - Red marks a joint-limit violation, on either twin.
- **Overlays (PIL, DejaVu):**
  - The REPLAY label and the take clock appear on every replay frame.
  - Each pane gets the §1.6 split-screen titles, a state/role pill, a `JOINT LIMIT VIOLATION` pill and `INJECTED: <fault>` pills.
  - A footer carries the manifest labels (`LINUX MOCK TARGET — NOT QNX` etc.), the geometry source, and the interpolation mode (linear poses, held states).
  - A timeline strip shows the state lane, a fault lane, event ticks and the playhead (Tier B timeline).
- **Staging (`planar2_v1`):** loads the v1 plant MJCF unchanged and adds visual-only geoms: floor with reflectance, walls, gantry, joint-limit wedges, orange hard-stop blocks, and a tool. It also adds a directional key light that casts shadows and four cameras (`cam_hero`, `cam_side`, `cam_top`, `cam_wide`). With `--model-source auto`, the World from the scenarios stream is used once it exists (R2).
- **GPU placement:**
  - `MUJOCO_GL=egl` and `MUJOCO_EGL_DEVICE_ID=1` are set before mujoco is imported.
  - After the first frame, the PID is looked up in `nvidia-smi -q -d PIDS` and the run fails unless that lists GPU 1 only.
  - GL vendor, renderer and version are recorded.
- **Fixture:** `host_sim/render/fixtures/v1_mock_full/` is a real capture-v1 run against the Linux mock target (168 KB).

## Commands run and real results (2026-12-15, this host)

- `make -C qnx_target host`: built the Linux mock binaries.
- `flock /tmp/aegis-net.lock env AEGIS_MOCK_DIR=... python -m render.native capture-v1 --target mock --scenario full --out render/fixtures/v1_mock_full`
  - Output: `20261215T115902Z_5bab255_50a0: 1450 samples (10.0 ms median, max gap 12.0 ms), 43 events, invariants 14/14`.
  - States in the log: NOMINAL 713, CBF_CLAMPED 313, FAILOVER 300, ESTOP 101, WATCHDOG 23. Roles: PRIMARY 1150, SHADOW 300.
  - U violated in 435 samples; P violated in 0.
- `python -m render.native replay --run-dir /tmp/.../run_full --t0 1.8 --t1 5.0 --speed 0.5 --camera cam_hero --twins split --size 1280x720 --fps 30`
  - Result: 193 frames, 6.43 s, h264/yuv420p at 30 fps.
  - GPU placement indices `[1]`, renderer `Tesla P100-PCIE-16GB/PCIe/SSE2`.
  - Render rate 106 fps; wall time 9.05 s.
- `flock -s /tmp/aegis-evidence.lock python -m render.native.evidence`: **PASS**, written to `codelab/evidence/render-native/20261215T120221Z_760ab0a_184c/`.
  - Inputs: clean tree at commit 760ab0a.
  - The 0.25x failover replay covers the window [2.08, 4.58] s at 1920x1080 and 60 fps.
  - ffprobe: h264, yuv420p, 1920x1080, 60.0 fps, 601 frames, 10.017 s. This matches `frames_written` = 601.
  - GPU placement: found only on GPU 1 (bus 82:00.0, Type G, 388 MiB); asserted.
  - `--query-compute-apps` rows for this pid: `[]`. EGL is a graphics client (R6).
  - Pure render time is 4.86 s for 601 frames; the whole command took 24.5 s wall, including x264 encoding.
  - States shown: CBF_CLAMPED in 240 frames, FAILOVER in 361.
  - The MP4 (978 KB) is in `host_sim/runs/render-native/20261215T120221Z_760ab0a_184c/` and is not committed. Its sha256 is in the manifest.
- `python -m pytest -q tests/test_render_native.py`: **14 passed** (10 CPU and 4 `gpu`). With `-m gpu`: **4 passed**, 10 deselected.
  - The GPU tests cover:
    - selftest: orientation and GPU 1
    - fixture → MP4: 121 frames = (4.0−2.0)/0.5·30+1, ffprobe frames, fps and duration
    - state FX pixel colours: amber on P while clamped, red on the violating U
    - live mode fed real recorded q over the unix socket: more than 10 complete JPEG reads during atomic replacement, more than 5 distinct mtimes, `rx.bad == 0`, stale detected after sending stops, socket removed on exit
- `python -m render.native bench --mjcf mujoco_menagerie/kinova_gen3/scene.xml` (1920x1080, 200 frames, GPU `[1]`):
  - high: 4.70 ms mean, 6.81 ms p99, 212.8 fps
  - medium: 5.03 ms mean, 14.0 ms p99, 198.8 fps
  - `ms_human_700/scene.xml`, high: 51.6 ms mean, 19.4 fps
  - These are render-only numbers on this host. They are not a comparison with anything.
- Filament/Vulkan probe (`mjrf.Context`, `GRAPHICS_API_VULKAN`): the context was created, but contexts appeared on **both** GPUs (GPU 0: G, 3 MiB; GPU 1: C+G, 6 MiB), including with `CUDA_VISIBLE_DEVICES=1`. `GRAPHICS_API_OPENGL` needed an X display and failed with "Failed to open X display". Conclusion: the Filament path is **not used** (R7).

## Findings addressed

- **3D3-06 (shared material mutation):** FX are per scene geom, re-applied after every scene update.
- **3D3-09 (flip):** there is no extra flip, and the self-test checks the green floor is at the bottom and the red box at the top.
- **3D3-05, 3D2-03, DEMO3-06 (replay presented as live):**
  - Every replay frame and every still carries the `REPLAY of run <id> · <speed>x` label and the take clock.
  - The CLI rejects labels that do not start with "REPLAY".
- **AI3-07 (GPU split not enforced):** placement is measured and asserted per output. The Filament path was rejected because it touches GPU 0.
- **DEMO3-04 (simulation not labelled):** the manifest labels "SIMULATED ROBOT PHYSICS …", "SCRIPTED REFERENCE POLICY (hand-written)" and "LINUX MOCK TARGET — NOT QNX" are burned in.

## Not done or not working yet (honest list)

- **No World or Gen3 rendering of real runs.** The scenarios stream has no World or plantlog on `mega-cook` yet. Every recorded-run render uses the planar 2-DOF v1 plant with render-native staging, and the footer says so. The Gen3 model was only rendered statically in `bench`. `build_world()` exists, but no World has ever been passed to it (R2).
- **No QNX run rendered.** The fixture is from the Linux mock target. render-native must not use the VM; the integrator can run `capture-v1 --target qnx`.
- **Live mode untested against a real plantd.** It was only tested with recorded frames sent by the test (R3). `/api/render/snapshot.jpg` is not served yet (R4, ui-back).
- **Tier B gaps:**
  - No slog2 picture-in-picture: there is no slog2 source in the run dir.
  - No depth of field.
  - No Filament (R7).
- **Shadow artifact:** `cam_side` shows a hard shadow-frustum edge on the left wall in some frames. The spot key light showed shadow acne, so it was replaced with a directional light (measured), which reduced the dotted artifact but does not remove this edge.
- **`gpu` marker not registered:** pytest warns until harden registers it (R5).
- **Mock run timing:** capture-v1 samples `snapshot()` from a thread at 100 Hz of sim time, so samples are spaced 10 ms in median (max gap 12–14 ms measured) and are not exactly periodic.
