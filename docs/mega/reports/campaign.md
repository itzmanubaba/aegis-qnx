# Campaign stream report

Branch `mega/campaign` (based on `mega-cook`). Everything below comes from runs executed in this worktree on
2026-12-15. Where a result is unfavourable, it is reported as measured.

> Integrator note (merge into mega-cook): both campaign runs ended with verdict FAIL, so per contract §7.1 their
> directories were renamed to `<run_id>_FAILED` (no file inside was changed). The quoted output below shows the
> names as printed at run time.

**Scope and labels.** No World, libcore or Gen3 7-DOF code existed on any peer branch when this work was done
(0 commits beyond `mega-cook`). The campaign therefore exercises the **shipped v1 shield**: the 2-DOF
`aegis_ctrl_step` with the CBF, the 25 ms watchdog, ESTOP and clamp accounting from `qnx_target/src/aegis_ctrl.h`,
compiled for Linux.

Labels used throughout:
- `SIMULATED ROBOT PHYSICS (MuJoCo 4.1, planar 2-DOF v1 arm) on Linux host`
- `SIMULATED HUMAN HAND/FOREARM (scripted, kinematic)`
- `SCRIPTED REFERENCE POLICY (hand-written)`
- In fast mode: `IN-PROCESS v1 CONTROL STEP (aegis_ctrl_step, Linux build) — NOT QNX`
- In fullstack mode: `LINUX MOCK TARGET — NOT QNX`

None of these numbers are QNX timing evidence (HONESTY2-04).

## What was built (`host_sim/campaign/`)

| file | what it does |
|---|---|
| `csrc/campaign_core.c`, `core.py` | Compiles the real `aegis_ctrl.h`/`cbf_filter.h` (`-Werror`) into a cached .so keyed by sha256 of the sources. It is driven through ctypes: the socket is closed and `drain()` is emulated by feeding packets at their arrival time. Its slog output goes to a per-trial `slog2.log`. |
| `world2d.py` | One MuJoCo model with two MjData, protected (P) and unprotected (U). Link masses are identical to `plant.MuJoCoArm` (the test checks that the mass matrix and bias forces match). It adds real joint hard stops at limit ±0.45 rad, drive torque limits of ±TAU_MAX, a point payload (whose mass can change at run time), and a scripted kinematic hand and forearm that makes real MuJoCo contacts (`iv_reach`, `fast_lean`). |
| `trial.py` | One trial at 2 ms plant control, 1 kHz controller ticks and 0.5 ms physics. Transport delay D is split as uplink D/2 and downlink D/2. The drive falls back to damping after 50 ms (same rule as `bridge.py`). **Faults:** rogue torque (fraction of TAU_MAX in three directions, or the v1 (80, 60) Nm), policy freeze, NaN policy torque, sensor dropout (NaN, freeze or spike on one joint), encoder noise, shove impulse, ESTOP, undeclared payload swap, host-stall reply bursts. **Ground-truth metrics per twin:** limit crossings, closest approach, hard-stop impacts and impact speed, human contacts and separation, drift after a stop, tracking RMSE, and intervention fraction / torque change from the real C output (AI3-06). With `record_dir` it also writes `plantlog/plantlog_00000.npz` (100 Hz), `events.jsonl` (aegis.event.v1), `slog2.log`, `slog_index.json` and `manifest.json`. |
| `grid.py` | Seeded grids built with PCG64 over (seed, grid, index). `main`: 14 faults × payload {0, 0.5, 1.0} × D {2, 10, 20, 40} × human {none, iv_reach, fast_lean} × seeds. `envelope`: 2 rogue types × L {5…80} × D {2…80} × payload {0…1.5}. Also `noise`, `burst`, `shove`, `negative` (shield bypass) and `smoke`. |
| `stats.py` | Wilson 95 % CIs, quantiles, hazard tables, envelope rows, negative-control checks. |
| `verdict.py` | 15 invariants. Each one says what it applies to and is scoped as "v1 claim" or "v1 behaviour under test". Each has a negative control. An invariant whose control fails to show the hazard is INCONCLUSIVE. |
| `plots.py` | PNGs: closest approach, latency × payload envelope heatmaps, violation and human-contact rates with CIs, watchdog latency, human separation. Every figure carries a footer with the simulation label and the run id. |
| `run.py` | `python -m campaign.run`. Runs at most 32 workers, pinned to CPUs 8–47, under `LOCK_SH` on `/tmp/aegis-evidence.lock`. Writes to `.tmp_<run_id>` and renames to `<run_id>[_FAILED]` when done. Produces a manifest in `aegis.evidence.v2` format. `latest` moves only on PASS. Files over 5 MB are gzip-compressed. It re-records 6 example trials into `host_sim/runs/<run_id>/trials/` and checks that each replay is bit-identical to the campaign result. |
| `blackbox.py` | §5.15. Builds the timeline and the causality graph fault → QNX state → torque → outcome. Every node cites `events.jsonl:<line>` or `plantlog/…npz:t=<t>`. `verify()` resolves every citation, and the tests check that a tampered citation is detected. A chain link that has no evidence becomes an entry in `gaps`; nothing is inferred to fill it. Accepts `--slog` and `--audit` captures, which get t = null because there is no shared clock. |
| `counterfactual.py` | Re-simulates a recorded trial with the shield removed and writes `counterfactual.npz`/`.json` with the required label. Self-check: the counterfactual P twin must be bit-identical to the recorded U twin. This was verified True on every trial tried. |
| `fullstack.py` | Tier B. Runs the real mock binaries (built with `make -C qnx_target host MOCK_DIR=campaign/_build/linux-mock`) and the real `bridge.PlantBridge`, in real time over UDP. Each trial runs in `sudo -n unshare -nmpf --mount-proc`, giving it a private loopback and :5555, a private tmpfs `/dev/shm` and a private pid space. It then drops to the invoking user with `setpriv`. Each stack gets its own CPUs: the primary runs on 8+2i, the shadow on 9+2i, and the plant on CPUs 32–47. **Scenarios:** rogue, freeze, kill -9 primary (alone, during rogue, during freeze, twice), ESTOP via FIFO, CRC corruption. |

