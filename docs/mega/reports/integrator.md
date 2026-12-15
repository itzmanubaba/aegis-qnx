# Integrator report: MEGA merge into `mega-cook` (2026-12-15)

Everything below comes from runs executed during this integration on this host (48 cores, 2x Tesla P100, QNX OS 8.0
x86_64 guest under QEMU/KVM). Runs that failed are kept as `<run_id>_FAILED` and are listed here. Nothing was pushed.

## 1. Merge status

All 18 stream branches were merged with `git merge --no-ff`, in dependency order: harden, proto-py, qnx-core,
qnx-formal, robot, scene, human, scenarios, brain-train, brain-serve, fuzz, render-3d, render-native, ui-back,
ui-front, campaign, moonshot, demo. Merge commits `badeeec` .. `e79c766`. No merge had a textual conflict. The
integration bugs were semantic and are fixed in the commits after `e79c766` (section 3).

## 2. What runs where, and what it showed

### 2.1 Live QNX OS 8.0 guest, v1 path (2-DOF arm, CRC protocol) - PASS 3/3

`./scripts/deploy_and_run.sh --proto v1`, then 3 times
`flock /tmp/aegis-net.lock flock -x /tmp/aegis-evidence.lock ./scripts/verify_e2e.sh --target qnx --scenario v1-full`:

| run | result | protected arm | failover | chaos_hog seen at 10r |
|---|---|---|---|---|
| [`20261215T171134Z_a81308a-dirty_3d90`](../../../codelab/evidence/verify/20261215T171134Z_a81308a-dirty_3d90/) | PASS 16/16 | 0 violation steps, closest 0.0389 rad | primary 56430611 -> 58134549 | 45 pidin lines |
| [`20261215T171150Z_a81308a-dirty_c44b`](../../../codelab/evidence/verify/20261215T171150Z_a81308a-dirty_c44b/) | PASS 16/16 | 0, closest 0.0389 rad | 58134549 -> 62033944 | 50 |
| [`20261215T171206Z_a81308a-dirty_b033`](../../../codelab/evidence/verify/20261215T171206Z_a81308a-dirty_b033/) | PASS 16/16 | 0, closest 0.0389 rad | 62033944 -> 68325402 | 41 |

Before those, six v1-full runs failed and are kept: three at step [4] (`*_b6f5`, `*_2e11`, `*_8fd1`: the v1
controller reported INIT, not ESTOP, while latched before the first plant packet) and three at step [6] (`*_ec02`,
`*_d3eb`, `*_f426`: the host-side ssh `pidin` sampler was starved by the very `chaos_hog` storm it samples). Fixes in
section 3. All 16 functional invariants held in those six runs as well; the failures were in the verifier steps.

### 2.2 Live QNX OS 8.0 guest, v2 path (7-DOF Kinova Gen3, ICU bay, humans, HMAC protocol) - FAIL, recorded

`./scripts/deploy_and_run.sh` (v2: `aegis_resmgr2`, `aegis_primary` SCHED_SPORADIC 60 on CPU0, `aegis_shadow` FIFO 59,
ESTOP latched at boot), then `verify_e2e.sh --target qnx --scenario bedside_efast --reset-boot-latch [--model ...]`.

| run | policy | verdict | held rows | notes |
|---|---|---|---|---|
| `20261215T161808Z_411b63c_8562_FAILED` | expert (SCRIPTED) | FAIL | 9/14 | |
| `20261215T165300Z_a81308a_151c_FAILED` | expert | FAIL | 8/15 | redundancy SINGLE at the end |
| `20261215T170150Z_a81308a-dirty_827a_FAILED` | expert | FAIL | 12/16 | its plantd manifest wrongly said "LINUX MOCK TARGET" (fixed, section 3) |
| `20261215T180849Z_c6395cb-dirty_630f_FAILED` | gen3_efast_v1 (neural) | FAIL | 10/15 | brain crash-looped (CPU venv, no torch): `policy_replies = 0` |
| `20261215T181112Z_c6395cb-dirty_bb38_FAILED` | gen3_efast_v1 (neural, GPU 0) | FAIL | 10/15 | 1988 policy replies; plant ran at ~0.6x real time |

