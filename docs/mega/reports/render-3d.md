# render-3d report

Branch `mega/render-3d` (from `mega-cook` 99b41b9). Owned paths only: `host_sim/static/js/scene3d/**`,
`host_sim/static/assets/**`, `host_sim/tests/test_render_web*.py` (tests plus the helper module
`test_render_web_support.py`), `codelab/evidence/render-3d/**`, `requirements.d/render-3d.txt`,
`third_party/notices/render-3d.md`, `docs/mega/requests/render-3d.md`, this report.

**Every image and number below comes from a SYNTHETIC fixture**, not a QNX run and not a scenarios recording.
No recorded fixture existed (the peer branches had no commits beyond the base), so I wrote
`host_sim/static/assets/tools/make_fixture.py`. It simulates two Gen3 twins in MuJoCo 4.1 using a toy shield,
placeholder room and humans, and scripted fault, failover and ESTOP timings. Its labels say
"SYNTHETIC render-3d test fixture ... NOT a QNX run" and "LINUX MOCK TARGET — NOT QNX", and both labels appear
on every screenshot.

## What was built

### Mount API (contract §5.13): `host_sim/static/js/scene3d/index.js`

- `mountScene3D(el, {manifest, quality, split, labels, assetBase})` returns a handle with these methods:
  `pushPose`, `pushTelem`, `pushEvent`, `setCamera`, `setSplit`, `setOverlay`, `setReplay`, `info`, `screenshot`
  and `dispose`.
- Extensions on the handle: `setQuality`, `seek` (replay scrubbing) and `cameras()`.
- `Scene3DUnavailable` is thrown when there is no WebGL2 context or the manifest is invalid. The module uses
  WebGL2 only; it has no WebGPU path (3D3-08).
- `info().gpu` is false when the unmasked renderer is SwiftShader, llvmpipe or another software renderer.
- The module never opens sockets and only fetches files under `assetBase`. An off-origin `mesh_url` is refused and
  reported in `info().assetErrors`.

### Rendering

- One WebGLRenderer with two scissor viewports (3D1-07). The left view is titled "AEGIS OFF (same AI, no shield)".
  The right view is titled "AEGIS ON (QNX)", or "AEGIS ON (LINUX MOCK — NOT QNX)" when the labels say mock.
- Each view has its own EffectComposer. The passes per quality tier are:

  | Tier | Passes |
  |---|---|
  | high | GTAO, then UnrealBloom, then Output, with MSAA 4 on a half-float target |
  | medium | bloom only |
  | low | none |

- Image-based lighting comes from a CC0 Poly Haven HDRI through PMREM. If that load fails, the module falls back
  to the procedural RoomEnvironment and reports which source it used in `info().envSource`.
- Lights: manifest spot lights, PCF soft shadows (2048 maps on high), ACES tone mapping, and emissive ceiling panels.
- Materials are matched to the manifest material names:
  - floor: procedural vinyl with clearcoat
  - walls: paint
  - ceiling: tiles
  - skin and fabric: sheen
  - robot shell: clearcoat PBR
  - monitor and ultrasound screens: animated canvas textures. These are decorative and labelled
    "SIMULATED · decorative".
- Robot: the real Kinova Gen3 meshes from MuJoCo Menagerie (commit c78175e, BSD-3), converted to glb by
  `assets/tools/build_assets.py`. They are exported from the **compiled MjModel** mesh frame (`mesh_vert`), so the
  manifest's compiled `geom_pos`/`geom_quat` place them exactly (3D2-05, 3D2-06). There are 8 links, 87k
  triangles, and normals are included.
- Bodies are posed only from streamed `aegis.pose.v1` body poses (3D1-05). A 50 ms playout buffer interpolates
  between frames (lerp and slerp) and holds at the ends without extrapolating. A new run_id or a backwards jump in
  sim time flushes the buffer.
- World is Z-up. One root group carries the MuJoCo frame (rotation.x = -90°). Quaternions are converted from
  [w,x,y,z] once.
- Cameras:
  - every manifest camera
  - `orbit` (OrbitControls)
  - `cinematic` (slow orbit)
  - `cinematic_failover`: a push-in shot that also starts automatically on `role_change` while a cinematic camera
    is active

  Narrow split views widen the vertical FOV so both arms stay in frame (UI2-01). Banners are DOM elements along the
  edges of the view, not over the workspace.

### VFX: `vfx.js`

Each effect is drawn only when its telem, pose or event cause is present (3D1-06). There is no torque-difference
heuristic for safety state.

