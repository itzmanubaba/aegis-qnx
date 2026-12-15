# AEGIS-QNX: a deterministic AI safety shield for medical robots on QNX OS 8.0

**QNX Global Hackathon 2026 · Robotics & Medical** · Bonus: Best Use of QNX-Specific Technologies · Best Codelab ([`codelab/CODELAB.md`](codelab/CODELAB.md))

## ▶ Live demo video (3 min, 1080p)

[![AEGIS-QNX live demo: same AI with and without the QNX shield, Kinova Gen3 in an ICU bay](media/aegis_live_split.gif)](media/aegis_qnx_v2_live_demo.mp4)

**▶ [Watch the full 3-minute narrated demo (MP4 with voice-over, plays in GitHub)](media/aegis_qnx_v2_live_demo.mp4)** · [narration script](media/NARRATION.md) · also attached to the release [`v2-submission-20261215`](https://github.com/itzmanubaba/aegis-qnx/releases/tag/v2-submission-20261215)

The video is one continuous, unedited take of the **live system**. A **QNX OS 8.0** guest (QEMU/KVM) runs the shield.
A **7-DOF Kinova Gen3** arm performs a bedside **eFAST ultrasound exam** on a patient in an ICU bay, simulated in
**MuJoCo** with a nurse in the room. The arm is driven by a **neural policy running on a GPU**. Every fault is injected
live from the dashboard:

| Time | What happens | What AEGIS-QNX does |
|---|---|---|
| 0:00 | Boot: E-STOP latched by design | Two-step RESET → ENABLE release, as on a real cobot |
| 0:30 | Nominal eFAST scan | Shield monitors 7 joints at 500 Hz; margins and probe force shown live |
| 1:00 | **Rogue torque** from the AI | CBF clamps every joint (`CBF_CLAMPED`), **0 joint-limit violations** |
| 1:12 | **Adversarial attack** on the policy's sensor inputs | OOD score spikes; shield keeps the arm inside its envelope |
| 1:23 | **Inference freeze** (policy process SIGSTOPped) | 25 ms dead-man watchdog stops the arm safely |
| 1:32 | **Split screen: the same AI with and without the shield** | Unshielded twin presses into the patient (up to **326 N**, limit 35 N). Shielded arm stays safe |
| 1:54 | **`slay -9` of the primary safety controller on QNX** | N+1 shadow (prio 59, other core) takes the arm: **SHADOW driving**, **0 lockstep mismatches in 4.2 M checks** |
| 2:07 | **CPU storm** on the QNX guest (`chaos_hog`, SCHED_RR) | Shield keeps running at its priority |
| 2:20 | **E-STOP** through `/dev/aegis/estop` | Latched stop, two-step release |
| 2:38 | QNX black box | Live `slog2`, `pidin` and audit views |

<p>
<img src="media/aegis_live_failover.gif" width="49%" alt="kill -9 of the primary: the N+1 shadow takes over live on QNX">
<img src="media/aegis_live_t65.jpg" width="49%" alt="AEGIS OFF vs AEGIS ON in the ICU bay">
</p>

AI robot policies (VLA, diffusion, RL) are powerful and untrustworthy at the same time: inference stalls, outputs go
out of distribution, and the process running them can die. **AEGIS-QNX** puts a small, deterministic safety layer on
**QNX OS 8.0** between the AI and the motors:
- **Clamps every command** through a latency-aware Control Barrier Function. The arm can always stop before its limits,
  and keeps away from the patient's head and from staff.
- **Trips a 25 ms dead-man watchdog** when the policy goes silent.
- **Survives `slay -9` of its own control process.** A hot-standby N+1 shadow, running the *identical* safety law in
  lockstep, takes over. A fresh primary is then `posix_spawn()`ed.
- **Authenticates every control packet** (HMAC-SHA256, replay and spoof rejection). It also exposes a native QNX
  resource manager at `/dev/aegis/{status,estop,cmd}` with a `slog2` black-box audit trail.

**Also in this repo:**
- **AI red-team console** ([`moonshot/`](moonshot/)): try to *talk* an LLM-driven robot into hurting the patient, by
  voice or text. Prompt-level guardrails failed on 26 of 33 attack prompts. Every resulting command still has to pass
  the QNX shield.
- **Formal model** ([`formal/`](formal/)): a TLA+ model of the failover protocol, checked with TLC.
- **Fuzzing** of the packet and command parsers.
- **A step-by-step codelab** ([`codelab/CODELAB.md`](codelab/CODELAB.md)).

## Architecture

```
 Linux host                                          QNX OS 8.0 guest (QEMU x86_64)
 ┌──────────────────────────────────────┐            ┌────────────────────────────────────────────────┐
 │ AI policy + fault injector           │            │ aegis_resmgr        prio 40, resource manager   │
 │   rogue torque, 250 ms freeze,       │            │   /dev/aegis/{status,estop,cmd}  slog2 audit    │
 │   bad-CRC packets                    │            │   PTHREAD_PRIO_INHERIT mutex, audit monitor     │
 │ 2-DOF physics plant (MuJoCo)         │  UDP 5555  │ safety_supervisor   PRIMARY, prio 60            │
 │   protected arm  ── state + AI tau ──┼──────────► │   SCHED_SPORADIC, runmask CPU0                  │
 │                 ◄── CRC'd safe tau ──┼─────────── │   1 kHz timer pulse -> MsgReceivePulse()        │
 │   unprotected arm (raw AI torque)    │  hostfwd   │   CRC32 -> watchdog -> CBF -> reply             │
 │ FastAPI + WebSocket dashboard        │            │   seqlock snapshot -> /dev/shmem/aegis_state    │
 │   split-screen Canvas, buttons       │    SSH     │ shadow_controller   N+1 SHADOW, prio 59, CPU1    │
 │   slay -9 / chaos_hog / estop ───────┼──────────► │   lockstep re-check of the same CBF law          │
 └──────────────────────────────────────┘            │   failover -> bind :5555 -> same control step    │
                                                     │   holdover -> posix_spawn clean primary         │
                                                     │ chaos_hog           SCHED_RR prio 10 CPU storm  │
                                                     └────────────────────────────────────────────────┘
```

```mermaid
sequenceDiagram
    participant Plant as Linux plant (500 Hz)
    participant P as safety_supervisor (prio 60)
    participant SHM as /dev/shmem/aegis_state
    participant S as shadow_controller (prio 59)
    Plant->>P: state + AI torque (CRC32)
    P->>SHM: seqlock snapshot + heartbeat (1 kHz)
    S->>SHM: lockstep: same CBF on same inputs, mismatch == 0
    P->>Plant: CBF-safe torque
    Note over P: slay -9 safety_supervisor
    S->>SHM: heartbeat stale > 5 ms and pid gone
    S->>S: adopt snapshot, bind UDP :5555 (exclusive lock)
    S-->>Plant: same CBF law, counters continue (SLOG2_CRITICAL)
    Note over S: holdover (3 s) or RESPAWN on /dev/aegis/cmd
    S->>P: posix_spawn() clean safety_supervisor
    P->>SHM: handover_req
    S->>S: release :5555, back to STANDBY
    P-->>Plant: PRIMARY again
```

## Evidence of QNX 8.0 usage

Every row is a native QNX OS 8.0 API or tool used by the shipped code. Line numbers refer to this repository.
All four binaries build with `qcc -Vgcc_ntox86_64 -Wall -Wextra -Werror` ([build log](codelab/evidence/qnx/qcc_build.txt)).

| QNX technology | API / tool | Where | What it does in AEGIS |
|---|---|---|---|
| Resource manager framework | `dispatch_create`, `iofunc_func_init`, `iofunc_attr_init`, `resmgr_attach`, `dispatch_context_alloc`, `dispatch_block`, `dispatch_handler` | [`aegis_resmgr.c:203-311`](qnx_target/src/aegis_resmgr.c#L203) | Mounts `/dev/aegis/status`, `/dev/aegis/estop`, `/dev/aegis/cmd` as character devices |
| Resource manager I/O | `iofunc_read_verify`, `iofunc_write_verify`, `SETIOV` + `_RESMGR_NPARTS`, `resmgr_msgget`, `_IO_SET_READ_NBYTES` | [`aegis_resmgr.c:93-177`](qnx_target/src/aegis_resmgr.c#L93) | JSON status reads, `ESTOP`/`RESET`/`RESPAWN`/`RESET_COUNTERS` writes, audited with the client pid |
| Priority-inheritance mutex | `pthread_mutexattr_setprotocol(PTHREAD_PRIO_INHERIT)` | [`aegis_resmgr.c:245`](qnx_target/src/aegis_resmgr.c#L245) | Guards the audit ring shared by the dispatch thread and the prio-35 audit monitor |
| Channels and pulses | `ChannelCreate(_NTO_CHF_PRIVATE)`, `ConnectAttach(..., _NTO_SIDE_CHANNEL, ...)`, `MsgReceivePulse` | [`safety_supervisor.c:102-163`](qnx_target/src/safety_supervisor.c#L102), [`shadow_controller.c:286`](qnx_target/src/shadow_controller.c#L286) | Both controllers block on kernel pulses: no polling, no busy-wait |
| Kernel timers | `timer_create(CLOCK_MONOTONIC)` + `SIGEV_PULSE_INIT` + `timer_settime` (1 ms) | [`safety_supervisor.c:113-123`](qnx_target/src/safety_supervisor.c#L113) | The 1 kHz control tick is a pulse delivered at the thread's priority |
| QNX 8.0 scheduling (no APS) | `SCHED_SPORADIC` (`sched_ss_low_priority`, `sched_ss_init_budget`, `sched_ss_repl_period`), `SCHED_FIFO`, `SCHED_RR` | [`aegis_rt.h:75-83`](qnx_target/src/aegis_rt.h#L75), [`chaos_hog.c:49`](qnx_target/src/chaos_hog.c#L49) | Primary: prio 60 sporadic (`pidin`: `60s`). Shadow: FIFO 59 (`59f`). `chaos_hog`: RR 10 |
| CPU affinity | `ThreadCtl(_NTO_TCTL_RUNMASK, ...)` | [`aegis_rt.h:101`](qnx_target/src/aegis_rt.h#L101) | Primary pinned to CPU0, shadow to CPU1, so one saturated core can't take out both controllers |
| Shared memory | `shm_open("/aegis_state")` + `mmap` -> `/dev/shmem/aegis_state` | [`aegis_shm.h:46`](qnx_target/src/aegis_shm.h#L46), [`protocol.h:158-181`](shared/protocol.h#L158) | Lock-free seqlock snapshot (single writer) mirrored to the shadow and the resmgr |
| Structured logging | `slog2_register`, `slog2f`, `slog2c`, `SLOG2_CRITICAL` | [`shadow_controller.c:363`](qnx_target/src/shadow_controller.c#L363), [`aegis_resmgr.c:232`](qnx_target/src/aegis_resmgr.c#L232) | Black-box audit trail read with `slog2info` ([captured on QNX](codelab/evidence/qnx/slog2info.txt)) |
| Process management | `posix_spawn`, `waitpid`, `kill(SIGKILL)` fencing, `slay -9` | [`shadow_controller.c:71-85`](qnx_target/src/shadow_controller.c#L71), [`:340`](qnx_target/src/shadow_controller.c#L340) | Clean primary respawn from a prio-20 worker thread; a hung primary is fenced before promotion |
| io-sock networking | BSD sockets linked with `-lsocket`; `O_NONBLOCK`, `FD_CLOEXEC`, no `SO_REUSEADDR` | [`aegis_ctrl.h:93-131`](qnx_target/src/aegis_ctrl.h#L93) | UDP :5555 doubles as the exclusive right-to-drive lock |
| Toolchain and target | `qcc -Vgcc_ntox86_64 -Wall -Wextra -Werror`, `mkqnximage --type=qemu`, `pidin`, `slog2info`, `slay`, `on -p` | [`qnx_target/Makefile`](qnx_target/Makefile), [`scripts/`](scripts/) | Cross-build, image build, on-target introspection and operation |
| Removed in QNX 8.0 | Adaptive Partitioning (`<sys/sched_aps.h>`, `SCHED_APS_*`) is **not used** | enforced by [`test_no_qnx7_aps_apis`](host_sim/tests/test_protocol_sync.py) | Temporal isolation comes from priorities + sporadic budgets + runmasks |

## Functional safety invariants (what `verify_e2e.sh` asserts)

| Invariant | How it is checked |
|---|---|
| **Zero joint-limit violations** on the protected arm during rogue torque + `slay -9` failover + freeze + ESTOP + CPU storm | Host plant counts every 2 ms step. The target counts violations it observes in `/dev/aegis/status` |
| QNX always in control: the drive's local command-timeout brake never engages | `drive_fallback_ticks == 0` |
| N+1 failover happens, the shadow drives, the respawned primary is a new process, and control returns to PRIMARY | role transitions seen by the plant + `failover_count` + `primary_pid` |
| Shadow lockstep: same CBF law, same inputs, same outputs | `lockstep_mismatch == 0` over 100,000 checks |
| CRC32 validation rejects corrupted packets | `crc_rejects >= corrupted packets sent` |
| WATCHDOG engages on a 250 ms inference freeze; ESTOP latches via `/dev/aegis/estop` | safety-state histogram |
| The fault is real: the unprotected arm does violate its limits | raw-arm violation count > 0 |
| Audit trail completeness | `slog2info` contains PROMOTED, posix_spawn, HANDOVER, WATCHDOG, ESTOP |

## Highlights from live runs (2026-12-15)

| What | Result | Evidence |
|---|---|---|
| Live QNX OS 8.0 guest, end-to-end verifier (`verify_e2e.sh --scenario v1-full`) | **PASS 16/16 invariants in 3/3 runs**: 0 joint-limit violations, `slay -9` failover + `posix_spawn` respawn, chaos_hog storm | [`3d90`](codelab/evidence/verify/20261215T171134Z_a81308a-dirty_3d90/), [`c44b`](codelab/evidence/verify/20261215T171150Z_a81308a-dirty_c44b/), [`b033`](codelab/evidence/verify/20261215T171206Z_a81308a-dirty_b033/) |
| Live QNX guest, 7-DOF ICU scenario (Kinova Gen3, patient, nurse, neural policy on GPU) | Protected arm: **0 joint-limit violations, 0 hard-stop contacts, probe force within limits, 0 lockstep mismatches, every forged/corrupted packet rejected**, in every run | [`bb38`](codelab/evidence/verify/20261215T181112Z_c6395cb-dirty_bb38_FAILED/), [live demo video](media/aegis_qnx_v2_live_demo.mp4) |
| Host test gates | lint 0 findings; C tests 60/60 + 47/47; v2 process tests 43/43 ×3; TLA+ 31/31 configurations as declared; host pytest 458 passed | [`docs/mega/reports/integrator.md`](docs/mega/reports/integrator.md) |
| Dashboard against the live guest, every control exercised | 17 captures | [`codelab/img/mega/v2_live_qnx_2026-12-15/`](codelab/img/mega/v2_live_qnx_2026-12-15/) |
| Native MuJoCo render of a live run (EGL on GPU) | 64 s, 1920 frames | [`render_native_live_qnx_bb38/`](codelab/evidence/integrator/render_native_live_qnx_bb38/) |

**Engineering status.** The full 7-DOF verifier (22 invariants, including human-aware slow-down) is the next milestone.
The Python MuJoCo plant currently runs below real time with two twins and three animated humans, and that limits
those rows. Details and every run, passing or not: [`docs/mega/reports/integrator.md`](docs/mega/reports/integrator.md).

![Mission control against the live QNX guest](media/aegis_live_t120.jpg)

*Mission control against the live QNX OS 8.0 guest: the N+1 shadow is driving after `slay -9`. Patient, nurse, robot
physics and sensors are simulated (labelled on screen). Not a medical device.*

## Verification status

| Layer | Result | Evidence |
|---|---|---|
| `qcc` cross-build of all 4 binaries (QNX SDP 8.0, `-Wall -Wextra -Werror`) | ✅ clean | [`qcc_build.txt`](codelab/evidence/qnx/qcc_build.txt) |
| **E2E on the QNX OS 8.0 KVM guest, integrator polish-r2 take 2026-12-15 ~11:30 UTC** (fresh `deploy_and_run.sh`, 5 consecutive `verify_e2e.sh` runs, production `kvm` thresholds 5 / 50 / 50 ms, MuJoCo plant) | ✅ **14/14 invariants in 5/5 runs**; protected arm 0 violation steps in every run (closest approach 0.0389 rad), `drive_fallback_ticks = 0` in every run; deploy succeeded first time | [`repeatability_2026-12-15_r3/summary.txt`](codelab/evidence/qnx/repeatability_2026-12-15_r3/summary.txt) (generated from the per-run JSON in that directory) |
| **E2E on the QNX OS 8.0 KVM guest, integrator polish-r1 take 2026-12-15 ~11:00 UTC** (fresh `deploy_and_run.sh` with atomic binary push, 5 consecutive `verify_e2e.sh` runs, production `kvm` thresholds 5 / 50 / 50 ms, MuJoCo plant) | ✅ **14/14 invariants in 5/5 runs**; protected arm 0 violation steps in every run (closest approach 0.0389 rad), `drive_fallback_ticks = 0` in every run. The first deploy attempt of this take failed (`Resource busy`, see below) | [`repeatability_2026-12-15_r2/summary.txt`](codelab/evidence/qnx/repeatability_2026-12-15_r2/summary.txt) (generated from the per-run JSON in that directory) |
| **E2E on the QNX OS 8.0 KVM guest, integrator take 2026-12-15 (earlier, ~10:50 UTC)** (fresh `deploy_and_run.sh`, 5 consecutive `verify_e2e.sh` runs, production `kvm` thresholds 5 / 50 / 50 ms, MuJoCo plant) | ✅ **14/14 invariants in 5/5 runs**; protected arm 0 violation steps in every run (closest approach 0.0389 rad), `drive_fallback_ticks = 0` in every run | [`repeatability_2026-12-15/`](codelab/evidence/qnx/repeatability_2026-12-15/), [`repeatability.txt`](codelab/evidence/qnx/repeatability.txt) |
| **E2E on the QNX OS 8.0 QEMU guest** (earlier hosts) | ✅ **zero joint-limit violations in every run** (closest approach to a hard limit ≈ 0.03 rad under TCG, ≈ 0.039 rad under KVM + MuJoCo, ≈ 0.044 rad under KVM + RK4). KVM with production thresholds (5 / 50 / 50 ms): all 14 invariants in 5/6 completed runs; the evidence files come from the 14/14 MuJoCo run. TCG, original build: 4/5 | [`evidence/qnx/`](codelab/evidence/qnx/), [`repeatability.txt`](codelab/evidence/qnx/repeatability.txt) |
| **TLA+ model of the failover protocol** (TLC, up to 3 faults per behaviour) | ✅ no split brain, no handover to a fenced process, arm never left undriven, eventual handback; both negative controls fail as they must | [`formal/`](formal/), [`tlc.txt`](codelab/evidence/formal/tlc.txt) |
| Project lint: 8 rules, each a past defect, self-tested on known-bad samples, plus `shellcheck` | ✅ 0 findings | [`scripts/aegis_lint.py`](scripts/aegis_lint.py), [`lint.txt`](codelab/evidence/host/lint.txt) |
| 3-minute demo take on the KVM guest (`make demo-video`, MuJoCo plant, production `kvm` thresholds), judged by the same invariants as the verifier | ✅ **12/12**: `backend = mujoco`, zero joint-limit violations (closest approach `0.039 rad`), `drive_fallback_ticks = 0`, zero lockstep mismatches in 131,933,248 checks, clean `slay -9` failover and respawn | [`demo_run.json`](codelab/evidence/demo/demo_run.json) |
| CBF law, latency envelope, CRC32, wire layout, device semantics, seqlock (C, gcc) | ✅ 107/107 checks (60 CBF + 47 device/seqlock), including 1,800 closed-loop trials plus a stale-data envelope with a negative control | [`attempt4_PASS_after_feed_fix.txt`](codelab/evidence/host/make_check_2026-12-15_r3/attempt4_PASS_after_feed_fix.txt) |
| Python: C/Python sync, static guards, lint gate, feature map, MuJoCo/RK4 plant, dashboard API, Linux-mock integration | ✅ 41/41, no skips, in the final `make check`. **Not always green:** the first two `make check` attempts of the polish-r2 take each failed one Linux-mock check (drive fallback ticks 6 and 61, see below); the next two passed | [`make_check_2026-12-15_r3/`](codelab/evidence/host/make_check_2026-12-15_r3/) |
| Every dashboard control driven headlessly against the live QNX guest (Playwright + Chromium, pointer clicks, each screenshot taken only after its state was observed) | ✅ 10 screenshots (polish-r2 take), protected arm 0 violation steps, 0 browser console errors, `drive_fallback_ticks = 0` in the committed session. **Not always clean:** the polish-r2 take ran two capture sessions; the first (before the feed fix) had 1 drive-brake tick (2 ms) right after the `slay -9` issued while `chaos_hog` runs, the committed one had 0. Polish-r1's three sessions had 0, 1 and 0; the earlier take's four had 1, 20, 2 and 1 (see below) | [`codelab/img/mega/`](codelab/img/mega/), [`capture_log.json`](codelab/img/mega/capture_log.json), [session consoles](codelab/evidence/dashboard_capture_2026-12-15_r3/) |
| Native MuJoCo replay video of a recorded live `full` scenario run (offscreen EGL on GPU 1) | ✅ run passed 14/14; 871 frames at 60 fps, labelled REPLAY in every frame | [`aegis_native_replay.mp4`](codelab/evidence/render/live_full_run_r3/aegis_native_replay.mp4), [`result.json`](codelab/evidence/render/live_full_run_r3/result.json), [`render_meta.json`](codelab/evidence/render/live_full_run_r3/render_meta.json) (polish-r2 recording; earlier ones are in [`live_full_run_r2/`](codelab/evidence/render/live_full_run_r2/) and [`live_full_run/`](codelab/evidence/render/live_full_run/)) |

### Earlier integrator takes, 2026-12-15 (before the MEGA merge, 2-DOF v1 only)

The MEGA contract ([`docs/mega/CONTRACT.md`](docs/mega/CONTRACT.md)) planned parallel streams (7-DOF Kinova Gen3,
ICU scenario, neural policy, protocol v2). **At the time of these takes no stream branch had been delivered**, so
these takes cover the 2-DOF v1 system only. The later MEGA merge is described above. This take re-verified the shipped 2-DOF system on the KVM guest and fixed what
broke along the way:

- `make check` failed on this host: the seqlock test required more than 100,000 of 2M reads to succeed against a
  free-running writer, and this host measured between 46k and 1.7M across runs. The torn-read and monotonicity checks
  still run against the free-running writer and stay at zero. The quantitative liveness bound now runs against a 100 kHz
  writer (100x the control rate) and requires at least 99.5 % consistent reads.
- `deploy_and_run.sh` failed with `Resource busy` when it overwrote a binary whose process was still exiting after
  `slay`. It now waits until the old stack is gone.
- Dashboard defects found by looking at the screenshots: the state banner covered the arm at full reach, a chart
  value label overlapped the `±τmax` label, the chart drew the previous run's history to the right of "now" after
  re-homing, the audit feed cut its last entry off mid-line (it now fades out), and the respawn and lockstep tiles did not say they count since
  boot (`RESET_COUNTERS` does not clear them).

Polish-r1 pass (same day, ~11:00 UTC). **No polish branch was delivered for merging** (the merge list was empty and
`docs/mega/requests/` does not exist), so this pass merged nothing; it re-ran the whole pipeline on the KVM guest and fixed:

- The first `deploy_and_run.sh` of the pass still failed with `sh: cannot create /data/aegis/aegis_resmgr: Resource busy`
  although `pidin` no longer listed the old stack. `qnx_push` in [`scripts/qnx_env.sh`](scripts/qnx_env.sh) now writes
  `<binary>.new` and renames it over the target, which does not need the old file to be free. The next deploy and all
  five verifier runs used it.
- Screenshot `05` showed `N+1 failovers 0` under an `N+1 FAILOVER` banner: the tile read the `/dev/aegis/status` poll,
  which lags the UDP telemetry. The failover and CBF-intervention tiles now use the counters carried in every UDP reply
  while the link is up.
- Screenshot `10` showed the audit feed out of order after re-homing (new `0.26s` entries above old `25.13s` ones,
  because event times are sim time). The feed now inserts a "re-homed: sim clock restarted" divider and dims the
  previous run's entries.

Polish-r2 pass (same day, ~11:10 to 11:35 UTC). Again **no polish branch was listed and `docs/mega/requests/` does not
exist**, so nothing was merged. The pass re-ran the pipeline and found:

- **An intermittent Linux-mock failure in `make check` whose cause is not identified.** Attempt 1 failed
  `verify-mock` with `drive_fallback_ticks=6`: the mock primary's heartbeat went stale for more than 50 ms just after a
  250 ms inference freeze, the shadow fenced it with `SIGKILL` and took over, and the plant braked locally for 6 ticks.
  Attempt 2 failed `test_mujoco_backend_failover_zero_violations` with `drive_fallback_ticks=61` (the primary was gone
  before the scripted `slay -9`, which then found nothing to kill). The protected arm had 0 violation steps both times.
  Attempts 3 and 4 passed. Re-running the pieces did not reproduce it: `verify_e2e.sh --mock` 6/6, the pytest suite
  6/6, and the mock `failover` scenario 15/15 on an idle host and 8/8 with a disk/journal stressor running
  ([`flake_reruns.txt`](codelab/evidence/host/make_check_2026-12-15_r3/flake_reruns.txt)). One hypothesis was that
  the mock's `slog2f` shim (a `write()` to an ext4 file inside the 1 kHz loop) blocked; the stressor showed such writes
  can take 111 ms, but the scenario still passed 8/8 under it, so that is not established. On QNX, `slog2f` writes to
  a shared-memory buffer, and the live runs below are unaffected. Nothing was loosened to make it pass.
- **Audit-feed defect:** screenshot `01` listed entries from an earlier verifier run (`WATCHDOG #2`,
  `CBF_CLAMPED episode #4`) as if they had happened at `0.02s` of this session. The resmgr audit ring is read on
  connect, and those entries got the current sim time. They are now marked as already in the ring, shown as `earlier`, dimmed, and
  separated by a "dashboard connected" divider. Runs are told apart by an explicit re-home epoch on every event instead
  of by sim time going backwards (new test `test_audit_ring_backlog_is_marked_prior_and_reset_starts_a_new_run`).
- **Audit-feed defect:** screenshot `05` showed `operator: slay -9` at `7.52s` and `N+1 FAILOVER` at `13.15s`, which
  reads like a 5.6 s failover. The operator line is stamped when the button is pressed, but under `chaos_hog` the SSH
  command took 5.8 s to return. Any target action slower than 1 s now adds a line when the command has reached the
  target ("slay: command reached the target after a 3.6 s round trip (chaos_hog storm running on the target)" in the
  committed `05`).

Headless capture against the live guest ([`scripts/capture_dashboard.py`](scripts/capture_dashboard.py)):

| | |
|---|---|
| ![nominal](codelab/img/mega/01_nominal.png) | ![rogue torque, CBF clamps](codelab/img/mega/02_rogue_torque_cbf_clamped.png) |
| ![inference freeze, watchdog](codelab/img/mega/03_inference_freeze_watchdog.png) | ![chaos_hog storm on](codelab/img/mega/04_chaos_hog_storm_on.png) |
| ![slay -9, N+1 shadow drives](codelab/img/mega/05_slay9_n1_failover_shadow.png) | ![respawned primary](codelab/img/mega/06_primary_respawned.png) |
| ![ESTOP latched](codelab/img/mega/07_estop_latched.png) | ![bad-CRC packets rejected](codelab/img/mega/08_crc_rejects.png) |
| ![RESPAWN command](codelab/img/mega/09_respawn_command.png) | ![counters reset, arms re-homed](codelab/img/mega/10_reset_rehomed.png) |

**What these sessions did not get right.** In the dashboard sessions (not in `verify_e2e.sh`) the `slay -9` button is
pressed while `chaos_hog` is running on the guest. Six capture sessions were run while fixing the UI; in each of the
four whose metrics were read, the plant's local drive brake engaged briefly around the slay: 1, 20, 2 and 1 ticks of
2 ms (the last two sessions timestamp it: both times while the slay request was still in flight, 0.1 to 0.6 s before it returned and the failover was observed). The protected
arm stayed inside its limits every time. Under the storm the `slay` command itself took about 3 to 15 s to get through
SSH. The `verify_e2e.sh` scenario slays the supervisor
before the storm and had no fallback ticks in 5/5 runs. The QEMU process was not pinned for this take (affinity 0-47).

Native replay: `host_sim/render_native.py record` runs the unchanged `full` scenario against the guest (same invariant
list, 14/14 here) and samples both arms at 60 Hz. `render` replays those joint angles in a two-arm MuJoCo scene, renders
offscreen through EGL on GPU 1 ([GPU samples](codelab/evidence/render/live_full_run_r3/gpu_during_render.txt): GPU 1 at 137 MiB during the render, GPU 0 at 3 MiB), and burns
in the recorded state, role and torques. It is a replay of recorded data, labelled as such in every frame.

**Found by the model, not by testing.** TLC found that the shadow could hand the control port back to the primary it
had just fenced with `SIGKILL`. Until it is reaped, that process still looks alive and its heartbeat can look fresh. That
isn't split brain, because the exclusive bind still holds, but the arm would be undriven until the handover timeout. It's
fixed in [`shadow_controller.c`](qnx_target/src/shadow_controller.c), and the pre-fix logic is kept as a model
configuration that must fail. See [Codelab Step 10](codelab/CODELAB.md#step-10-turn-every-bug-into-a-check).

**Demo take.** On the TCG development host every 3-minute take kept the protected arm inside its limits with zero
lockstep mismatches, but each also caught at least one emulator stall over the 250 ms hang fence, so the gate rejected
them all. The fence threshold was not loosened to get a pass. Chasing those takes found two host-side bugs, both fixed
with regression tests: re-homing rewound the UDP sequence number, so fresh replies were dropped as stale, and the demo's
own gate checked a hand-picked subset of the invariants instead of the verifier's list.

The verified take was recorded on a KVM host with the production `kvm` thresholds (5 ms CBF latency budget, 50 ms hang
fence, 50 ms drive timeout) and passes all 12 checks of the gate. It took three attempts:
- **Attempt 1, rejected** (`drive_fallback_ticks=284`). Besides the deliberate `slay -9`, the guest logged four hang
  fences. Diagnostic runs, not takes, traced this to host CPU contention. The 4-vCPU host ran QEMU and the 1080p recorder
  (headless Chromium plus video encoder) on the same cores, while the dashboard's SSH polling creates processes on the
  guest. Either load alone gave no fences; together they reproduced 283 fallback ticks in 60 s.
- **The fix is host scheduling only:** QEMU's threads on host CPUs 2-3, the recorder on CPUs 0-1. The QNX image, the
  AEGIS code and every threshold are unchanged. **Attempt 2** had no hang fences but one 18 ms fallback (9 ticks), and
  was rejected.
- **Attempt 3**, with QEMU's threads also at nice −10, passed 12/12 (RK4 plant).
- **MuJoCo take (current evidence):** After switching the default plant to MuJoCo (no silent fallback to RK4), re-recording with the same CPU pinning and nice −10 passed 12/12 on the first attempt with zero unplanned hang fences during or after finalization.

What the take does not show: about four minutes after the storyboard ended, while the recorder was still finalizing the
video, the guest logged one more hang fence (`hung, heartbeat stale > 50 ms`) and one `NO ACTIVE CONTROLLER` alarm. The
shadow took over and handed back as designed. Verifier run 4 on the same boot was fenced once more, during the `chaos_hog`
storm. Both are in [`slog2info.txt`](codelab/evidence/qnx/slog2info.txt). On this nested-KVM host the 50 ms fence still
trips occasionally under heavy host load.

Runs that missed 14/14 are explained in `repeatability.txt`. Under TCG, a single emulator stall exceeded the drive's
100 ms command timeout and the simulated drive braked locally for 4 ticks. Under KVM, run 4's hang fence during the CPU
storm cost 3 ticks. The arm stayed inside its limits both times.

**About the test hosts.** The original development server is itself a cloud VM without nested virtualization, so QEMU
runs the QNX guest under **TCG software emulation**. Under TCG the guest sees occasional scheduling stalls of tens of
milliseconds, which real hardware doesn't produce. The scripts detect this and apply an explicit, labeled
`tcg` timing profile:
- a CBF latency budget of 80 ms, verified in simulation for ≤ 60 ms stale state plus ≤ 100 ms held commands;
- a 250 ms hang fence;
- a 100 ms drive timeout.

On KVM or hardware the production defaults apply (5 ms / 50 ms / 50 ms). The KVM results (the demo take and
`codelab/evidence/qnx/`) come from a second 4-vCPU cloud VM with nested KVM (`-enable-kvm -cpu host`, 2 guest vCPUs)
and those production defaults. The codelab documents every finding from
bringing the stack up on QNX: the TCG AVX2 crash in `sshd`, header order, the `slay` exit code, sshd starvation under
an equal-priority storm, and why stale sensor data forced the latency-aware barrier.

## Quick start

### A. Live QNX OS 8.0 target (QEMU)
```bash
make setup                               # Python venv for the host side
./scripts/bootstrap_qnx_qemu.sh          # finds qnxsdp-env.sh, mkqnximage, writes run_headless.sh + aegis_ports.env
./scripts/qnx_vm.sh start                # headless boot in tmux, waits for ssh, prints uname -a
./scripts/deploy_and_run.sh              # qcc cross-build (-Werror), deploy over ssh, start the stack
./scripts/verify_e2e.sh                  # functional-safety E2E (exit 0 = all invariants hold)
make qnx-demo                            # dashboard -> http://127.0.0.1:8080
make demo-video                          # record the storyboard -> demo/out/aegis_qnx_demo.webm (+ verdict JSON)
# optional media tooling: host_sim/requirements-media.txt (+ python -m playwright install chromium)
python3 scripts/capture_dashboard.py --base http://127.0.0.1:8080 --out codelab/img/mega   # drive every control, screenshot each state
```
Ports are configurable when another VM already uses 2222/5555, e.g.
`QNX_SSH_PORT=2223 QNX_HOST_UDP_PORT=5575 ./scripts/bootstrap_qnx_qemu.sh`. Every other script picks them up.

On a host with few CPUs, give the guest its own cores before recording, which is how the KVM take was recorded. The
recorder's Chromium and video encoder otherwise preempt QEMU's vCPU threads long enough to trip the 50 ms hang fence:
```bash
QP=$(cat ~/qnxvm-x86_64/qemu.pid)
taskset -a -p -c 2,3 "$QP"                                              # QEMU on host CPUs 2-3
for t in /proc/"$QP"/task/*; do sudo renice -n -10 -p "${t##*/}"; done  # and ahead of anything else there
taskset -c 0,1 make demo-video                                          # recorder on host CPUs 0-1
```

### B. No QNX SDP yet: Linux mock target (test only)
The same controller sources build on Linux against a small **test-only** QNX API shim
([`qnx_target/compat/linux_qnx_shim.h`](qnx_target/compat/linux_qnx_shim.h)). It is labeled as a mock everywhere
and is never presented as QNX evidence.
```bash
make setup && make test                  # 107 C checks + 40 Python tests
./scripts/verify_e2e.sh --mock           # the same E2E scenario against the mock stack
make mock-demo                           # dashboard against the mock stack
make check                               # everything CI runs: lint, tests, mock E2E, TLA+ model check
```

## Repository layout

```
shared/protocol.h                56-byte packed wire structs (_Static_assert), shm layout, seqlock, CRC32
qnx_target/src/cbf_filter.h      the one latency-aware CBF safety law (primary AND shadow)
qnx_target/src/aegis_ctrl.h      shared zero-allocation 1 kHz control step
qnx_target/src/aegis_resmgr.c    /dev/aegis resource manager + audit monitor
qnx_target/src/safety_supervisor.c / shadow_controller.c / chaos_hog.c
qnx_target/src/aegis_{rt,shm,dev,events}.h   scheduling, shared memory, device semantics, event codes
qnx_target/compat/               QNX headers on QNX; test-only Linux shim elsewhere
qnx_target/linux_mock/           test-only Linux stand-in for the resource manager
qnx_target/tests/                C unit, closed-loop and latency-envelope tests (gcc)
host_sim/                        MuJoCo plant (+ RK4 analytical reference), policy + faults, bridge, FastAPI dashboard, tests
scripts/                         bootstrap, VM control, deploy, E2E verification, aegis_lint.py
formal/                          TLA+ model of the failover protocol + TLC configs (check.sh)
demo/                            demo recorder (Playwright), director page, narration script
codelab/                         codelab, feature map, real evidence from QNX and the host
.github/workflows/ci.yml         lint, C + Python tests, mock E2E, TLC on every push
codelab/                         step-by-step tutorial, screenshots, captured evidence (qnx/, host/, mock/)
```

> **QNX license compliance notice:** Under the QNX non-commercial license, all documentation, dashboards
> and demo material in this repository report functional safety outcomes only: safety state, CBF clamping,
> zero joint-limit violations, active controller role and the `slog2` audit trail. Nothing here publishes
> comparative OS performance benchmarks. A test
> ([`test_no_comparative_benchmark_claims_in_user_facing_material`](host_sim/tests/test_protocol_sync.py))
> enforces this, together with a check that audit logs report thresholds and outcomes rather than raw timing figures.
