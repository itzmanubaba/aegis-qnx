# formal/: TLA+ models of the AEGIS-QNX safety protocols

Everything in this directory is **model-checked within bounds** with TLC (tla2tools 1.7.4, pinned by sha256 in
`check.sh`). Model checking explores every behaviour of a *finite instance*: a few controller incarnations, a few
faults, small tick counts. It does not prove anything about larger instances or about the C code. Where a model
describes the v2 design, the code that implements it (qnx-core) is not on this branch yet; `REFINEMENT.md` lists
which actions are anchored in real code and which are still pending.

```
make formal                         # = formal/check.sh, all configs, about 3-4 min on 16 workers
formal/check.sh --only 'AegisV2*'   # a subset
formal/check.sh --evidence [--sweep] # also writes raw TLC logs (+ the bound sweep) + manifest to codelab/evidence/qnx-formal/<run_id>/
formal/sweep.sh                     # tight undriven bound vs Hang / ExitTicks / faults (about 2 min)
TLC_WORKERS=4 TLC_CPUS=0-3 formal/check.sh
```

Each `<Module>_<name>.cfg` states on its `\* EXPECT:` line what TLC must report: `pass`, or the exact violation.
`check.sh` fails if any configuration behaves differently, in either direction. Configs named `*_NC.cfg` are
**negative controls**: they turn off one mechanism, and TLC must then find the hazard that mechanism exists for. A
negative control that finds nothing fails the script, because it would mean the model cannot see that hazard.
`check.sh` also runs `anchors.py`, which fails when a C anchor of the refinement map no longer matches the code
(L-32).

## Models

| module | what it covers | contract |
|---|---|---|
| `AegisFailover.tla` | **v1** shadow failover as shipped in `qnx_target/src` (port bind as lock, fence, respawn, handover). Unchanged from v1; kept as a regression of the shipped fallback code. | v1 |
| `AegisV2Failover.tla` | **v2** N+1 redundancy: 64-bit ownership word (CAS), epoch fencing at plantd, liveness = driving (drive_hb written only after a sent SAFE_CMD), bounded bind/send deadline with CRITICAL + exit, external bind failure (a squatter on the port), standby promotion, respawn as standby, HANDBACK make-before-break, asynchronous SIGKILL (a killed process may still run until reaped), an ineffective fencing SIGKILL, hangs without assumed resume, standby death | §3.9 plantd SAFE_CMD, §4.9 |
| `AegisSnapshot.tla` | the shared-memory snapshot: two slots + generation per slot + index flip, a writer killed between **any** two stores, takeover by a second writer that may itself be killed, reader retry 3x then fall back to its own copy | §4.9 |
| `AegisModes.tla` | one controller's stop and recovery logic per 2 ms tick: ESTOP latched on a fresh segment, released only by RESET then ENABLE inside a window; WATCHDOG (no new policy_seq); POLICY_FAULT (non-finite tau_ai or VALID=0, cleared by a new policy_session or a timeout); SENSOR_FAULT (3 bad encoder ticks); RECOVERY with N fresh VALID non-WARMING records, then a ramp; HUMAN_SLOW / PROTECTIVE_STOP with a resume band and hysteresis; inference-server death as a new policy_session | §3.9 policy record, §4.4, §4.6, §4.7 |
| `AegisSession.tla` | PLANT_STATE sessions and peer pinning: first authenticated packet pins (session_id, src), switch only after 500 ms of silence, replay window; attacker can re-send any captured authentic packet from its own address (the MAC does not cover the UDP source); plantd restarts with a new session and maybe a new port; receiver restarts (controller failover) | §3.3, §3.9 |

## Configurations and results

Results are from `formal/check.sh` runs on this branch. The evidence run (`--evidence`) stores every raw TLC log.
Distinct-state counts vary by a few percent between runs, because TLC's multi-worker search order is not
deterministic for violated configurations.