| Effect | Cause |
|---|---|
| Joint-limit envelope rings per joint (soft band coloured by `qnx.h[j]` green→amber→red, hard-limit band, live needle at q) | q, h |
| Clamp glow on joint j | a clamp reason (bits 0-6) is active **and** `qnx.clamp[j]` is set |
| Shield ripple at the probe | entry into CBF_CLAMPED |
| Ghost "AI intent (approx.)" arm: client FK of q + dq·T + ½·Δτ·T² with T = 150 ms and unit design-value inverse inertia, labelled approx. | shown only when \|tau_ai − tau_safe\| > 1 Nm |
| SSM floor rings at d_slow 0.70 and d_stop 0.20 (both labelled "design value"); they pulse | HUMAN_SLOW / PROTECTIVE_STOP or the SSM reasons |
| Head no-go bubble (d_min 0.10 DV) | always shown; intensifies when h_min_head < 0.05 or HEAD_NOGO |
| Separation readout above the nearest staff member | `h_min_staff_m` |
| WATCHDOG countdown ring | `brain.age_ms` against the 25 ms dead-man; a full red ring in WATCHDOG |
| E-STOP red lockout frame with stop category, and brake glow | ESTOP or STO_BRAKE only |
| PRIMARY/SHADOW cards (pid, epoch, DRIVING) and an animated handoff beam | `role_change` events |
| Probe force arrow with F_soft 20 N / F_hard 35 N tick rings | `probe_force_n` |
| Contact sparks and flash at the contact point | `contact_start` |
| Probe trails (both twins) | probe pose |
| "INJECTED: <fault>" chip | `faults_active` |
| "REPLAY of run <id> · <speed>x" chip | replay mode |

Tier B features that are implemented:

- **Ghost arm with full client FK.** The joint axis is read from the manifest `joint` field when present. Otherwise
  it is estimated from the streamed poses.
- **Per-joint torque arcs.** The protected twin shows `tau_ai` against `tau_safe`; the unprotected twin shows its
  applied tau.
- **Probe force arrow.** It is drawn as a cone and shaft.
- **Phase-plane inset.** It plots q against dq for the protected joint with the smallest h, over the last 3 s, with
  the soft and hard limits and dq_max.
- **X-ray.** Humans are drawn translucent, and a link skeleton is drawn through occluders.
- **Replay scrubbing (`seek`).** When scrubbing backwards, the role and pid state is replayed without firing the
  transient effects again.

### Overlay: `overlay.js`

The overlay shows these labels in the DOM:

- the §1.6 mandatory labels
- the synthetic-fixture label
- the asset-error banner

Text is set only through `textContent`, and styling only through CSSOM, so it works under the dashboard CSP. The
`labels` overlay toggle hides in-world annotations only; the mandatory labels are always shown.

### Vendoring (3D1-02)

- three@0.170.0 is vendored by `assets/tools/vendor_three.py` from the npm tarball, whose sha256 is pinned.
- `files.json` pins every vendored file, and LICENSE and NOTICE are included.
- There is no CDN and no import map; bare `three` imports were rewritten to relative paths.
- Assets total 4.3 MB and scene3d totals 1.2 MB, against the 40 MB budget.

### Dev harness and tests

- `js/scene3d/dev/harness.html` (external module, no inline script) plays a JSONL fixture through `mountScene3D`
  exactly as ui-front would feed it.
- `host_sim/tests/test_render_web.py` has 4 static tests that never skip and 7 `-m gpu` browser tests.

## Commands run and real results

All browser runs held `/tmp/aegis-net.lock` through `fcntl.flock` inside the test. The test server bound a port in
the 8100–8199 range and was shut down by the test.

```
python host_sim/static/assets/tools/vendor_three.py --tgz three-0.170.0.tgz
  -> vendored three@0.170.0: 22 js files
python host_sim/static/assets/tools/build_assets.py --menagerie <menagerie@c78175e> --hdr hospital_room_1k.hdr
  -> 8 glbs (3676..23280 tris each), HDR md5 ok, assets total 4.31 MB (budget 40 MB)
python host_sim/static/assets/tools/make_fixture.py --menagerie <menagerie> --out fix.jsonl
  -> {'pose': 939, 'telem': 455, 'event': 32}, ik err 0.0 mm   (SYNTHETIC)
AEGIS_RENDER_EVIDENCE=1 AEGIS_MENAGERIE=<menagerie> pytest -q host_sim/tests/test_render_web.py -s
  -> 11 passed in 340.99s
pytest -q host_sim/tests/test_lint.py host_sim/tests/test_render_web.py -m "not gpu"  -> 9 passed
AEGIS_MENAGERIE=<menagerie> pytest -q host_sim/tests/test_render_web.py -m gpu -rs
  -> 6 passed, 1 skipped (evidence capture, needs AEGIS_RENDER_EVIDENCE=1)  [after the urlencode change]
```