(`20261215T170047Z_a81308a_48dc_FAILED` and `20261215T170115Z_a81308a-dirty_d31c_FAILED` aborted before the run:
the deploy had not finished, `/dev/aegis/status` was missing.)

**Held in every completed live v2 run:** I1 (protected arm 0 joint-limit violation steps), I2 (0 hard-stop contacts),
I4 (probe force within limits), I9/I10 (corrupted and spoofed frames rejected by cause), I12 (0 lockstep
mismatches), I19, I20 (reply ratio >= 0.95), I22. The unprotected twin crossed its limits in the same runs (negative
control).

**Did not hold:** I6 (HUMAN_SLOW never seen; the nurse came within 0.12 m while the shield was in SENSOR_FAULT /
RECOVERY), I7 (no failover edge inside a fault window), I8 (`drive_fallback_ticks` 258 in the last two runs), I11
(WATCHDOG not seen on tamper, because the policy was never fresh long enough), I21 (WATCHDOG/ESTOP lines missing in
the slog2 window).

**Why:** the host-side plant (`world.scenarios.plantd`, one Python process stepping two MuJoCo twins plus three
animated humans at 500 Hz) does not keep real time. The shield treats state older than 10 ms as SENSOR_FAULT
(`SENSOR_NOSTATE_MS`), so it spends most of a run in SENSOR_FAULT/RECOVERY instead of NOMINAL (run `bb38`: RECOVERY
25,927 ticks, NOMINAL 502). Profiling found two hot spots, both fixed (exact, tested): the nurse script recomputed its
door-crossing times by a 2 ms scan of the whole walk on every control step (about 80 % of plantd's CPU once the nurse
started), and the separation metric called `mj_geomDistance` for ~800 robot x staff geom pairs every step. Measured
on a dedicated core: 3.2 ms per control step with the nurse active (budget 2 ms). `skipped_steps` dropped from
~199k to 18.9k per run and `host_stalls_20ms` from ~6.8k to 10, but plantd still runs at about 0.6x real time. The
remaining cost is spread (human sphere interpolation, two MuJoCo twins, sensor packing); this is the main open item.

Target-side observation, not a claim about QNX speed: `deadline_misses` on the v2 primary varied by deploy, from 0
to every tick (release lateness in the 500-1000 us bucket). Not investigated further.

### 2.3 Linux mock, v2 (`make verify-mock`, LINUX MOCK TARGET - NOT QNX)

Runs `20261215T160006Z_c5e444b-dirty_499c` (INCONCLUSIVE, before the verdict mapping fix), `*_47f3_FAILED` (9/14),
`*_02a8_FAILED` (11/14), `*_4007_FAILED`, `*_f27c_FAILED`, `*_550b_FAILED` (9/15). Same pattern as live: I1/I2/I4
held, I6/I8/I13 failed.

`host_sim/tests/test_mock_target.py::test_plantd_v2_against_qnx_core_mock` (plantd + policy double + qnx-core's real
v2 mock binaries, rogue `into_patient` plus `kill -9` of the primary inside the rogue window): **I1 failed in 3 of
the 4 runs I made** (protected violation steps 713, 592, 326; 0 in the fourth), each time with 1 protected hard-stop
contact. The plantlog of one failing run shows joint 6 driven into its mechanical stop (2.09 rad) by inertial
coupling from joint 4 while the shadow drove in FAILOVER, although the shield commanded the maximum opposing torque.
This is the known model-mismatch gap (the contract's `e_tau` has no inertial-coupling term; qnx-core, robot and
campaign all flagged it) showing up with the real Menagerie dynamics. The test asserts only rows I2, I9, I10, I11,
I19, so it fails when I2 fails. **Not fixed; safety-relevant.**

### 2.4 Build and test gates (all under `flock /tmp/aegis-net.lock` where they bind ports)