| config | expect | what it shows |
|---|---|---|
| `AegisFailover_shipped` | pass | v1: no split brain, the shadow never hands over to a pid it fenced, recovery (v1 assumptions, see Limits) |
| `AegisFailover_reuseaddr_NC` | NoSplitBrain violated | v1: without an exclusive bind, two controllers drive |
| `AegisFailover_prefix` | NeverHandOverToFenced violated | v1 regression: the pre-fix shadow handed the port back to a fenced pid |
| `AegisV2Failover_shipped` | pass | v2 with no port exclusivity at all (fd passing / SO_REUSEADDR): plant never accepts a superseded controller after its successor (`NeverTwoDriversAccepted`), epochs unique, undriven at most `UndrivenBound = 6` ticks unless CRITICAL is raised or no controller process is alive, and always eventually driven or alarmed (liveness under weak fairness) |
| `AegisV2Failover_tight` | BoundedUndriven violated | the bound 6 is tight in this instance: 5 fails |
| `AegisV2Failover_exclbind` | pass | v2 with an exclusive UDP bind: the undriven bound grows to 7 |
| `AegisV2Failover_exclbind_tight` | BoundedUndriven violated | 6 fails with an exclusive bind |
| `AegisV2Failover_1fault` / `_1fault_tight` | pass / violated | single fault, fd passing: tight bound 4 = Hang + 2 |
| `AegisV2Failover_exclbind_1fault` / `_tight` | pass / violated | single fault, exclusive bind: tight bound 5 = Hang + 3 |
| `AegisV2Failover_nofencing_NC` | NeverTwoDriversAccepted violated | without epoch fencing at plantd, a superseded controller (hung, or not reaped after SIGKILL) is accepted after its successor |
| `AegisV2Failover_hbliveness_NC` | BoundedUndriven violated | v1 liveness (loop heartbeat before bind, no exit deadline, L-04): the arm is undriven and nobody alarms |
| `AegisV2Failover_supervise` | BoundedUndriven violated | a design gap found by this model, see `docs/mega/requests/qnx-formal.md` R1 |
| `AegisSnapshot_shipped` | pass | no torn read is ever accepted; the reader never blocks; once writers are quiet a read succeeds |
| `AegisSnapshot_singleslot_NC` | NoTornAccept violated | the v1 seqlock (`shared/protocol.h`): kill mid-publish, the next writer leaves parity inverted, a reader accepts torn data (L-03) |
| `AegisSnapshot_zombie_NC` | NoTornAccept violated | two slots are not enough if the new writer publishes while the killed one may still run (FAILOVER1-02) |
| `AegisModes_shipped` | pass | 10 safety properties, listed below |
| `AegisModes_live` | pass | liveness: if the environment eventually stays good and ESTOP is eventually released, full authority returns and stays (reduced environment alphabet) |
| `AegisModes_vacuity` | temporal violated | the liveness premise is satisfiable, so `_live` is not vacuous |
| `AegisModes_onefresh_NC` | RampNeedsFresh violated | v1: one fresh packet restores authority (AI3-01) |
| `AegisModes_estop1step_NC` | EstopReleaseNeedsResetEnable violated | v1: a single write releases ESTOP |
| `AegisModes_nohyst_NC` | ProtectiveStopHysteresis violated | resuming inside the d_stop + 0.05 band, so a person at the edge makes the arm stop and go |
| `AegisSession_shipped` | pass | with the recommended hardening: no replay, no session rollback, replies never go to the attacker, a pin changes only after silence |
| `AegisSession_switch_sanity` | NeverSwitched violated | with all hardening on, a legitimate plantd restart is still followed |
| `AegisSession_v2text_hijack` | NoAttackerPeer violated | **finding**: §3.9 as written lets a local attacker re-send plantd's first authentic packet from its own address and get pinned (cold start or receiver restart) |
| `AegisSession_v2text_rollback` | NoSessionRollback violated | **finding**: §3.9 as written accepts an older plant session after a receiver restart |
| `AegisSession_v2text_rollback_silence` | NoSessionRollback violated | **finding**: the same rollback with only 500 ms of plant silence, no restart |
| `AegisSession_nochallenge` | NoAttackerPeer violated | a monotonic session stamp, address-bound sessions and an inherited pin are still not enough without a return-routability challenge |
| `AegisSession_nopin_NC` | SwitchOnlyAfterSilence violated | without pinning, the peer flips at once |
| `AegisSession_noreplay_NC` | NoReplayAccept violated | without `seq <= last` (v1, L-11), a captured packet is accepted twice |

`AegisModes_shipped` checks:
- `EstopLatchedAtBoot`
- `EstopReleaseNeedsResetEnable` (ESTOP never cleared without RESET then ENABLE inside the window)
- `NoAuthorityWhileStopped`
- `EstopMeansSTO`
- `WatchdogHolds`
- `NonfiniteNeverDrives`
- `NoJumpToFull` (after a stop, only via the ramp)
- `RampNeedsFresh` (no RECOVERY ramp without 5 consecutive fresh records, counted by a ghost independent of the implementation counter)
- `NewSessionRecovers`
- `HumanStopHolds`
- `ProtectiveStopHysteresis`

