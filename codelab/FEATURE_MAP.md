# AEGIS-QNX Feature Map (dashboard v2)

The shared vocabulary for the v2 mission-control dashboard: every control, the API route it calls, what runs, and
what verifies it. `host_sim/tests/test_feature_map.py` keeps the `data-action` table below in lockstep with the
controls that `host_sim/static/index.html` and `host_sim/static/js/**` ship, and checks every value against the closed
list in contract §5.13 (`fault:<name>` against the §1.5 catalogue). Add a control and the test fails until it is
mapped here.

Every POST carries the per-launch token (`X-Aegis-Token`); the server rejects a missing/wrong token (403), a foreign
Host (421) or Origin, and out-of-range or non-finite parameters (422, never clamped).

## Controls with a fixed `data-action`

| Control | Label | API route | What runs | Verified by |
| --- | --- | --- | --- | --- |
| `data-action=estop` | E-STOP (also `Space`, everywhere) | `POST /api/estop` | separate lane: ESTOP_LATCH UDP frame (k4) to the target and plantd, then `echo 1 > /dev/aegis/estop` over ssh | `test_dashboard.py` (E-STOP < 200 ms while 5 slow actions run); `verify_e2e.sh` |
| `data-action=estop-reset` | hold 1.5 s: RESET | `POST /api/estop/reset` `{"step":"RESET"}` | `RESET` to `/dev/aegis/estop_reset` | `test_ui_front.py` (hold-to-reset); qnx-core `test_status` (RESET/ENABLE window) |
| `data-action=estop-enable` | ENABLE (within 10 s of RESET) | `POST /api/estop/reset` `{"step":"ENABLE"}` | `ENABLE` to `/dev/aegis/estop_reset` | qnx-core `test_status`: ESTOP only clears on RESET then ENABLE (L-10) |
| `data-action=scenario-select` | Load scenario / model / seed | `POST /api/scenario/select` | plantd `select` (run-dir world) | `test_dashboard.py`; `test_fuzz_dashboard.py` (never 5xx) |
| `data-action=scenario-reset` | Reset scenario (`Shift+R`) | `POST /api/scenario/reset` | plantd `reset`; legacy-v1: re-home both arms | `test_dashboard.py` |
| `data-action=chaos` | chaos_hog CPU storm | `POST /api/target/chaos` | `chaos_hog` (SCHED_RR prio 10, self-terminating) on the target | `verify_e2e.sh` (storm row, pidin sample) |
| `data-action=slay` | slay -9 primary | `POST /api/target/slay` | `kill -9 <pid>` of the primary from a fresh status read (never by name) | `test_dashboard.py`; `verify_e2e.sh` failover row |
| `data-action=respawn` | RESPAWN | `POST /api/target/respawn` | `RESPAWN` to `/dev/aegis/cmd` | `test_dashboard.py` |
| `data-action=handback` | HANDBACK | `POST /api/target/handback` | `HANDBACK` to `/dev/aegis/cmd` | qnx-core `test_mock_procs.py` (HANDBACK) |
| `data-action=reset-counters` | RESET_COUNTERS | `POST /api/target/reset_counters` | `RESET_COUNTERS` to `/dev/aegis/cmd` (counters before are logged) | `test_dashboard.py` |
| `data-action=mark` | MARK `<token>` | `POST /api/target/mark` | `MARK <tok>` to `/dev/aegis/cmd` (slog2 marker for the verifier window) | `test_fuzz_dashboard.py` (token grammar) |
| `data-action=record-start` | Record | `POST /api/record/start` | dashboard records the live streams into the run dir | `test_dashboard.py` |
| `data-action=record-stop` | Stop recording | `POST /api/record/stop` | closes the recording | `test_dashboard.py` |
| `data-action=replay-start` | Replay a run | `POST /api/replay/start` | streams a recorded run, labelled REPLAY | `test_dashboard.py` |
| `data-action=replay-stop` | Stop replay | `POST /api/replay/stop` | back to live | `test_dashboard.py` |
| `data-action=split-toggle` | AEGIS OFF / AEGIS ON split view (`S`) | none (client) | render-3d `setSplit` | `test_ui_front.py` (scene3d handle contract) |
| `data-action=overlay:envelopes` | joint-limit envelopes | none (client) | render-3d overlay | `test_ui_front.py` |
| `data-action=overlay:zones` | human slow/stop zones | none (client) | render-3d overlay (design values, labelled) | `test_ui_front.py` |
| `data-action=overlay:ghost` | AI intent ghost arm (approx.) | none (client) | render-3d overlay | `test_ui_front.py` |
| `data-action=overlay:forces` | probe force arrow | none (client) | render-3d overlay | `test_ui_front.py` |
| `data-action=overlay:trails` | tool trails | none (client) | render-3d overlay | `test_ui_front.py` |
| `data-action=overlay:labels` | labels | none (client) | render-3d overlay | `test_ui_front.py` |
| `data-action=overlay:xray` | x-ray (`X`) | none (client) | render-3d overlay | `test_ui_front.py` |
| `data-action=quality:high` | render quality high | none (client) | render-3d `setQuality` | `test_render_web.py` (fps by tier) |
| `data-action=quality:medium` | render quality medium | none (client) | render-3d `setQuality` | `test_render_web.py` |
| `data-action=quality:low` | render quality low | none (client) | render-3d `setQuality` | `test_render_web.py` |