| gate | command | result |
|---|---|---|
| lint | `python3 scripts/aegis_lint.py` | 0 findings, 1 known debt (qnx-core `aegis_ctrl.h:172` recv without MSG_TRUNC, v1 path) |
| C host tests | `make -C qnx_target host test host-test-unit` | v1 60/0 + 47/0; crypto 48/0, dyn 1057/0 (x2), rx 109/0, shm2 13/0, status 62/0, shield 915/0 |
| v2 process test | `host_sim/.venv/bin/python qnx_target/tests/v2/test_mock_procs.py` | 43/43 in 3 consecutive runs after the HANDBACK check fix (before: 42/43, 37/43) |
| QNX cross-build | `source ~/qnx800/qnxsdp-env.sh; make qnx` | v1 + v2 binaries, `qcc -Werror`, clean |
| TLA+ | `make formal` | all 31 configurations behaved as declared; anchors 16/16 live, 5 pending (3 min 10 s) |
| host pytest | `cd host_sim && .venv/bin/python -m pytest -q -m "not gpu and not qnx" tests` | 458 passed, 4 skipped (gpu/qnx-marked), 11 xfailed, 0 failed (6 min 28 s) |
| same, earlier | | 3 failed (brain-serve CPU test used removed doubles; v2 mock I2; plantd link health) + 3 unmarked skips; fixed or see below |
| fuzz | `fuzz_v2_open` differential 120 s | 0 crashes with the strict-mode oracle muted (see `codelab/evidence/integrator/fuzz_v2_open_diff_120s.txt`) |

`test_plantd_e2e.py::test_link_health` (Python doubles) failed in 2 of 3 runs I made (415 and 428 fallback ticks of
7000, one ~300 ms command gap each; bound 5 %); it passed in the last full run. The gap's cause was not found.

Not run: `make test-gpu` (GPU-marked tests) after the brain-serve rig fix; `make fuzz` (no root target); the full
`make check` as one command (its parts were run separately as above).

### 2.5 Dashboard against the live guest

`AEGIS_DASH_PORT=8150 ./scripts/world_demo.sh --target qnx --model gen3_efast_v1` (brain on GPU 0, plantd, dashboard),
then a Playwright + Chromium script (WebGL through ANGLE/Vulkan on the Tesla P100) that clicks every control: overlays,
quality tiers, split view, every fault button, MARK, RESET_COUNTERS, chaos_hog, slay -9, RESPAWN, HANDBACK, E-STOP,
hold-to-RESET + ENABLE, record, replay, scenario load/reset, then 1280x800. Screenshots, the click log and the browser
console are in [`codelab/img/mega/v2_live_qnx_2026-12-15/`](../../../codelab/img/mega/v2_live_qnx_2026-12-15/). I
looked at every capture; defects found and fixed in this pass:

1. **The robot was missing from the 3D view** ("MISSING ASSETS (11)"): the world manifest pointed robot meshes at
   `meshes/gen3/r_base_link.glb` (attach prefix) and scene quads at `.glb` files that do not exist. Robot meshes now
   map to the exported GLBs; small procedural scene meshes are shipped inline.
2. **The 3D view was washed out to white**: 8 manifest spot lights at the intensity tuned for the synthetic
   fixture's few lights. The spot budget is now normalised.
3. **Template strings shown as live labels** in the 3D view ("REPLAY of run {run_id} · {speed}x", "INJECTED:",
   "SYNTHETIC VOICE").
4. **Every QNX counter tile showed "—"**: the server wraps the status document, the UI read it unwrapped.
5. **"no brain stats" with a running neural policy**: nothing published WS `brain` frames, and the UI rejected
   brain-serve's histogram format (under/overflow bins).
6. **Neural brain crash loop** in `world_demo.sh` and `verify_world.py` (CPU venv, no torch).
7. 8-digit QNX pids pushed the role pill over the phase strip; at 1280 px the phase strip squeezed into the clocks;
   the in-view label stack covered the whole 3D view at 1280 px.

