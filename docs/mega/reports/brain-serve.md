# brain-serve report

Branch `mega/brain-serve` (from `mega-cook` 99b41b9). Commits: 55d5f01, c9354eb, plus the commit that adds this
report and the evidence. Nothing outside the files I own was edited. Changes needed elsewhere are in
`docs/mega/requests/brain-serve.md`.

**Up front:** `world.robot`, `brain.train` and proto v2 do not exist on any branch yet. Every process test and the
bench therefore run against **TEST DOUBLEs** (contract §10.3), defined in `host_sim/tests/test_brain_serve_rig.py`:
- a planar 2-link point-mass arm standing in for `world.robot`;
- an MLP builder standing in for `brain.train.arch`;
- a **randomly initialised, untrained** MLP `mlp:20-256-256-2` as the "neural" model.

So the GPU numbers measure the serving path (process, UDP, CUDA graphs, signing). They say nothing about policy
quality, and they come from a 2-joint obs (obs_dim 20), not the gen3 7-joint one (obs_dim 40). QNX was not touched,
because I am not the integrator.

## What was built (`host_sim/brain/serve/`)

| file | what |
|---|---|
| `wire.py` | Contract-exact v2 OBS, 112 B policy record (P: k2, U: k6) and POLICY_REPLY (outer k6). HMAC-SHA256/16, `load_keys` (0600 and 32 B enforced), key fingerprints, `model_hash32`. Matches the §3.10 golden vectors byte for byte. |
| `supervisor.py` | §5.8 CLI: `--model --device --ports --key-dir --run-dir --standby`, plus `--robot --models-dir --cpus --no-graphs`. Runs 2 workers (active and hot standby). Detects death through `pidfd` and promotes the standby. Respawns with backoff. Ops on the `brain.ctl` unix socket (0600): stats/status/inject/set_active/stop. Writes `brain_events.jsonl` (aegis.event.v1), `brain_ports.json` and `brain_stats.json` (1 Hz). Supervisor-level faults act on real processes: `policy_freeze` = SIGSTOP/SIGCONT, `policy_kill` = SIGKILL, `gpu_contention` = N separate sgemm hog processes killed by pid. Switch timing is measured with monotonic_ns: death detected → promote sent → new active's first reply `sendto`, plus kill → first reply when the supervisor did the kill. |
| `worker.py` | Steps: PDEATHSIG, CPU pinning, keys (obs, policy, policy_u only), model load, 50 warm-up runs, golden self-test (exit 72 on failure), then a non-blocking UDP loop. Verifies OBS (k5 MAC, header, padding, replay per session/twin). Serves P and U in one batch. Per-session `policy_seq`. WARMING on the first 20 records of every new `policy_session`. VALID / OOD / SCRIPTED / FAULT_INJECTION_ACTIVE flags. Only the active worker replies; the standby runs silent inference. Worker-level faults: `rogue_torque` (toward_limit, into_patient = Jᵀ·probe +Z, toward_face = Jᵀ·unit vector to the head), `policy_nan`, `weight_corrupt` (nan/bitflip, sha before/after), `adv_obs` (FGSM in normalised space), `cuda_crash` (device-side OOB index, exit 70). Exits 70 on a CUDA error and 71 on any other inference exception. No fallback torque anywhere. |
| `models.py` | `expert` = joint-space computed torque on `Kin` (Kp 100, Kd 20, design values), labelled SCRIPTED. `NeuralModel` follows §5.9: registry sha256 check, `weights_only=True`, normalisation, tanh and act_scale on the device, gravity from Kin, CUDA graphs for batch sizes 1 and 2 with pinned buffers. No `torch.compile`, no bf16. OOD = RMS of z. |
| `plugins.py` | `moonshot:<name>` loader (`moonshot.<name>.model.Policy`). |
| `client.py` | `BrainClient` for plantd. Refuses `policy.key`. Verifies the outer k6, and the inner k6 on U records. Checks plant_session, njoints and replay, and drops stale obs_seq. Bounded non-blocking `poll`. `fresh(twin, deadline_s)` counts deadline misses. RTT histogram per twin uses the **kernel RX timestamp (SO_TIMESTAMPNS)**, so a late poll does not inflate it. |
| `hist.py` | Log-spaced histogram (10 µs to 1 s, 8 per decade) plus an exact 20 000-sample window. Nearest-rank p50/p99, max, over_2ms, over_25ms. |
| `faults.py` | §1.5 catalogue. Out-of-range values give `422`; they are never clamped. |
| `gpu_hog.py`, `chromium_load.py` | Real GPU load generators. `chromium_load.py` runs headless Chromium with ANGLE/Vulkan and a WebGL2 1080p fragment-shader loop, and reports the real renderer string and fps. |
| `bench.py` | Measurement campaign. Writes `codelab/evidence/brain-serve/<run_id>/{bench.json,manifest.json}` (aegis.evidence.v2), creating it atomically (`.tmp_` then rename) and moving `latest` only on PASS. |
| `ctl.py` | `python -m brain.serve.ctl RUN_DIR stats\|inject NAME JSON\|set_active\|stop`. |

