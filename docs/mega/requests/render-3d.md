# render-3d → other streams: requests

Everything below is coded against the contract as written; these are additions or clarifications that make the
3D view exact. render-3d works without them (with the fallbacks noted).

## scenarios / robot (manifest producer, §5.7)

1. **Geom poses from the compiled MjModel.** `bodies[].geoms[].pos/quat` must be `MjModel.geom_pos/geom_quat`
   (compiled), not the MJCF values. MuJoCo re-centres meshes at compile time (`mesh_pos/mesh_quat`), and the glbs in
   `/static/assets/meshes/gen3/` are exported in that compiled frame (`index.json` records `frame`, `mesh_pos`,
   `mesh_quat` per mesh). With MJCF values every Gen3 link would be offset by several cm.
2. **`mesh_url` uses the unprefixed Menagerie mesh name**, e.g. `/static/assets/meshes/gen3/forearm_link.glb` even
   though the attached model prefixes bodies with `r_`. The 8 names are the keys of
   `host_sim/static/assets/meshes/gen3/index.json`. Note the bracelet geom uses mesh `bracelet_with_vision_link`.
3. **New optional per-body field `joint`** (hinge driving that body):
   `"joint": {"name": "r_joint_1", "type": "hinge", "qposadr": 0, "axis": [0,0,1], "pos": [0,0,0]}` from
   `jnt_axis/jnt_pos/jnt_qposadr`. render-3d uses it for the joint envelopes, torque arcs and ghost-arm FK. Without it,
   render-3d maps joint j to the j-th moving robot body and estimates the axis from streamed poses (correct for Gen3,
   whose hinges are all body-z; not exact for other robots). The synthetic fixture
   (`host_sim/static/assets/tools/make_fixture.py::manifest`) shows the exact code.
4. Mandatory bodies to identify by name: the probe body contains `probe` (its farthest +z geom face is used as the
   tip); the patient head body contains both `patient` and `head` (head no-go bubble); staff bodies are the
   non-`patient` entries of `pose.humans`. `sites.robot_mount.pos` centres the SSM rings.

## scenarios (pose/event producer, §5.6)

5. `contact_start` events: please include `detail.pos` (world contact point) and `detail.f_n`. render-3d otherwise
   looks up the matching `twins.<tw>.contacts[]` entry of the current pose frame, then falls back to the probe tip.
5b. **Body poses must be consistent with `q` in the same frame.** After `mj_step`, `d.xpos/xquat` still describe the
   state *before* integration while `d.qpos` is already advanced, so a frame built straight after `mj_step` has
   bodies one physics step behind `q` (found by render-3d's 1e-3 rad acceptance test on its own synthetic fixture:
   2.3e-3 rad error on a fast joint). Call `mujoco.mj_kinematics(m, d)` (or `mj_forward`) before packing a frame.
6. `role_change` detail: `{from, to, from_pid, to_pid, epoch}` is what the handoff beam/cards read.

## ui-back (static serving)

7. Serve `host_sim/static/assets/**` and `host_sim/static/js/scene3d/**` under `/static/` with the dashboard CSP.
   `.glb` → `model/gltf-binary`, `.hdr` → `application/octet-stream`, `.js` → `text/javascript`.
   `js/scene3d/dev/` is a dev harness (fixture playback); it may be excluded from production serving.

## ui-front

8. Split label on a mock target: when the labels contain `LINUX MOCK`, render-3d titles the protected view
   **"AEGIS ON (LINUX MOCK — NOT QNX)"** instead of "AEGIS ON (QNX)". Please pass the §1.6 labels in `labels`.
9. Extensions on the handle beyond §5.13 (use optionally): `h.setQuality(tier)`, `h.seek(sim_t)` (replay scrubbing),
   `h.cameras()`. `setOverlay('labels', false)` hides only in-world annotations; the §1.6 labels always stay.
10. Feed replay frames after `h.setReplay({run_id, speed})`; replay mode keeps all pushed frames for scrubbing.

## harden / integrator

11. Makefile `assets` target: `$(PY) host_sim/static/assets/tools/build_assets.py --menagerie third_party/menagerie
    --hdr <hdr>` (the committed glbs/HDR already exist; the target only regenerates them).
12. Register pytest marker `gpu` in `host_sim/tests/conftest.py` (render-3d browser tests use it). Browser tests need
    `playwright install chromium` and a Menagerie checkout (`AEGIS_MENAGERIE`) or a recorded fixture
    (`AEGIS_RENDER_FIXTURE`, JSONL: manifest line then `{"type": "pose"|"telem"|"event", "data": ...}` lines).
13. GPU placement: headless Chromium WebGL picks GPU 0 (the policy GPU) on this host via ANGLE/Vulkan; there is no
    reliable per-process Chromium flag to pin GPU 1 that I verified. Recorded in the report; integrator may set
    `VK_ICD_FILENAMES`/`MESA_VK_DEVICE_SELECT`-style pinning if the NVIDIA driver honours it.
