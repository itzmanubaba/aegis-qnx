# Refinement map: TLA+ actions → contract → C / Python

This is the Tier-B refinement mapping (CONTRACT §9 qnx-formal). It is a **documented correspondence**, checked
mechanically only at the level of "the anchored code still exists and still has this shape". `anchors.py` runs
inside `check.sh` and fails on drift (L-32). It is not a machine-checked refinement proof.

Status legend:
- **live**: the code is on this branch and its anchor matches.
- **pending**: v2 code owned by qnx-core, proto-py or scenarios, not on this branch. The integrator must flip each
  pending row in `anchors.tsv` to `live`, with a real `file` and `regex`, after the v2 merge. `check.sh` then
  enforces it.

## v1: `AegisFailover.tla` (live; the shipped fallback code)

| TLA+ action | C (qnx_target/src) | status |
|---|---|---|
| `PStart` (refuse to start while another instance lives) | `safety_supervisor.c` `aegis_other_instance(...)`; `aegis_shm.h` `aegis_other_instance` | live |
| `PTop` handover wait | `safety_supervisor.c` `shadow_holds = AEGIS_LOAD(shm->port_owner) == AEGIS_ROLE_SHADOW` | live |
| `PTop` bind, then owner store | `aegis_ctrl_bind(&ctrl)`, then `AEGIS_STORE(shm->port_owner, AEGIS_ROLE_PRIMARY)`. The model makes these one atomic step. The C does not, which is FAILOVER2-02 and is left in v1. | live |
| `PTop` ownership lost → exit | `AEGIS_LOAD(shm->port_owner) != AEGIS_ROLE_PRIMARY` | live |
| `SStandby` fence (handover timeout, hang) | `shadow_controller.c` `kill((pid_t)ppid, SIGKILL); fenced_pid = ppid;` (two sites) | live |
| `SPromote` | `AEGIS_STORE(shm->port_owner, AEGIS_ROLE_SHADOW)`, where the read result is ignored (FAILOVER1-03, anchored) | live |
| `SActive` bind | `ctrl.sock < 0 && aegis_ctrl_bind(&ctrl) != 0` | live |
| `SAfterDrive` respawn / fence-aware handover / release | `respawn_due && (cur_ppid == fenced_pid ...)`, `handover_req ... cur_ppid != fenced_pid`, `AEGIS_ROLE_NONE` store | live |

## v2: `AegisV2Failover.tla` (pending)

| TLA+ action / variable | contract | implementation to anchor |
|---|---|---|
| `wOwner`, `wEpoch` | §4.9 ownership word `role<<56 \| epoch<<24 \| pid24`, 64-bit CAS | qnx-core: shm word + CAS helper |
| `ACheck` "word not mine → exit" | §4.9 | qnx-core: active loop top, re-read word every tick |
| `ACheck` HANDBACK CAS to the recorded peer, epoch+1 | §4.9 make-before-break | qnx-core: `HANDBACK` handler |
| `ACheck` exit after `ExitTicks` without bind or send, with `critical` | §4.9 "cannot bind/send for 50 ms → CRITICAL + exit" | qnx-core: bind/send deadline |
| `ASend` + plant acceptance `myEp >= pMax` | §3.9 plantd SAFE_CMD `epoch ≥ max_epoch_seen` | scenarios: plantd receive path |
| `ASend` `hbAge' = 0` only after an accepted send | §4.9 liveness = driving (`drive_hb_ns`) | qnx-core: write drive_hb after `sendto` succeeds |
| `ASend` standby supervision guarded by `SuperviseOnlyIfOwner` | **not in the contract yet**: request R1 | qnx-core |
| `SStep` promote: kill only `rec[s]`, CAS epoch+1, grace | §4.9 "kill only the pid it recorded at its own start and still owns the word" | qnx-core: shadow promote |
| `SStep` handback granted → active | §4.9 | qnx-core |
| `Kill`, `Hang_`, `Resume`, `Squat`, ineffective fence | fault model (slay -9, SIGSTOP, foreign bind, EPERM/stuck kill) | campaign: fault injectors |

## v2: `AegisSnapshot.tla` (pending for TwoSlot; live for the v1 negative control)

| TLA+ action | contract | implementation |
|---|---|---|
| `WBegin` (pick `1-idx`, gen odd, normalise +2) | §4.9 two slots + atomic index flip | qnx-core: snapshot publish |
| `WA`, `WB` | copy data | memcpy into the slot |
| `WEnd` (CAS gen odd→even, abandon on failure) | | qnx-core |
| `WFlip` (`idx := s`) | | release store of the index |
| `RIdx` … `RG2`, `Fail` → `fallback` after 3 | §4.9 "retry 3×, then the shadow's own lockstep copy" | qnx-core: snapshot read + promotion |
| Takeover after reap (`PublishAfterBind`) | FAILOVER1-02 | qnx-core: publish only after owning the word **and** after the old pid is reaped (request R4) |
| v1 negative control: single-slot seqlock | | `shared/protocol.h` `aegis_snapshot_publish` / `aegis_snapshot_read` (**live**) |

## v2: `AegisModes.tla` (pending)

| TLA+ (`Step` sub-expression) | contract | implementation |
|---|---|---|
| `estop1`, `armed1`, `armAge1` | §4.6 ESTOP latch / RESET / ENABLE within 10 s; §4.9 fresh shm latched | qnx-core: estop latch + resmgr `estop_reset` |
| `stale1`, `watchdog` | §3.9 freshness clock: new `policy_seq` > 25 ms → WATCHDOG | qnx-core |
| `pfault1` | §4.6 POLICY_FAULT: non-finite or VALID=0; cleared by a new session or ≥ 1 s | qnx-core |
| `badRun1`, `sfault1` | §3.9 3 consecutive nonfinite/implausible → SENSOR_FAULT | qnx-core |
| `freshRun1`, `ramp1`, `done` | §4.6 RECOVERY: 5 fresh VALID non-WARMING, 300 ms ramp | qnx-core |
| `clearRun1`, `pstop1` (with `UseBand`) | §4.4 SSM resume when d_eff > d_stop + 0.05 for 300 ms | qnx-core (SSM in the filter) |
| `auth1` priority order | §4.7 state priority | qnx-core: state selection |

## v2: `AegisSession.tla` (pending)

| TLA+ | contract | implementation |
|---|---|---|
| `Deliver` pin / samePin / switch after `Switch` | §3.9 session pinning, 500 ms | qnx-core: PLANT_STATE receive |
| `fresh` (`seq > last`) | §3.9 replay | qnx-core |
| `Monotonic`, `AddrBound`, `InheritPin`, `AddrValid` (`Validate`) | **not in the contract**: requests R5–R7 | qnx-core + scenarios (plantd challenge answer) + proto-py (message type) |