## Exact commands and real results

### Wire and histogram units (main venv)
`cd host_sim && .venv/bin/python -m pytest -q tests/test_brain_serve_wire.py tests/test_brain_serve_hist.py` → **13 passed**.
This covers the §3.10 golden vectors for OBS, POLICY_REPLY and RECORD_P/U, and a NaN tau that is signed, not masked.

### CPU acceptance, real processes (main venv, no torch)
`cd host_sim && flock /tmp/aegis-net.lock ../host_sim/.venv/bin/python -m pytest -q -x tests/test_brain_serve_cpu.py -s` → **19 passed in 13.5 s**.

What the tests assert:
- **OBS → record:** the k2 MAC (P) and k6 MAC (U) are valid.
- **Sequencing:** `policy_seq` is strictly increasing and starts at 1. WARMING is set on exactly the first 20 records. SCRIPTED and VALID are set.
- **Expert law:** served tau equals the computed-torque law recomputed from Kin (atol 1e-4).
- **Freeze:** `policy_freeze` 0.5 s puts the worker in `/proc` state `T`, and the client sees a record gap of **0.500 s** followed by the same session.
- **NaN:** `policy_nan` gives non-finite tau in records whose MACs still validate, with the FAULT flag set.
- **Rogue torque:** toward_limit gives ±frac·tau_max. into_patient and toward_face saturate.
- **Bad input:** 9 bad injections are rejected. Forged OBS (wrong k5) and short datagrams are rejected and counted by both workers. A forged reply is rejected by the client (`mac`). Replayed OBS are not answered.
- **Kill -9 (one run):** the standby is promoted with `promote_ms 0.86`, `first_reply_ms 1.39` and `kill_to_first_reply_ms 19.5`. The new session is not WARMING. The killed slot respawns.
- **Standby off:** cold respawn measured at `first_reply_ms 258`.

Expert inference on the test double: p50 109 µs, p99 226 µs, max 303 µs (n = 257). Client RTT p50 445 µs, p99 627 µs.

### GPU path (scratch GPU venv, torch 2.14.1+cu126, Tesla P100 sm_60)
`flock /tmp/aegis-net.lock $GPU_PY -m pytest -q -x tests/test_brain_serve_gpu.py -s` → **6 passed in 34.6 s**.

What the tests assert:
- **Device:** capability (6,0) is verified, and a real matmul matches the CPU result. Both workers report `uses_cuda_graphs`.
- **Latency over 5 s:** infer p50 309 µs, p99 565 µs, max 2117 µs (n 573). e2e p50 575 µs, p99 1263 µs.
- **adv_obs** eps 0.2: mean OOD score 0.273 → 0.399.
- **gpu_contention**, 4 hogs for 6 s: infer during p50 5.3 ms, p99 9.9 ms, max 11.7 ms, with 669 of 1153 samples over 2 ms. Hogs were killed at the deadline.
- **weight_corrupt nan:** sha256 changes, and NaN tau goes out in validly signed VALID+FAULT records.
- **cuda_crash:** the worker exits 70, the standby is promoted (`first_reply_ms 9.7`), and the new session's tau is finite.

**Latency method** (also stored in every stats response):
- `infer_us` is `perf_counter_ns` around act+ood in the worker. That covers the pinned H2D copy, the CUDA-graph replay, a **blocking D2H copy (sync point)** and the CPU gravity term.
- `e2e_us` runs from datagram receive to `sendto` returning.
- Percentiles are nearest-rank.

### Measurement campaign → committed evidence
```
BRAIN_SERVE_BENCH_OUT=<wt>/codelab/evidence/brain-serve BRAIN_SERVE_CHROMIUM_PYTHON=host_sim/.venv/bin/python \
flock -s /tmp/aegis-evidence.lock flock /tmp/aegis-net.lock $GPU_PY -m pytest -q -x tests/test_brain_serve_bench.py -s
```
→ PASS, `codelab/evidence/brain-serve/20261215T120313Z_c9354eb_7b1a/` (git clean at c9354eb). Each row is 10 s at
100 Hz with P and U, unless stated otherwise.

| row | infer p50 / p99 / max (µs) |
|---|---|
| cpu expert | 229 / 249 / 337 |
| gpu neural, CUDA graphs, CPUs 4,6 (node 0) | 460 / **3071** / **38726** (1 sample > 25 ms, 11 > 2 ms) |
| gpu neural, eager (no graphs), node 0 | 1154 / 1984 / 5289 |
| gpu neural, CUDA graphs, CPUs 5,7 (node 1) | 375 / 687 / 1801 |
| gpu neural, CUDA graphs, 500 Hz | 395 / 886 / 2728 |
| cpu neural (same weights) | 540 / 930 / 1116 |
| gpu_contention procs=1 (during) | 1427 / 3469 / 9094 |
| gpu_contention procs=4 | 7269 / 10116 / 10632 |
| gpu_contention procs=8 | 2727 / **19056 / 119094** (3 samples > 25 ms; client record gap 120 ms) |
| headless Chromium WebGL2 1080p, ANGLE Vulkan on a P100, 59.9 fps | 390 / **3380** / 5431 |