## Fault buttons (generated from `/api/config.faults`)

The fault panel builds one button per §1.5 fault at runtime, `data-action=fault:<name>`, posting the typed parameters
to `POST /api/fault/<name>` (`slay_primary` and `estop` route to the target lanes above). Run-dir faults go to
`plant.ctl` (plantd) or `brain.ctl` (brain supervisor) as `{"op":"inject",...}`; in the legacy-v1 world only
`rogue_torque` (toward_limit), `policy_freeze` and `corrupt_packets` are available and the rest answer 409.

| Fault | Routed to | Verified by |
| --- | --- | --- |
| `rogue_torque`, `policy_freeze`, `policy_nan`, `policy_kill`, `cuda_crash`, `gpu_contention`, `weight_corrupt`, `adv_obs` | brain supervisor | `test_brain_serve_cpu.py`, `test_brain_serve_gpu.py` (real processes) |
| `ood_goal`, `governor_off`, `payload_swap`, `shove`, `human_intrusion`, `patient_motion`, `sensor_dropout`, `encoder_noise`, `corrupt_packets`, `spoof_packets`, `tamper`, `network_flood` | plantd | `test_world.py`, `test_plantd_e2e.py` |
| `chaos_storm`, `slay_primary`, `estop` | target lanes | see the table above |

Parameter validation for every fault (422 on out-of-range or non-finite, echo of the applied values) is
property-tested in `test_fuzz_dashboard.py`.

## Read-only surfaces (contract §5.13 DOM ids)

| Surface (`id`) | Source | Meaning |
| --- | --- | --- |
| `statePill` | target status / SAFE_CMD `state` | one of the 13 §4.7 states, plus UNKNOWN and NOLINK |
| `rolePill`, `epochChip` | target status | which controller drives, and the ownership epoch |
| `linkChip` | plant reply ratio | HONESTY3-01: how many plant ticks got a fresh reply |
| `targetLabel`, `policyLabel`, `simLabel`, `disclaimer` | `/api/config` labels | mandatory §1.6 labels (LINUX MOCK TARGET — NOT QNX, SCRIPTED, SIMULATED) |
| `scene3d`, `scene2d` | render-3d module / 2D fallback | the world view |
| `marginBars`, `charts` | telemetry | per-joint margin and AI-request vs applied torque (shaded where the clamp bit is set) |
| `latencyHist` | `/api/brain/stats` | policy latency histogram |
| `timeline`, `pidinTable`, `slogFeed`, `auditFeed` | events, pidin, slog2, `/dev/aegis/audit` | 60 s swimlanes and the target's own logs |
| `faultPanel`, `estopBtn`, `estopReset`, `replayBar`, `injectChip`, `toast` | controls | see the tables above |

## Screenshots

The v1 captures (2026-12-15) are kept in `codelab/img/mega/` and listed in the README history.

v2 dashboard against the **live QNX OS 8.0 guest** (integrator, 2026-12-15, run `20261215T182349Z_c6395cb-dirty_d0cf`,
neural policy `gen3_efast_v1` on GPU 0, WebGL through ANGLE/Vulkan on a Tesla P100), every control clicked by
Playwright; click log `actions.jsonl` and `browser_console.txt` next to the images in
[`img/mega/v2_live_qnx_2026-12-15/`](img/mega/v2_live_qnx_2026-12-15/). Status and known defects:
[`docs/mega/reports/integrator.md`](../docs/mega/reports/integrator.md) section 2.5.

| File | Control(s) driven just before the capture |
| --- | --- |
| `00_boot_estop_latched.png` | none: fresh v2 stack, ESTOP latched with source BOOT |
| `01_overview.png` | `estop-reset` (held 1.9 s) + `estop-enable` |
| `02_overlays_toggled.png` | every `overlay:*` toggle |
| `03_split.png` | `quality:low/medium/high`, `split-toggle` |
| `10_fault_rogue_torque.png`, `10_fault_policy_freeze.png`, `10_fault_corrupt_packets.png`, `10_fault_slay_primary.png` | each `fault:*` button in the catalogue (screenshots after these four) |
| `20_chaos.png` | `mark`, `reset-counters`, `chaos` |
| `21_after_slay.png`, `22_after_respawn_window.png` | `slay` (refused as busy in this session, see the report) |
| `30_estop_latched.png` | `respawn`, `handback`, `estop` |
| `31_estop_released.png` | `estop-reset` + `estop-enable` |
| `40_replay.png` | `record-start`, `record-stop`, `replay-start` |
| `50_final.png` | `replay-stop`, `scenario-select`, `scenario-reset` |
| `60_1280x800.png`, `61_1280x800_after_css.png` | viewport 1280x800 before / after the narrow-layout CSS fix |
