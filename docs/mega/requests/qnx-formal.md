# Requests from qnx-formal

Each item comes from a TLC run in `formal/` (config named). "Counterexample" means TLC printed a trace; the
traces are in the raw logs of the evidence run `codelab/evidence/qnx-formal/<latest>/tlc/<config>.log`.
All results are **model-checked within bounds** (formal/README.md), not proofs.

## R1 (qnx-core, contract §4.9): re-read the ownership word right before fencing or respawning the standby
Config `AegisV2Failover_supervise` (counterexample, BoundedUndriven violated).
- **What happens:** a controller that has been superseded but is still running supervises the standby. That
  controller was SIGKILLed but not yet reaped, or hung and then resumed. It respawns the standby, and the new
  standby records the dead pid as the peer it may fence. When the real owner later hangs while holding the
  port, the new standby may not fence it, because the contract's kill rule only lets it fence the pid it recorded.
  The arm then stays undriven past the bound. This needs an exclusive bind (an exclusive bind is what blocks the
  port).
- **Ask:**
  - Every "fence/respawn the standby" decision re-reads the word and acts only if `word == (role, my epoch, my pid)`.
  - The respawned standby records the **current word owner** as its peer, not the spawner's view.
  - `AegisV2Failover_shipped` and `_exclbind` pass with this guard (`SuperviseOnlyIfOwner = TRUE`).

## R2 (integrator / campaign, contract §11 I8): I8's "gap ≤ hang_ms + 10 ms" is a single-fault bound
`formal/sweep.sh` (table in formal/README.md):
- **Measured in small instances:** the tight undriven bound with one fault is Hang + 2 ticks (fd passing) and
  Hang + 3 (exclusive bind). With three faults it is 2·Hang + 2 and about Hang + Exit + 2. One three-fault
  sequence is: hang, a fencing SIGKILL that has no effect, then the promoted controller hangs too.
- **Extrapolated, not checked, to dt = 2 ms, hang = 10 ticks, exit = 25 ticks:**
  - one fault: 24 ms / 26 ms, which is within I8;
  - three faults: 44 ms with fd passing, up to 74 ms with an exclusive bind.
- **Ask:** state I8 as a single-fault invariant in CONTRACT §11 and in the README. Campaign runs that inject more
  than one fault should report the gap rather than gate on it.

## R3 (qnx-core, contract §4.9): with an exclusive bind, two cases can only be alarmed, not repaired
Configs `AegisV2Failover_exclbind*`.
- **(a) Hung ex-owner after a HANDBACK.** The handback recipient cannot bind while the hung ex-owner still holds
  the port, and the contract does not let it fence a pid that no longer owns the word. It waits ExitTicks and then
  raises CRITICAL.
- **(b) A squatter process holding :5555 after a failover.** It is alarmed (CRITICAL) but never driven again.
- **Ask:** pass the bound socket between controllers (fd passing via `SCM_RIGHTS`, or a resmgr-held socket), so no
  bind is needed at takeover. Fencing then arbitrates alone, which is the `AegisV2Failover_shipped` configuration
  with the tighter bound. If the bind stays, document (a) and (b) as alarmed, not handled.

## R4 (qnx-core, §4.9 snapshot): publish only after the old writer is reaped
Config `AegisSnapshot_zombie_NC` (counterexample, NoTornAccept violated).
- **What happens:** two slots still give a torn read when the promoted controller publishes while the SIGKILLed
  writer still runs.
- **Ask:** the new writer must first own the word and confirm the old pid is gone (`waitpid`, or `kill(pid, 0)`
  returning ESRCH), and only then publish. It must also normalise an odd generation it inherits (+2).
- `AegisSnapshot_shipped` passes with both rules in place.

## R5 (qnx-core + scenarios + proto-py, §3.9): add a return-routability challenge before any (re)pin
Configs `AegisSession_v2text_hijack` and `AegisSession_nochallenge` (counterexamples, NoAttackerPeer violated).
- **What happens:** the MAC does not cover the UDP source address. A local attacker re-sends plantd's first
  authentic packet from its own address and gets pinned, so SAFE_CMDs go to the attacker and the plant drops to
  drive fallback (STO). This works at cold start, after a controller restart, and after 500 ms of silence. A
  monotonic stamp, address-bound sessions and an inherited pin do not prevent it.
- **Ask:** before pinning, QNX sends a MAC'd challenge (a nonce) to the candidate address. Only plantd, for its
  current session, answers it with a MAC. The pin completes only when the answer arrives.
- `AegisSession_shipped` passes with this. It needs a new message type, a proto-py change.
- **Impact:** the failure is fail-safe (STO), so this is an availability and integrity-of-status issue, not a
  torque hazard.

## R6 (proto-py + qnx-core, §3.3/§3.9): make sessions ordered
Configs `AegisSession_v2text_rollback` and `_rollback_silence` (counterexamples, NoSessionRollback violated).
- **What happens:** `session_id` is random, so after 500 ms of plant silence a replayed packet of an **older**
  plant session is accepted. This works with or without a controller restart.
- **Ask:** add a MAC'd monotonic start stamp to the header, for example a plantd boot counter persisted on disk, or
  `t_wall` at session start. Accept a new session only if its stamp is newer. R5 also blocks this, but the stamp
  is cheap defence in depth.

## R7 (qnx-core, §4.9): carry the receive pin across failover
Config `AegisSession_v2text_rollback` uses a receiver restart.
- **Ask:** the promoted standby takes `(session_id, src, last_seq, stamp)` from the snapshot or its lockstep copy,
  instead of pinning afresh (`InheritPin`).

## R8 (integrator, after the qnx-core merge): flip the pending refinement anchors to live
`formal/anchors.tsv` has 5 `pending` rows for the v2 code.
- **Ask:** after the merge, replace each with the real file and regex and set the status to `live`. `make formal`
  then fails on drift. I cannot do this on my branch, because the v2 C code is not here.

## R9 (harden / integrator): `make formal` now takes about 4.5 min
Measured: `real 4m22s` on 16 workers pinned to CPUs 8-47. It was about 12 s before.
- **Ask:** raise CI timeouts for the `formal` job if needed. `TLC_WORKERS` and `TLC_CPUS` tune it. The Makefile
  target itself needs no change.

## R10 (integrator, README/CODELAB/NARRATION wording, HONESTY2-08 / DEMO3-05)
- **Ask:**
  - Replace "model-checked with TLA+" with "a bounded TLA+ model (model-checked within bounds; formal/README.md)".
  - Point evidence links at `codelab/evidence/qnx-formal/latest`. The old `codelab/evidence/formal/tlc.txt` is a
    hand-written v1 summary without raw logs, and qnx-formal does not own it.
  - Never say "proves" or "guarantees".