## Bounds and the tick mapping (what "within bounds" means here)

| model | instance checked |
|---|---|
| AegisV2Failover | 5 controller incarnations (initial active, initial standby, 3 respawns); 3 faults (1 in `_1fault`); 1 HANDBACK. Tick = one control period. `Hang = 2` and `ExitTicks = 3` stand in for hang_ms = 20 ms and the 50 ms bind/send deadline. |
| AegisSnapshot | 2 writers; 2 publishes each; 2 kills; 1 reader with 3 retries. Every shared store is a separate step. |
| AegisModes | `WD = 3` (25 ms), `Win = 2` (10 s), `PFClear = 3` (1 s), `ResumeTicks = 3` (300 ms), `RampTicks = 2` (300 ms), `NeedFresh = 5` (the real 5). Safety uses the full environment alphabet (17 M transitions). Liveness uses a reduced alphabet (no warming/invalid records, no slow/lost human). |
| AegisSession | 3 plant sessions; 2 packets per session; 1 receiver restart; `Switch = 2` silence quanta (500 ms). |

The bounds above are **abstract**. TLC did not check the real values (dt = 2 ms, so hang_ms = 20 ms is 10 ticks and
the 50 ms bind/send deadline is 25 ticks), because the state space grows with them. `formal/sweep.sh` measures the
tight undriven bound (smallest passing `UndrivenBound`, with the value below it failing) on small instances:

| faults | port | Hang, Exit = 2, 3 | Hang, Exit = 3, 4 | fits |
|---|---|---|---|---|
| 1 | fd passing | 4 | 5 | Hang + 2 |
| 1 | exclusive bind | 5 | 6 | Hang + 3 |
| 3 | fd passing | 6 | 8 | 2 Hang + 2 |
| 3 | exclusive bind | 7 | 9 | Hang + Exit + 2 or 2 Hang + 3 (these two points cannot separate them) |

The following is an **extrapolation, not a checked result**. If the single-fault fits hold at Hang = 10, a single
fault leaves the arm undriven for at most 12 ticks (24 ms) with fd passing and 13 ticks (26 ms) with an exclusive
bind. Both are inside the contract's I8 bound of hang_ms + 10 ms = 30 ms. Under three faults (a hang, a fencing
SIGKILL that has no effect, then the promoted controller hanging too), the fits give 22 ticks (44 ms) and 23 to 37
ticks (46 to 74 ms). That exceeds I8, so I8 can only be a single-fault bound (request R2). The `_1fault` configs pin
the single-fault values in `check.sh`.

Modelling assumptions:
- ticks are synchronous and every live, unhung controller completes one loop iteration per tick (the real-time
  claim itself is tested on target, not here);
- the plant accepts at most what the contract's SAFE_CMD rule admits;
- the shared memory is sequentially consistent (no C11 weak-memory reorderings; the C code must use the contract's
  acquire/release or seq_cst atomics);
- faults are bounded (`MaxFaults`), and resume after a hang is possible but never assumed fair.

## Limits (what is NOT checked)

- **No proof**: only the instances above. Nothing is claimed for more controllers, faults, sessions or real tick
  values.
- **v2 models describe the contract, not code**: qnx-core's v2 C is not on this branch. `anchors.tsv` marks those
  anchors `pending`, and the integrator flips them to `live` after the merge (REFINEMENT.md). Until then the v2
  results say the *design* is consistent; they say nothing about the implementation.
- **v1 model limits** (found in review, left as v1 history, not fixed in `AegisFailover.tla`):
  - FAILOVER1-01: the v1 model has no external start, so a second primary started by hand is not explored;
  - FAILOVER1-04: it assumes hung processes eventually resume (weak fairness on Resume);
  - FAILOVER2-01/02: it assumes an initial primary, and it models bind and owner-store as one atomic step;
  - FAILOVER3-02/03: no shadow death, no hold-over.

  `AegisV2Failover` drops each of these assumptions for v2.
- CBF mathematics, torque values, the neural policy, CRC/HMAC correctness and real-time scheduling are out of
  scope for TLA+ here. HMAC is modelled as perfect: the attacker cannot forge, only replay.

TLC runs bind no ports and do not touch the QNX VM.
