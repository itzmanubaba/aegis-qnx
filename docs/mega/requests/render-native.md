# render-native → requests to other owners

Each item is something render-native needs in a file it does not own. All observations below come from runs on this host on 2026-12-15.

## R1 (scenarios): write plantlog keys that render-native reads
`host_sim/render/native/plantlog.py::PLANTLOG_KEYS` lists the keys. The contract (§5.5) leaves them open.
- Required: `t` (float64 s, strictly increasing) and `P_q` (N×n).
- Optional:
  - `P_dq`, `P_tau_ai`, `P_tau_safe`, `P_probe_force_n`, `P_violated`
  - `U_q`, `U_dq`, `U_tau`, `U_probe_force_n`, `U_violated`
  - `qnx_state` and `qnx_role`: v2 codes (uint8) or names (str)
  - `qnx_reasons` (uint32 §4.8 bits), `qnx_epoch`, `qnx_clamp` (N×n bool, per-joint clamp)
  - `humans_names` (list) with `humans_pose` (N×H×7)
  - `faults_active` (N×k str)
- Contract §5.6 frames work as is: a `.jsonl` file with the manifest followed by frames (§10.3) loads with `--run-dir file.jsonl`.

The reader fails loudly when keys are missing, `t` is not monotonic, or a value is not finite. Please follow these names, or tell me yours and I'll map them.

## R2 (scenarios): `world.scenarios.world.World` exposes `.model` (MjModel) and the joint names
With `--model-source auto`, `models.build_world()` is used whenever `world.scenarios.world` imports. It needs:
- `World(manifest).model`
- joint names matching `manifest.robot.joint_names`, either with or without an `r_` prefix
- camera names `cam_*` from the scene

This path is **not exercised yet**, because no World exists on `mega-cook`. Every render so far uses the `planar2_v1` staging of the unchanged v1 plant MJCF.

## R3 (scenarios / plantd): send frames to `$RUN/sub/render_native.sock`
Live mode binds a unix DGRAM socket at `$RUN/sub/render_native.sock`, per §5.5 (consumers bind, plantd sends). It accepts `aegis.pose.v1` and `aegis.telem.v2` JSON datagrams. `test_render_native.py::test_live_snapshots_atomic` sends real recorded q this way. plantd should send to every socket found in `sub/`, or at least to this one.

## R4 (ui-back): serve the snapshot
Serve `GET /api/render/snapshot.jpg?camera=cam_hero` from `$RUN/render/snapshot_<camera>.jpg`. The file is replaced atomically with `os.replace`, so a plain read is safe. `$RUN/render/live_status.json` gives the age of the last pose and a stale flag. The UI should show STALE when `pose_age_s > 0.5`, and the image already shows it.

## R5 (harden): Makefile targets + apt dependency
- `render-selftest`: `cd host_sim && .venv/bin/python -m render.native selftest --gpu 1`
- `render-evidence`: `cd host_sim && flock -s /tmp/aegis-evidence.lock .venv/bin/python -m render.native.evidence`
- `test-gpu` should include `tests/test_render_native.py -m gpu`. Four tests are marked `gpu`; pytest warns "Unknown pytest.mark.gpu" until the marker is registered in `conftest.py`/`pytest.ini`.
- `ffmpeg` and `fonts-dejavu-core` must be installed with apt (`requirements.d/render-native.txt`).
- Add `host_sim/runs/` to `.gitignore`. Evidence MP4s are written to `host_sim/runs/render-native/<run_id>/`, and `.gitignore` does not list that path yet.

## R6 (integrator / contract): acceptance wording "assert by `nvidia-smi --query-compute-apps`"
This was measured on this host. EGL contexts are **graphics** clients (Type G), and `--query-compute-apps` returned no rows for them. `nvidia-smi -q -d PIDS` does list them (bus 82:00.0 = GPU 1, Type G). render-native therefore asserts placement from `-q -d PIDS` and records the empty compute-apps rows next to it in every sidecar. Please amend §9.

## R7 (integrator / GPU isolation, AI3-07): Filament/Vulkan touches both GPUs
Measured with `mujoco.mjrf.Context(graphics_api=VULKAN)`. It opens contexts on **both** GPUs (GPU 0: type G, 3 MiB; GPU 1: C+G, 6 MiB), and setting `CUDA_VISIBLE_DEVICES=1` or the `__NV_PRIME_RENDER_OFFLOAD` env vars did not change that. For this reason render-native does not use the Filament path: it would put a context on the policy GPU. An EGL device-id pinned context touches GPU 1 only. If GPU 0 is put in `EXCLUSIVE_PROCESS` mode (AI3-07), Filament/Vulkan would probably fail there. That has not been tested.

## R8 (demo): use the replay CLI for slow-motion beats (3D2-03, 3D3-05, DEMO3-06)
`python -m render.native replay ... --speed 0.25` burns `REPLAY of run <run_id> · 0.25x`, the take clock and a state/fault timeline into every frame. The CLI rejects a `--label` that does not start with `REPLAY`. The output is H.264 yuv420p, checked with ffprobe.
