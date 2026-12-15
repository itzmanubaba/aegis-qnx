# qnx-formal report

Branch `mega/qnx-formal`, from `mega-cook` 99b41b9. I changed only `formal/**`, `docs/mega/requests/qnx-formal.md`,
`docs/mega/reports/qnx-formal.md` and `codelab/evidence/qnx-formal/**`. I did not touch the VM, did not push, and
did not read `.env`. TLC binds no ports.

All results here are **model-checked within bounds**: finite instances, listed in `formal/README.md`. Nothing here
is a proof, and the v2 models describe the CONTRACT, because qnx-core's v2 C code is not on this branch.

## What I built

`formal/check.sh` (= `make formal`) now runs **31 configurations over 5 TLA+ modules**.
- Each `.cfg` declares its expected TLC outcome on a `\* EXPECT:` line.
- `*_NC.cfg` are **negative controls**: if one of them does not find its counterexample, the script fails.
- The script also runs `anchors.py` (L-32), which fails when a C anchor of the refinement map drifts.
- `--evidence` writes raw TLC logs, `summary.json` and an `aegis.evidence.v2` manifest to
  `codelab/evidence/qnx-formal/<run_id>/`. `latest` moves only on PASS (HONESTY2-08).
- `--sweep` also stores the bound sweep.
- Hardening: the jar is downloaded to a temp file and its sha256 is checked before it enters the cache
  (SCRIPTS1-09). TLC runs pinned to CPUs 8-47 with 16 workers.

| module | covers (contract) | pass configs | configs expected to fail (negative controls marked NC) |
|---|---|---|---|
| `AegisFailover` | v1 model, unchanged; regression of the shipped fallback code | shipped | reuseaddr_NC (split brain); prefix (fenced handover) |
| `AegisV2Failover` (new) | §3.9/§4.9: CAS ownership word, epoch fencing at plantd, liveness = driving, 50 ms bind/send deadline with CRITICAL + exit, external bind failure (squatter), async SIGKILL, ineffective fence, standby death, hang without assumed resume, respawn as standby, HANDBACK | shipped (fd passing), exclbind, 1fault, exclbind_1fault (+ liveness `EventuallyDrivenOrAlarmed`) | **nofencing_NC** → NeverTwoDriversAccepted; **hbliveness_NC** → BoundedUndriven; 4 tightness configs (bound − 1 fails); supervise (design gap R1) |
| `AegisSnapshot` (new) | §4.9 two-slot snapshot, kill between any two stores, takeover writer may also die, reader retry 3× then fallback | shipped (NoTornAccept, ReaderNeverBlocked, QuiescentReadSucceeds) | **singleslot_NC** (v1 seqlock, L-03) → torn read; **zombie_NC** (FAILOVER1-02) → torn read |
| `AegisModes` (new) | §3.9/§4.4/§4.6/§4.7: ESTOP latched at boot, RESET+ENABLE within window, WATCHDOG, POLICY_FAULT, SENSOR_FAULT, RECOVERY after 5 fresh records + ramp, HUMAN_SLOW / PROTECTIVE_STOP hysteresis, inference-server death = new policy_session | shipped (11 safety properties), live (liveness, reduced alphabet) | **onefresh_NC** (AI3-01); **estop1step_NC**; **nohyst_NC**; vacuity (liveness premise satisfiable) |
| `AegisSession` (new) | §3.3/§3.9: session + peer pinning, 500 ms switch rule, replay window, attacker re-sends captured authentic packets from its own address, plantd restart, receiver restart | shipped (with recommended hardening) | **nopin_NC**; **noreplay_NC** (L-11); switch_sanity; **findings** v2text_hijack, v2text_rollback, v2text_rollback_silence, nochallenge |

Contract §9 properties, as model-checked within bounds:
- Plant never accepts two drivers: `NeverTwoDriversAccepted`.
- Never undriven beyond the bound: `BoundedUndriven`, tight bounds measured.
- ESTOP never cleared without RESET+ENABLE: `EstopReleaseNeedsResetEnable`.
- No RECOVERY without 5 fresh records: `RampNeedsFresh`, counted by a ghost independent of the implementation
  counter.
- Liveness under fairness: `EventuallyDrivenOrAlarmed` and `EventuallyFullAgain`.

The three negative controls the contract names (no fencing, single-slot snapshot, heartbeat liveness) exist and
each produces its counterexample. Tier B: `formal/REFINEMENT.md` maps each TLA+ action to a contract section and
to C or Python. The v1 anchors are **live** (16/16 match). The 5 v2 anchors are **pending** until qnx-core
merges (R8).

## What the models found (details and asks in `docs/mega/requests/qnx-formal.md`)

- **R1**: a superseded but not yet reaped controller can still respawn or fence the standby. With an exclusive bind
  this leaves the arm undriven with no alarm inside the bound. Fix: re-read the ownership word before supervising;
  `_shipped` passes with that guard.