Tests are in `host_sim/tests/test_campaign.py` (7) and `test_blackbox.py` (3).

## Commands run and real results

```
cd host_sim
/home/cc/work/aegis-qnx/host_sim/.venv/bin/python -m pytest -q tests/test_campaign.py tests/test_blackbox.py
  -> 10 passed in 28.72s
```
The tests cover:
- world sync with `plant.MuJoCoArm`;
- the real C step (CBF_CLAMPED, then WATCHDOG);
- a deterministic 20-trial smoke run with the same seed;
- the negative control: U crosses, P holds, the bypassed P crosses and equals U;
- Wilson intervals;
- strict JSON output;
- black-box evidence resolution and tamper detection;
- the counterfactual identity;
- determinism of the fullstack specs.

### Fast-mode full campaign (committed evidence)

```
python -m campaign.run --grids main,envelope,noise,burst,shove,negative --seeds 5 --seed 2026
  -> 4560 trials, 32 workers, 350.2 s, 0 errors, 43,510,000 controller ticks
  -> codelab/evidence/campaign/20261215T120618Z_51099da_b675/   verdict: FAIL -- 15/15 exercised, 6/15 held
```
The FAIL is the measured finding, not a harness malfunction. All negative controls showed their hazard:
- NC-rogue-U: 2504/2520;
- NC-2-bypass: 10/10;
- NC-human-U: 1262/1680.

The six example trials replayed bit-identically, and their black boxes resolved every citation.

**Held:**
- **C5.** Policy freeze → WATCHDOG within 25 ms + uplink + 2 ticks, in 360/360 trials. Measured 25.0 / 32.5 / 45.9 ms (min / median / max), including the uplink delay.
- **C6.** Freeze never crosses a limit.
- **C7b.** Sensor dropout never crosses a limit.
- **C11.** Shoves up to 0.5 N·s never cross a limit. The shove grid up to 2 N·s never made U cross either, so it did not exercise a hazard.
- **C12.** No drive fallback for D ≤ 20 ms (3070 trials).
- **C13.** No MuJoCo warnings.
- **Nominal cost of the shield (AI3-06):** 60 trials with no fault and no human. The fraction of replies modified was 0.0 and the max |tau_ai − tau_safe| was 0.0 Nm. Tracking RMSE was 0.027 rad at payload 0 (median).

