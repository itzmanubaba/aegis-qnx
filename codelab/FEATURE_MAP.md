# AEGIS-QNX Feature Map

This is the shared vocabulary for the dashboard: every control, the API route it calls, what runs on the target,
and the functional-safety invariant that verifies it. `host_sim/tests/test_feature_map.py` keeps this table in
lockstep with `host_sim/static/index.html` and `host_sim/dashboard_server.py`. Add a control, and the test fails
until it is mapped here.

| Control (`id`) | Label | API route | What runs | Verified by |
| --- | --- | --- | --- | --- |
| `btnRogue` | Inject Rogue Torque Spike | `POST /api/fault/rogue` | Host AI policy outputs +80/+60 Nm for 1.5 s | `rogue`: unprotected arm violates limits; protected arm reports `CBF_CLAMPED`, zero violations |
| `btnFreeze` | Inject AI Inference Freeze | `POST /api/fault/freeze` | Host AI policy stops sending commands for 250 ms | `freeze`: `WATCHDOG` engages (τ = −K<sub>d</sub>·q̇), zero violations |
| `btnChaos` | Toggle chaos_hog CPU Storm | `POST /api/target/chaos` | `chaos_hog 4 10 20` on QNX (4 SCHED_RR threads, prio 10, self-terminating) | `full` scenario: rogue spike under a bounded storm; zero violations, drive fallback never used |
| `btnSlay` | Trigger slay -9 safety_supervisor | `POST /api/target/slay` | `slay -9 safety_supervisor` on QNX | `failover`: SHADOW drives after slay, `failover_count` increments, new primary pid after respawn |
| `btnEstop` | Toggle /dev/aegis/estop | `POST /api/target/estop` | `echo 1 > /dev/aegis/estop` / `echo 0` | `verify_e2e.sh`: estop latches and releases through the resource manager; `full` scenario toggles it live |
| `btnRespawn` | RESPAWN → /dev/aegis/cmd | `POST /api/target/respawn` | `echo RESPAWN > /dev/aegis/cmd` | `tests/test_dev.c`: `cmd_respawn_seq` bumped; `verify_e2e.sh`: slog2 trail has `posix_spawn` + `HANDOVER` |
| `btnResetCounters` | RESET_COUNTERS → /dev/aegis/cmd | `POST /api/target/reset_counters` | `echo RESET_COUNTERS > /dev/aegis/cmd` | `tests/test_dev.c`: command parsed, `cmd_reset_seq` bumped |
| `btnCorrupt` | Send 5 bad-CRC packets | `POST /api/fault/corrupt` | Host sends 5 packets with a flipped CRC32 | `full` scenario: target `crc_rejects` ≥ packets sent |
| `btnSimReset` | Re-home both arms | `POST /api/sim/reset` | Both plant arms return to the home pose | `test_plant_policy.py`: re-homing never rewinds the link sequence (fresh replies stay accepted) |

## Read-only surfaces

| Surface (`id`) | Source | Meaning |
| --- | --- | --- |
| `statePill` | QNX reply packet `state` | `NOMINAL` / `CBF_CLAMPED` / `WATCHDOG` / `FAILOVER` / `ESTOP` |
| `rolePrimary`, `roleShadow` | QNX reply packet `role` + `/dev/aegis/status` | which QNX controller drives the arm |
| `m0`, `m1` | plant state vs CBF envelope | joint safety margin remaining |
| `heroViol` | plant | protected-arm joint-limit violation ticks (the invariant: 0) |
| `feed` | resmgr audit ring in `/dev/aegis/status` (polled every 0.5 s; entries already there at connect are shown as `earlier`, dimmed) + host/operator events, each tagged with its re-home epoch; target actions slower than 1 s add a "reached the target" line | audit trail |

## Headless capture (live QNX guest, 2026-12-15, re-captured in the polish-r2 pass)

`scripts/capture_dashboard.py` presses each control with a pointer click and takes the screenshot only after the
listed state was observed in `/api/state` ([`capture_log.json`](img/mega/capture_log.json)).

| Control (`id`) | Screenshot | Observed before the screenshot |
| --- | --- | --- |
| `btnRogue` | [`02_rogue_torque_cbf_clamped.png`](img/mega/02_rogue_torque_cbf_clamped.png) | unprotected arm violated, target state `CBF_CLAMPED` |
| `btnFreeze` | [`03_inference_freeze_watchdog.png`](img/mega/03_inference_freeze_watchdog.png) | `WATCHDOG` count increased |
| `btnChaos` | [`04_chaos_hog_storm_on.png`](img/mega/04_chaos_hog_storm_on.png) | target reports `chaos_on` |
| `btnSlay` | [`05_slay9_n1_failover_shadow.png`](img/mega/05_slay9_n1_failover_shadow.png), [`06_primary_respawned.png`](img/mega/06_primary_respawned.png) | role `SHADOW`; then role `PRIMARY` and a new primary pid alive in `/dev/aegis/status` |
| `btnEstop` | [`07_estop_latched.png`](img/mega/07_estop_latched.png) | target state `ESTOP` (then released) |
| `btnCorrupt` | [`08_crc_rejects.png`](img/mega/08_crc_rejects.png) | target `crc_rejects` up by 5 |
| `btnRespawn` | [`09_respawn_command.png`](img/mega/09_respawn_command.png) | role `PRIMARY` after the command |
| `btnResetCounters` | [`01_nominal.png`](img/mega/01_nominal.png), [`10_reset_rehomed.png`](img/mega/10_reset_rehomed.png) | HTTP 200; the respawn and lockstep tiles count since boot and are not cleared |
| `btnSimReset` | [`10_reset_rehomed.png`](img/mega/10_reset_rehomed.png) | HTTP 200, both arms at home |