In the committed (last) session the dashboard's `slay -9` and `kill -9 primary` were refused with "conflict: busy:
another target action is in progress" because the preceding chaos_hog action took more than 8 s over ssh to the
stormed guest ("outcome unknown"); the session's 2 failovers came from other events in the session (cause not traced), not from the slay buttons.
Still visible in the committed captures: the 3D view is brighter than it should be; at 1280x800 the header icons
still overlap the link chip (`61_1280x800_after_css.png`); "TELEMETRY STALLED" shows for ~3 s when a replay starts
(`40_replay.png`); the policy selector still reads "expert (SCRIPTED)" while the neural model drives; several captures
show SENSOR_FAULT/RECOVERY because of the plant throughput problem in 2.2.

### 2.6 Native MuJoCo video of a real run

`render.native replay` of the live neural run `bb38` (EGL on GPU 1, 1920 frames, 64 s, every frame labelled REPLAY):
[`codelab/evidence/integrator/render_native_live_qnx_bb38/`](../../../codelab/evidence/integrator/render_native_live_qnx_bb38/)
(render metadata, two frames; the 7.5 MB mp4 stays in `host_sim/runs/`, sha256 in the README there).

## 3. Integration fixes (commits after the merges)

- `9d1a1c5`: fuzz harness bound to the real libcore ABI (`aegis_v2_check`); dashboard fuzz tests ported to ui-back's
  app; `aegis_core.py` loads the real library; protocol-sync test hard-fails when C headers are missing and no longer
  crashes on the `src/v2/` directory; scenario providers wrap the real `world.robot.Kin`; plantlog keys per
  render-native; scene/human tools use the real robot; third-party generator; regenerated `THIRD_PARTY.md`.
- `c5e444b`: evidence layout (contract 7.1): raw TLC logs restored from the stream worktree and checked by sha256;
  FAIL runs renamed `_FAILED`; `scripts/evidence_manifest.py check` passes on 16 manifests.
- `411b63c`, `a81308a`: v2 deploy (paths, stale v1 shm segment, pidin matching), verifier mapped to the contract
  invariant table and scheduled on sim time, `MARK` reaches slog2, single-thread BLAS in the 500 Hz loops, kinematics
  and human-sphere caching (bit-identical, tested).
- `c6395cb`: v1 controller reports ESTOP while latched before the first plant packet; the storm `pidin` sampler runs
  on the guest at priority 30r; `deploy_and_run.sh` stops the respawning N+1 pair with SIGSTOP before SIGKILL.
- This report's commit: plantd hot spots (nurse event-time memo; exact pruned separation search, checked against
  brute force on 480 samples with 0 mismatches); live target label passed to plantd; neural brain from the GPU venv;
  process-test HANDBACK check judged per packet sent (the harness sends 75-150 packets in 0.3 s depending on load; an
  instrumented run showed every packet answered); pytest exports `AEGIS_NET_LOCK_HELD` when an ancestor holds the
  lock (a moonshot test deadlocked 20 min on its own parent's lock); UI integration tests run against the in-tree
  render-3d module and a generated synthetic fixture instead of skipping; dashboard defects 1-7 above; native render
  uses brain-serve's policy label for neural runs.

## 4. Requests (`docs/mega/requests/*.md`)

Applied: fuzz R-1 (resolution recorded), render-native R1 (plantlog keys), scenarios/scene integrator items (options
before attach, real robot), harden's manifest/lint items, moonshot R4 (no `pkill -f`; lint enforces it), demo's
"Live, unedited" wording, ui-back/ui-front wiring found while capturing. Not applied: demo's `make demo-video` QNX
take (no QNX take recorded), contract amendments that need an owner decision (qnx-core R1-R3 on the golden vector and
Menagerie home pose, the inertial term in `e_tau`), and requests that need a person (publishing, upload).

## 5. What still fails or is unproven

1. Live v2 verification fails (2.2): plant throughput. I1/I2/I4 held in every live run, but the human-aware rows
   (I6/I13 behaviour), WATCHDOG on tamper and I8 do not.
2. The v2 shield lets a joint reach its mechanical stop through inertial coupling during rogue torque plus failover
   on the Linux mock (2.3, 3 of 4 runs). Safety-relevant.
3. `test_link_health` is intermittent; cause unknown.
4. No GPU-marked test run after the rig fix; no QNX demo video take.
5. Dashboard remaining defects listed in 2.5.