**Switch timings** (ms; promote / first reply after death detection / kill → first reply):
- **Hot standby, CPU expert, 5 kills:** first_reply_ms min 2.27, median 6.11, max 9.22. kill → first reply 12.9 to 20.7 ms.
- **Hot standby, GPU neural, 5 kills:** first_reply_ms median 6.43, max 9.02. kill → first reply 70 to 110 ms.
- **Cold respawn (standby off), CPU expert, 2 kills:** first_reply_ms 472 and 918.
- **Worker ready time** (spawn → READY, including warm-up and self-test): CUDA about 2.5 to 5.8 s, CPU about 0.25 s.

### Findings addressed (from my files)
- **AI1-01 (host):** each record carries the policy session, seq, obs_seq, t_obs and infer_us, and is signed by the policy process. Liveness is a property of the policy process.
- **AI1-02 / AI3-07:** separate process; `CUDA_VISIBLE_DEVICES` is pinned to the GPU-0 UUID; graphs and buffers are preallocated at start.
- **AI1-05:** NaN is never masked.
- **AI1-09 / AI3-02:** cold start is measured (above), and the hot standby hides it.
- **AI2-03, AI2-04, AI2-05:** WARMING, OOD and FAULT flags; faults act on real processes.
- **AI2-07:** NUMA pinning is measured (below).
- **AI3-04:** 100 Hz OBS; P and U are batched into one forward pass.

## Honest caveats and what does not work yet

1. **Contaminated GPU measurements.** A concurrent process from another stream was on GPU 0 during the campaign:
   `brain.train.run`, pid 143790, holding 7.5 GB (`gpu_util_at_start` in bench.json). Host load average was 35.8.
   All GPU rows ran next to it. The CUDA-graphs/node-0 row's p99 of 3.1 ms and max of 38.7 ms are most likely
   interference from that process, but that is not proven: the same configuration measured p99 816 µs in the quick
   run and p99 565 µs in the GPU test. **NUMA:** in this run node 1 beat node 0. The noise means this is **no
   evidence for or against node-0 pinning.** The campaign needs a rerun on an idle GPU 0.
2. **GPU swap ruling (§12).** p99 was **3.38 ms (> 2 ms)** while headless Chromium rendered. Per the contract I am
   reporting it. The renderer string says "Tesla P100", but I **did not verify which of the two P100s** Chromium used,
   and the run carries the caveat in item 1.
3. **gpu_contention produces genuine stalls.** With 8 hogs, inference reached 119 ms max and the client saw a
   120 ms record gap. That is long enough to trip the 25 ms watchdog. 4 hogs raised p50 from about 0.4 ms to 7 ms.
4. **The bench's `policy_freeze` row is not a valid gap measurement.** Its fault window shows n = 0 inferences
   during the 303 ms SIGSTOP. That is correct, but the bench's own OBS stream was apparently not running during
   the freeze (max gap 54.6 ms). Use the pytest result instead (0.500 s gap for a 0.5 s freeze). The client
   `rx` was 1142 against `tx` 1200 in that row; the cause is not established.
5. **Steady 55 to 65 ms record gaps in the bench client at 100 Hz.** These appear in every bench row, even with no
   fault. They were not present in the pytest runs, where the client RTT max was 0.8 ms. They are probably caused
   by the bench driver process under host load (its sleep loop and the ctl calls). **Not investigated.** As a
   result, "client gap" values in the kill rows overstate the switch gap. The supervisor-measured first_reply_ms
   is the authoritative number.
6. **GPU kill → first reply is 70 to 110 ms**, against 13 to 21 ms for the CPU expert. The time from death
   detection to the first reply is still under 10 ms. The extra time is in kill → pidfd detection, i.e. the kernel
   tearing down the CUDA context of the killed process. This is measured, not tuned.
7. **Hog log reports.** `hog_reports` in the `gpu_contention` fault_end events is empty in the campaign. The bench
   stops each supervisor at 12 s, before `stop_hogs` (fault seconds + 5 s) runs. The in-fault latency is captured
   regardless.
8. **Not done:**
   - persistence-mode on/off comparison (needs sudo; it is Disabled on both GPUs);
   - a cold-import time breakdown;
   - QNX end-to-end;
   - plantd integration (that is scenarios' side, see requests).
   The expert law and the head default are mine and may need reconciling with brain-train and robot.
9. **Markers.** `gpu` and `slow` are not registered (unknown-mark warnings) until harden's conftest registers them.