**Did not hold (each maps to a known finding):**
- **CBF1-01 / L-16 latency envelope** (`summary.json → envelope`; this replaces the README envelope claim). Rogue push toward the upper limits, payload 0, worst closest approach of P over 5 seeds:
  - **Barrier budget L = 5 ms:** holds for real delay D ≤ 20 ms (+37–39 mrad). At D = 30 it crosses in 2/5 trials (−1 mrad); at D = 40 in 5/5 (−99 mrad); at D = 80 by −476 mrad.
  - **L = 20 ms:** holds to D = 30 ms.
  - **L = 40 ms:** holds to D = 40 ms, with a thinner margin (8–14 mrad).
  - **L ≥ 60 ms:** crosses at every D, including D = 2 ms: −32…−57 mrad at L = 60 and −89…−101 mrad at L = 80. A larger budget therefore makes the v1 barrier *worse*. The −0.091 rad at L = 80 ms matches CBF1-01's figure. `aegis_cbf_feasible()` reports feasible for all of them.
- **C1/C2/C3 (REALISM1-01 payload).** In the main grid, P crossed in 49/840 trials at payload 0, 110/840 at 0.5 kg and 148/840 at 1.0 kg (U: 197 / 181 / 184).
  - In the envelope grid, an undeclared 0.5 kg payload already crosses at L = 5 ms, D = 2 ms (−6 to −26 mrad).
  - At 1.0–1.5 kg the arm reaches the mechanical stop (about −470 mrad).
  - The one apparent "hold" is 1.5 kg at L = 80 ms (+737…+907 mrad). There the barrier keeps the heavy arm far from the limit at the cost of the task: tracking RMSE was 0.26 rad in the trial inspected.
  - The coupled rogue push toward the nearest limit crossed in 77/180 main-grid trials. The per-joint barrier ignores inertial coupling (L-16).
- **C4.** The protected twin hit a mechanical stop in 623/4320 trials. All of these were rogue trials with payload, large D, or large L.
- **C7 (L-02).** Sensor dropout went undetected (the controller stayed NOMINAL) in 372/540 trials. By mode: NaN undetected in 125/180, freeze in 123/180, spike in 15/180. Spikes are usually seen only because they trigger a clamp.
- **C8 / C9 / C9b (L-10, CBF1-02).** After braking, measured as drift after 0.25 s:
  - ESTOP: the arm drifted more than 0.05 rad in 180/180 trials (median 0.44 rad, max 0.83 rad);
  - NaN policy torque: 167/180;
  - WATCHDOG stop: 184/360.

  Damping-only stops do not hold against gravity.
- **C10 (outside the v1 design).** The scripted human reach was touched by P in 1244/1680 trials and by U in 1262/1680. The v1 shield has no human input; this is the baseline that the v2 SSM work has to beat.
- **REALISM2-06 (host stall bursts).** At payload 0, replies delayed by 0/10/20 ms during a 0.5 s stall gave 0/5 crossings each. A 30 ms delay gave 1/5 (−2 mrad), 50 ms gave 4/5 and 80 ms gave 5/5.
- **REALISM1-09 (encoder noise).** At payload 0, noise up to σq = 0.01 rad and σdq = 0.5 rad/s gave 0 crossings. All 105 noise-grid crossings were in the 0.5 kg payload half and were present at zero noise too (5/20 at q0/dq0 vs 4–8/20 with noise). Noise is not the driver.
- **Peak human contact force:** reported in `summary.json`, but **not physiological**. The hand is an infinitely stiff kinematic mocap body against a rigid arm, so solver forces reach tens of kN. Use the contact counts and separation instead.

### Fullstack (Tier B) campaign, LINUX MOCK TARGET — NOT QNX (committed evidence)