- **R2**: I8 ("gap ≤ hang_ms + 10 ms") holds only for a single fault. Measured tight bounds: Hang+2 (fd passing)
  and Hang+3 (exclusive) for 1 fault; 2·Hang+2 and Hang+Exit+2 (or 2·Hang+3) for 3 faults. Extrapolated, **not
  checked**, to real ticks: 24/26 ms for 1 fault (within 30 ms); 44 ms and up to 74 ms for 3 faults.
- **R3**: with an exclusive bind, a hung ex-owner after a HANDBACK, or a port squatter, can only be alarmed, never
  repaired. Fix: pass the socket between controllers instead of re-binding.
- **R4**: a two-slot snapshot still tears if the new writer publishes before the old writer is reaped.
- **R5/R6/R7**: §3.9 pinning as written lets a local attacker re-pin the peer to itself by re-sending plantd's
  first authentic packet. It also accepts a replayed *older* plant session after 500 ms of silence, with or
  without a controller restart. In both cases the plant falls back to STO, so this is an availability and status
  integrity issue, not a torque hazard. A monotonic stamp, address-bound sessions and an inherited pin are not
  enough on their own (`nochallenge` fails). A return-routability challenge closes the hijack.

## Commands run and real results

- `make formal` at 6d9b211: `formal/check.sh: all 31 configurations behaved as declared`, real 4m25.6s, exit 0.
- `./formal/check.sh --evidence --sweep` at 6d9b211: 31/31 as declared, real 6m9s, exit 0. Evidence in
  `codelab/evidence/qnx-formal/20261215T123005Z_6d9b211_9ec3/`. Its `started_utc` equals its end time, because of
  a bug fixed in 6b818dc. The run is kept unedited.
- `./formal/check.sh --evidence --sweep` at 6b818dc: 31/31 as declared, real 3m50.8s, exit 0. This is
  `latest = 20261215T123409Z_6b818dc_cb85`. Its `summary.json` records 10/10 negative controls showing their
  hazard and 16 sweep rows.

Selected distinct-state counts from that run:

| config | result | distinct states |
|---|---|---|
| V2Failover_shipped | pass | 183468 |
| V2Failover_exclbind | pass | 149741 |
| Modes_shipped | pass | 70392 (16.9 M transitions) |
| Modes_live | pass | 34883 |
| Session_shipped | pass | 54072 |
| Snapshot_shipped | pass | 26235 |
| Failover_shipped (v1) | pass | 50686 |

Bound sweep (`formal/sweep.sh`, same evidence run), as faults/exclusive/Hang/Exit: tight bound:
- 1/F/2/3: 4
- 1/F/3/3: 5
- 1/T/2/3: 5
- 1/T/3/4: 6
- 3/F/2/3: 6
- 3/F/3/3: 8
- 3/T/2/3: 7
- 3/T/3/4: 9

Each value passes, and the value one below it fails.

Self-tests of the harness, on a scratch copy of `formal/`, not committed:
- I set `Fencing = TRUE` in `nofencing_NC` and `TwoSlot = TRUE` in `singleslot_NC`, then ran
  `check.sh --only 'Aegis*_NC'`. Both failed with "NEGATIVE CONTROL DID NOT SHOW ITS HAZARD", exit 1.
- I changed one comment in a copy of `shadow_controller.c` and ran `anchors.py --repo <copy>`. It printed
  `DRIFT ... SStandby(hang fence)`, `15/16 live anchors match`, exit 1.

## What does not work yet / limits

- **The v2 models are design models.** No v2 C code exists on this branch, so the 5 refinement anchors are
  `pending` and the results say nothing about qnx-core's implementation until R8 is done.
- **Abstract ticks.** Real tick values (hang = 10 ticks, exit = 25 ticks) were not model-checked, because the
  state space grows with them. The ms figures in R2 are an extrapolation from two points per series. For three
  faults with an exclusive bind, those two points cannot tell Hang+Exit+2 from 2·Hang+3.
- **AegisModes liveness** is checked only under a reduced environment alphabet. Safety uses the full alphabet.
- **v1 model limits** are documented, not fixed (FAILOVER1-01/04, FAILOVER2-01/02, FAILOVER3-02/03). The v1
  `AegisFailover.tla` is kept as history; `AegisV2Failover` drops each of those assumptions for v2.
- **Out of scope:** HMAC is modelled as unforgeable. Weak-memory orderings are not modelled; shared memory is
  treated as sequentially consistent. CBF maths and real-time behaviour are out of scope.
- **Other people's files:**
  - `make formal` now takes about 4–6 min instead of about 12 s (R9).
  - CODELAB.md quotes the old `check.sh` output format and the `reuseaddr` config name, which is now
    `AegisFailover_reuseaddr_NC.cfg`. `codelab/evidence/formal/tlc.txt` is a hand-written v1 summary. I left all
    of these alone; R10 asks the integrator to repoint them.