Measured, in `codelab/evidence/render-3d/`:

- **GPU** (`gpu_info.json`):
  - renderer `ANGLE (NVIDIA, Vulkan 1.3.280 (NVIDIA Tesla P100-PCIE-16GB))`, `gpu: true`
  - HDRI loaded
  - 40 same-origin requests, 0 non-origin requests (all non-origin requests are aborted by the test route)
- **FPS** (`fps.json`): canvas 1920×1080, rAF count over 6 s during 1× replay, vsync off.

  | Tier | Split | FPS | Draw calls | Triangles |
  |---|---|---|---|---|
  | high | split | **152.4** | 802 | 1.54 M |
  | medium | split | 223.1 | 452 | 0.78 M |
  | low | split | 279.9 | 258 | 0.28 M |
  | high | single | 211.6 | 409 | 0.77 M |

  The GPU is shared with other agents, so FPS varies between runs. Earlier runs of the same test measured
  high-split at 83.8 and 145.6 fps. Every run was at or above the 50 fps acceptance bar.
- **Joint accuracy** (`joint_accuracy.json`): 1148 checks over 41 frames, both twins, 7 joints. Joint angles were
  recovered in Python from the *displayed* body quaternions.
  - Max error at stream frame times: **2.2e-6 rad**.
  - Max error at interpolated midpoints, measured against linearly interpolated q: 1.7e-6 rad.
  - The contract bound is 1e-3 rad.
- **VFX causality test:** passed over 65 telem samples. The checks were: clamp glow only with its bit, lockout only
  in ESTOP, brakes only in ESTOP or STO_BRAKE, INJECTED chip equal to `faults_active`, ghost only when Δτ > 1 Nm,
  and role and pids correct after scrubbing backwards.
- **Without WebGL** (`--disable-webgl`), mount fails with `Scene3DUnavailable` and leaves no canvas.
- **Screenshots** `01..08_*.png`: nominal, rogue clamp (hero and bedside), cinematic failover, nurse SSM (wide),
  ESTOP (door), top view, x-ray skeleton.

## Bugs found and fixed along the way

These are real failures from my own runs:

- **The glb export had no normals.** trimesh needs `include_normals=True`. The static test caught it.
- **The fixture's body poses lagged q by one physics step.** `xpos` is stale after `mj_step`. The joint test caught
  it with a 2.3e-3 rad error on a fast joint. I fixed it with `mj_kinematics`. This trap applies to any producer of
  `aegis.pose.v1`, so it is filed as request 5b for scenarios.
- **The nested net lock deadlocked against its own process.** While it hung, it also blocked other agents' runs on
  `/tmp/aegis-net.lock` for about 10 minutes, until I killed my process. The lock is now re-entrant.
- **The clamp glow decayed by frame dt.** That made it linger without a cause; it is now set purely from state.
- **The PRIMARY/SHADOW pids were wrong after scrubbing backwards.** The event state is now replayed on rewind.
- **The project lint (`remote-background-redirects`) flagged a literal `&` in test URL strings.** I switched to
  `urlencode`.

## What does not work yet or is not proven

- **No real recorded fixture has been tested.** There is no scenarios or QNX recording yet. All acceptance numbers
  are from the synthetic fixture. Run the same tests with `AEGIS_RENDER_FIXTURE=<recorded.jsonl>` once one exists.
  The test needs the manifest's per-body `joint` field (request 3) for the joint-angle check.
- **The room and humans in screenshots are the fixture's placeholder capsules and boxes.** They are not the scene
  stream's environment or human models. render-3d draws whatever geoms the manifest provides. `/static/assets/meshes/human/`
  is empty: I added no human meshes.
- **Integration with ui-front and ui-back is not tested.** That means the real dashboard page, its CSP headers and
  the WebSocket feed. Only my harness under an equivalent CSP was tested.
- **GPU placement.** Headless Chromium WebGL ran on a P100. I did not verify which of the two GPUs it picked (the
  renderer string does not say), and I did not find a verified way to pin Chromium to GPU 1 (request 13).
- **Not implemented:**
  - per-contact force cones (only the probe force arrow)
  - fetching replay from `/api/runs/<id>/plantlog` (out of scope: the module never fetches; ui-front must push
    frames, then call `seek`)
- **Draw calls are 802 on high split,** because each overlay mesh is its own draw call. FPS is still well above the
  bar on this GPU. Slower GPUs should use `medium`.
- **The ghost arm uses a unit design-value inverse inertia,** not the robot's mass matrix. It is labelled
  "AI intent (approx.)".
- **The `gpu` pytest marker is not registered** (`conftest.py` belongs to harden; request 12). Until it is,
  PytestUnknownMarkWarning is emitted.