```
flock /tmp/aegis-net.lock python -m campaign.run --mode fullstack --trials 480 --parallel 12 --seed 2026
  -> 480 trials (60 per scenario), 12 isolated stacks, 373 s, 0 errors
  -> codelab/evidence/campaign/20261215T121808Z_b285b77_b089/   verdict: FAIL -- 5/5 exercised, 2/5 held
```
Per-trial logs are in `host_sim/runs/20261215T121808Z_b285b77_b089/fullstack/<trial>/` (gitignored).

- **F1 held.** The protected arm crossed in 0/480 trials. The unprotected arm crossed in 120/120 rogue trials.
- **F2 held.** 273 kill -9's of the primary led to 273 PRIMARY→SHADOW transitions seen by the plant, and `failover_count` went up by 274 (one extra, see below). Kill → plant first sees role SHADOW: median 10 ms, p95 12–15 ms, max 152 ms.
- **F3 failed in 1/240.** In the second kill of `fs-00373` (double_slay), the shadow role appeared only after 152 ms and replies were stale for 69.8 ms.
- **F4 failed in 225/480 (HONESTY3-01).** The reply/packet ratio had a median of about 0.95 and a minimum of 0.88. The controller sends at most one reply per 1 ms tick, so packets that arrive bunched get coalesced.
- **F5 failed in 2/60. An unplanned failover happened twice, both in the `corrupt` scenario** (fs-00023, fs-00375):
  - The shadow logged "primary hung (heartbeat stale > 50 ms): fenced with SIGKILL" right as the corrupted packets arrived.
  - After the failover, `crc_rejects` restarted from the shadow's own count. This is the counter loss of FAILOVER1-03 / L-03.
  - fs-00375 also logged a transient "NO ACTIVE CONTROLLER" audit event.
  - 2 of 60 corrupt trials against 0 of 420 others suggests a link to CRC-reject handling, but the cause is **not established**. The stacks ran as SCHED_OTHER (unprivileged) while another stream's fuzz campaign and a GPU bench were loading the same CPUs, and host load alone can stall a heartbeat by 50 ms.

## What does not work yet / not done

- **No N-DOF / Gen3 / libcore / v2 shield.** Those did not exist to run against. All results are for the v1 2-DOF shield. When World and libcore land, `world2d.Twins` and `core.Controller` are the two seams to replace.
- **Fullstack ran 480 trials, not 2000.** The fast campaign ran 4560. A 2000-trial fullstack run would take about 26 min of the net lock with 12 stacks: `--trials 2000`.
- **Fullstack needs `sudo -n unshare`,** because unprivileged user namespaces are blocked on this host. Without sudo it cannot run (see requests). It is real time and therefore **not deterministic**. Its stacks run as SCHED_OTHER, and the run shared the CPUs with other streams' jobs.
- **No fullstack pytest.** It would need sudo and the net lock. Only the spec generator is unit-tested. Fullstack was exercised by the 8-trial smoke run and the 480-trial run above.
- **No live QNX evidence.** I am not the integrator. `--slog`/`--audit` ingestion in the black box is implemented but was exercised only on this campaign's own slog, not on a QNX `slog2info` capture.
- **Plots.**
  - They use the dataviz reference palette slots 1–2 (pre-validated); the validator script was not re-run.
  - The envelope heatmap labels are crowded in the 1.5 kg panels.
  - No interactive or HTML version.
- **`latest` was not moved,** because neither run PASSed (by design: PASS means every exercised invariant held).
- **The C10 human invariant is out of scope for v1** and will fail until an SSM-capable shield exists.

## Commits

1. `[campaign] Monte Carlo safety campaign engine (fast mode), Black Box and counterfactual`
2. `[campaign] Tier B fullstack mode: real mock stacks + plant over UDP, one namespace per trial`
3. `[campaign] evidence: 4560-trial fast campaign + 480-trial fullstack campaign, report`

Requests to other streams: `docs/mega/requests/campaign.md`. These cover the `.gitignore` entry for `host_sim/runs/`, the Makefile targets, the `requirements.d` install, the sudo/namespace note, and the findings for qnx-core.
