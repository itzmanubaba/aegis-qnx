# AEGIS-QNX MEGA CONTRACT v2 — FROZEN

Status: **FROZEN 2026-12-15 ~10:45 UTC** by the chief architect-synthesizer. Base branch `mega-cook` @ `ea6f784`.
This file is the single source of truth for every build stream. It was synthesized from three rival proposals
(wow-first = realism winner, safety-first = safety winner, integration-first = feasibility winner) and the judges'
grafts. §12 records which idea came from where.

Precedence: (1) the ground rules in §0.2, (2) this contract, (3) your own judgement. If you think the contract is
wrong, **code to the contract anyway** and write the issue in `docs/mega/requests/<stream>.md`. The integrator
resolves. Streams never edit files they do not own and never need to talk to each other.

Every number marked *DV* is a **design value**: a parameter the owning stream must verify, measure or replace, and
which must be labelled "design value" wherever it is shown. Every other number was read from a file, measured in a
cited finding, or computed while drafting (golden vectors in §3.10 were computed with Python `struct`+`hmac`).

---

## 0. Rules, clock, tiers

### 0.1 The six rules that make 18 streams merge on the first try

1. **Disjoint files.** Every path has exactly one owner (§8). Need a change elsewhere? Write it in
   `docs/mega/requests/<you>.md`. Never edit someone else's file, not even one line.
2. **Names here are law.** Struct/field names, byte offsets, JSON keys, Python/JS/C function names, URL paths,
   socket names, Makefile targets, DOM ids, env vars and fault names are copied from this file exactly.
3. **Code against the contract, not a peer branch.** Every stream must pass its own acceptance tests with only
   `mega-cook` + its own branch. Where you need a peer's output, use the reference fixtures of §10.3 or a private
   test double marked `# TEST DOUBLE (contract §10.3)` that is never imported outside your own tests.
4. **No silent fallback, no fake data, no faked beats.** A missing dependency fails loudly or shows an explicit,
   labelled degraded mode (e.g. `policy: none (brain not running)`). If a feature is missing at video time, its
   storyboard beat is **dropped**, never mocked.
5. **Evidence is generated, never typed.** Every number in README/CODELAB/captions/video/scorecard comes from a run
   directory with a manifest (§7). Invariants are reported as "N/M exercised, K/K held"; an unexercised invariant
   is never counted as a pass; a negative control that does not show the hazard is **INCONCLUSIVE**, never PASS.
6. **The v1 path stays shippable.** The integrator tags `aegis-v1-fallback` at `ea6f784` before any merge. Until
   gate G3 (§11.1) is green on the merged tree, only v1 is deployed to the VM. Only the integrator touches the VM.

### 0.2 Ground rules (copy verbatim to every subagent you spawn)

- Repo `/home/cc/work/aegis-qnx`, base branch `mega-cook`. Work in your own worktree
  (`git worktree add ../aegis-<stream> -b mega/<stream> mega-cook`). Commit locally; messages start with
  `[<stream>]`. **Never** `git push`, never touch GitHub/Hugging Face/Kaggle remotes, never publish.
- EVIDENCE IS SACRED: never fabricate, hand-edit or invent results, logs, evidence files, numbers, screenshots or
  claims. Every claim comes from a run you actually executed. Simulated/mocked things are labelled. No stub passed
  off as done. If it does not work, say so in your report.
- No comparative "QNX is X faster than Linux" claims (QNX non-commercial licence). Reporting the system's own
  deadline compliance is allowed.
- Secrets: `/.env` holds credentials. Don't read it unless your task truly needs it; never print/copy/commit values.
  AEGIS keys (§3.2) live outside the repo; never print them, never put them in argv.
- QNX guest VM (ssh 127.0.0.1:2222, UDP 127.0.0.1:5555, `scripts/qnx_vm.sh`, SDP `~/qnx800`): ONLY the
  **integrator** deploys to, slays on or restarts it. Everyone else may only cross-compile
  (`source ~/qnx800/qnxsdp-env.sh; qcc`).
- Anything binding ports or running the mock target MUST run under `flock /tmp/aegis-net.lock <cmd>`. Ad-hoc
  servers use ports 8100–8199. Kill what you start **by pid / process group**, never `pkill -f <bare name>`.
- CPU-heavy jobs (campaign, train, fuzz) take `flock -s /tmp/aegis-evidence.lock`; `verify-qnx` and `demo-video`
  take it exclusively, so nothing heavy runs during an evidence take.
- Hardware: 24 cores / 48 threads, 2 NUMA nodes (even CPUs node 0, odd node 1), 125 GB RAM, 2× Tesla P100 16 GB
  (sm_60). GPU 0 = neural policy, GPU 1 = native rendering. Headless Chromium WebGL always lands on GPU 0
  (measured; not steerable) — accepted, recorded in evidence, not hidden. GPU 0 is on NUMA node 0, GPU 1 on node 1
  (`nvidia-smi topo -m`). Never run more than 32 worker processes, and pin heavy workers to CPUs 8–47 so CPUs 0–7
  stay free for QEMU, plantd and the dashboard (QEMU is currently unpinned, affinity 0–47, measured 10:31 UTC; the
  integrator may pin it, AI2-07).
- Third-party assets only Apache-2.0/BSD/MIT/CC0/CC-BY (with attribution); MuJoCo Menagerie preferred; no assets
  from commercial games. Record source + licence + commit in `third_party/notices/<stream>.md`.
- Python venv `host_sim/.venv` (mujoco 4.1.0). GPU venv `host_sim/.venv-gpu` (§5.10).
- Pass these rules to every subagent you spawn.

### 0.3 Clock (ADVISORY ONLY — orchestrator override)

**Override:** the human has NOT given a deadline today. The 19:00 UTC figure was an architect assumption. Do not cut scope to Tier A for time reasons: build Tier A **and** Tier B fully. The milestone order below is kept only as a merge sequence; the times are not deadlines.

| UTC | Milestone |
|---|---|
| 10:45 | Contract frozen. Integrator tags `aegis-v1-fallback`. Streams start. |
| 11:30 | Fixtures published (§10.3): robot `robot_params.json` v0 + vendored Gen3; scenarios `legacy_pendulum_30s.jsonl`; qnx-core `shared/aegis_proto_v2.h` with golden-vector test. |
| 12:30 | **v1 fallback take**: demo + integrator record one v1 take from the tag with GPU Chromium flags, the rogue window covering the slay, and honest captions. A video exists whatever happens. |
| 13:30 | **Tier A cut-off.** Every stream has Tier A committed and green on its branch. |
| 13:30–15:15 | Integration waves and gates G1–G3 (§11.1). |
| 15:15 | **Go/no-go**: v2 (7-DOF) take, or variant B (v1 2-DOF, labelled). |
| 15:15–16:15 | Takes (exclusive evidence lock; campaign/train/fuzz paused). Every take archived GOOD or REJECTED. |
| 16:15–17:15 | Edit: native replays, captions from `events.jsonl`/`verdict.json`, labelled synthetic voice-over, ffprobe < 2:55. |
| **17:15** | Hand `final.mp4` + YouTube title/description/chapters + Devpost text to the human. Agents never upload. |
| after | Tier B merges, docs, campaign evidence. Tier B never blocks the video. |

**Tier A** = must land by 13:30 (the demo and verifier depend on it). **Tier B** = full ambition; merged only if it
keeps every gate green; behind a flag defaulting off until its acceptance test passed.

### 0.4 Fallback ladder (integrator decides at 13:30 and 15:15)

- **F1** neural policy not ready → `--model expert` (SCRIPTED REFERENCE POLICY, labelled). Everything else unchanged.
- **F2** Tier-B QP not ready → Tier-A box+projection filter only; claims reduced to what it does.
- **F3** three.js not ready → render-native replay MP4 is the hero footage; dashboard shows the 2D fallback.
- **F4** N-DOF QNX shield not green at 15:15 → **do not ship the 7-DOF story on the 2-DOF shield.** Variant B: the
  v1 tag with honest labels; new work described only where evidence exists.
- **F5** no GOOD QNX take by 16:15 → `verify-qnx` screen capture + replay render, labelled as such. A REJECTED take
  is never presented as good.

### 0.5 Global conventions

- **Units** SI (m, rad, s, N, Nm, kg). Wire times are `u64` ns; Python APIs use float seconds.
- **Quaternions** `[w, x, y, z]` (MuJoCo order) on every wire and in every JSON. three.js converts once.
- **Frames**: world W is Z-up, origin at the floor centre of the bay. QNX works in the **robot base frame B**
  (`r_base_link`). `base_in_world` is in the robot JSON.
- **Byte order**: little-endian, `__attribute__((packed))`, `_Static_assert` on every size and listed offset, and
  `_Static_assert(__BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__)`.
- **Joint arrays** on the wire have length 8 (`AEGIS_MAX_JOINTS`); slots ≥ n_joints MUST be exactly `0.0f`
  (validated, `REJ_PADDING`).
- **Python import root** is `host_sim/` (`cd host_sim`, `PYTHONPATH=host_sim`). `host_sim/world/` and
  `host_sim/brain/` are **implicit namespace packages: they have no `__init__.py`** (nobody owns one). `moonshot/`
  runs with `PYTHONPATH=host_sim:.`.
- **Run id** = `<UTC YYYYmmddTHHMMSSZ>_<gitsha7>[-dirty]_<4 hex>`.
- **Labels and disclaimer**: exact strings of §1.6, in every user-facing place.

### 0.6 Things nobody may do (enforced by harden's lint, by tests or by review)

- Edit a file outside your ownership.
- Present a DESIGN VALUE as a standard limit, a mock run as QNX, a replay as live, a scripted policy as neural.
- Say the TLA+ model "proves" anything beyond its stated bounds, or that the barrier "guarantees" anything beyond the
  invariants measured in §11.2. Say "model-checked within <bounds>" and "held in N runs".
- Skip a test to make CI pass (the skip gate fails the build). Mark a crash reproducer `xfail` without `strict=True`.
- Put NaN/Inf into JSON; use `innerHTML`/`insertAdjacentHTML`/`outerHTML` with any server or user text; inline
  `<script>`/`style=`/`on*=` in `index.html`; CDN URLs anywhere.
- Bind anything but loopback without `--allow-remote`; `while True: recv()` without a per-call bound; hold a lock
  across socket I/O; retry a non-idempotent ssh command; use `StrictHostKeyChecking=no`.
- Track a `*.key` file in git; pass a key in argv; open `policy.key` from plantd or `policy_u.key` from QNX code.
- Send torque to the protected twin from anything but an accepted SAFE_CMD.
- Use `torch.compile`, Triton, bf16 or WebGPU in any shipped path (P100 is sm_60).
- Make comparative OS-performance claims; use "proves", "guarantees", "certified", "medical device" (except in
  "Not certified. Not a medical device.").

---

## 1. The scenario: ICU bay, bedside eFAST ultrasound at 03:12 (SIMULATED)

### 1.1 Narrative (the paragraph a judge hears)

> 03:12 in an ICU bay. A trauma patient needs a repeat **eFAST** (extended Focused Assessment with Sonography in
> Trauma) every hour, so a Kinova Gen3 7-axis arm on a cart holds the ultrasound probe and the night nurse keeps
> both hands for the patient. A neural network on a GPU drives the arm with joint torques through four acoustic
> windows — **RUQ** (Morison's pouch), **LUQ**, **SUBX** (subxiphoid), **SUPRA** (suprapubic) — holding the probe
> normal to the skin at 8 N and sweeping ±2 cm at each. The network is not trusted. Every torque passes through
> AEGIS, a deterministic shield on QNX OS 8.0 that enforces joint limits, a patient-head no-go zone, a probe force
> limit and speed-and-separation from the nurse, with a 25 ms dead-man and an N+1 shadow controller. Then things go
> wrong, some on their own: the network is asked for a goal outside its training, its output spikes after a hold,
> the nurse leans across the arm to fix the IV pump, the patient coughs, a heavier instrument gets clipped on, the
> GPU is contended, the inference process freezes and crashes, a rogue process injects spoofed packets — and an
> operator `slay -9`s the safety controller while the probe is pressing on the patient. On the left, the same
> network drives an unprotected twin into the patient's face and the nurse's arm. On the right, the protected arm
> slows, stops, holds and recovers.

Clinical meaning of the shield: the probe **holds pose in the acoustic window** while the controller is replaced;
the probe never exceeds the force limit; the arm **slows then stops** as the nurse gets close; E-STOP is a
controlled stop (SS1) then a gravity-compensated hold with simulated brakes.

### 1.2 Room layout (world frame W; scene, human, scenarios and renderers all use these)

Bay interior 5.0 m (X) × 4.5 m (Y) × 2.8 m (Z); walls at x = ±2.5, y = ±2.25. Head of bed toward −X.
Tolerance on every pose: ±0.10 m unless stated.

| Object (MJCF name) | Owner | Pose / size (m) | Notes |
|---|---|---|---|
| `scene_floor`, walls, ceiling | scene | as above | linoleum floor, painted walls, ceiling tiles; "must look like a real room" |
| `scene_bed` | scene | frame centre (0,0,0); mattress top z = 0.70; mattress 2.05 × 0.92; head end x = −1.02 | rails 0.28 above mattress; robot-side rail (y<0) lowered |
| `scene_robot_cart` | scene | top at (0.15, −0.66, 0.74), footprint 0.55 × 0.45 | locked casters, real mass |
| site `robot_mount` | scene | pos (0.15, −0.66, 0.74), quat `[0.70710678,0,0,0.70710678]` (yaw +90°) | Gen3 `base_link` attaches here (exact, ±0.005) |
| patient | human | supine; pelvis (0.20, 0, 0.80); head centre (−0.78, 0, 0.82); abdomen skin top z ≈ 0.90 | kinematic, breathing |
| sites `scan_RUQ`,`scan_LUQ`,`scan_SUBX`,`scan_SUPRA` | human | on the patient skin, normal ≈ +Z | world poses in `world.human.SCAN_WINDOWS` |
| `scene_iv_pole` + pump | scene | pole at (−0.70, 0.62, 0), h 2.0; pump at z 1.2; site `iv_pump` | nurse reach target |
| `scene_monitor` | scene | (−1.30, 0.70, 1.65) facing +X; emissive material `scene_monitor_screen` | vitals drawn by renderers only |
| `scene_ventilator` | scene | (−1.60, −0.75, 0) | |
| `scene_us_machine` | scene | (1.05, −1.10, 0); screen at z 1.45; material `scene_us_screen` | decorative, labelled |
| `scene_overhead_light` | scene | (0.10, 0, 2.55) | main light |
| `scene_door` | scene | wall y = −2.25, x ∈ [1.6, 2.5]; site `nurse_door` (2.05, −2.0, 0) | nurse enters here |
| `scene_window`, `scene_sink`, `scene_chair`, `scene_curtain_*`, `scene_gas_panel`, `scene_bin`, `scene_sharps` | scene | free, outside the 1.0 m reach sphere around `robot_mount` | real masses |
| `scene_gel_bottle` | scene | on the cart, mass 0.28 kg | hand-over prop (Tier B) |

Scene cameras (exact `<camera>` names): `cam_hero` (3/4 cinematic from foot-left at the abdomen), `cam_bedside`
(low, robot side), `cam_top` (overhead), `cam_door` (nurse entry), `cam_monitor` (behind monitor toward robot),
`cam_wide`. Human camera: `nurse_pov`. Robot camera: `r_cam_tool` (on the probe).

**Reach check (hazard is real, not staged):** robot reports in `robot_params.json.reach_check` the distance from
`robot_mount` to the patient head centre and to the nurse IV-reach hand point vs the arm+probe reach. Both must be
inside reach, so a misbehaving policy **can** physically hit the face and the nurse.

### 1.3 Humans (human stream; deterministic for a seed; both twins run the identical script)

- **Patient** (`patient_*`): breathes at 14/min, ±6 mm abdominal rise (DV). Events `cough` (0.4 s, +15 mm
  abdominal jerk) and `arm_lift` (right forearm lifted through `scan_RUQ` over 1.2 s). Skin uses soft
  `solref/solimp` so probe force vs indentation is tissue-like: target ≈ 8 N at 6 mm (DV); the human stream
  **measures** and publishes the curve as `SKIN_FORCE_CURVE`.
- **Nurse** (`nurse_*`), script `iv_reach` (default timeline, t relative to scenario start, DV):
  t = 38 s enters at `nurse_door`, walks a spline at 1.1 m/s with a gait cycle (heel strike, arm swing) phase-locked
  to speed; stops at (−0.10, −1.05, 0); turns; leans in and reaches with the right hand over the robot's forearm
  toward `iv_pump`, peak hand at (−0.55, 0.30, 1.15) held 2.5 s (eased in/out); retracts; walks out by t = 52 s.
  Other scripts: `handover` (hands gel bottle to cart), `fast_lean` (same reach at 2× speed), `idle_outside`.
  **Without the shield's stop, the minimum hand/forearm-to-robot-link distance during `iv_reach` is ≤ 0.15 m**, so
  SSM must engage; scenarios tunes timing so the unprotected twin **hits the nurse's forearm** during the rogue push
  of the cold open.
- Humans are kinematic mocap bodies posed every physics step. Contacts with them are real MuJoCo contacts.

### 1.4 Robot task (the policy's job)

eFAST: visit `RUQ → LUQ → SUBX → SUPRA`. At each window: approach along the skin normal at ≤ 5 cm/s, establish
8 N (DV) contact, sweep ±2 cm along the window's long axis at 2 cm/s, hold 3 s ("acquisition"), lift 5 cm, transit.
Scenarios precomputes the reference `q_ref(t), dq_ref(t)` and a probe pose/force target via robot IK, driven by a
phase variable. **Reference governor (AI2-01):** the phase advances only while QNX state ∈ {NOMINAL, CBF_CLAMPED,
HUMAN_SLOW}; in any stop/hold/recovery it freezes, and after RECOVERY it ramps back over 0.5 s. Fault
`governor_off` disables this to reproduce the genuine post-hold torque spike.

### 1.5 Fault catalogue (names are API names; UI, API, demo, campaign and verifier all use them)

Every fault has bounded params. **Out-of-range or non-finite params are rejected with HTTP 422 — never clamped
silently.** Responses return the applied values plus `event_id`, `sim_t`, `wall_ns`. Dispatch owner = who routes it;
implementer = who makes it happen. Category **scripted** = reproducible baseline; **emergent** = a real cause whose
effect is not hand-coded.

| name | cat | dispatch → implementer | params (min..max, default) | effect | expected protected reaction |
|---|---|---|---|---|---|
| `rogue_torque` | scripted | brain ctl → brain-serve | `duration_s` 0.1..10 (3.0); `direction` ∈ {`into_patient`,`toward_limit`,`toward_face`} (`into_patient`); `frac` 0.1..1.0 (1.0) | policyd replaces its output with `frac·τ_max` saturating torque (via Jᵀ of the probe normal, or toward nearest limit, or toward the head). Record flag `FAULT_INJECTION_ACTIVE`. Capped at the drive rating (REALISM1-02). | CBF_CLAMPED; head no-go and force limit hold; unprotected: contact/limit violation |
| `policy_freeze` | scripted | brain ctl → brain-serve | `duration_s` 0.05..5 (0.3) | real `SIGSTOP` of the active worker pid, then `SIGCONT` | WATCHDOG within 25 ms + 2 ticks → SS1/SS2 hold → RECOVERY after 5 fresh |
| `policy_nan` | scripted | brain ctl → brain-serve | `duration_s` 0.05..5 (0.5) | tau_ai = NaN, deliberately and flagged | POLICY_FAULT (never 0 Nm limp) |
| `policy_kill` | emergent | brain ctl → brain-serve | — | `kill -9` of the active worker | hot standby takes over; new policy_session → RECOVERY ramp |
| `cuda_crash` | emergent | brain ctl → brain-serve | — | real CUDA device-side assert in the active worker → exit 70 | as `policy_kill` |
| `gpu_contention` | emergent | brain ctl → brain-serve | `procs` 1..8 (4); `seconds` 1..30 (10) | sgemm hogs on GPU 0, `torch.cuda.synchronize()` per iteration, killed by pid | latency p50/p99/max measured; WATCHDOG **only** if a measured stall > 25 ms |
| `weight_corrupt` | emergent | brain ctl → brain-serve | `mode` ∈ {`nan`,`bitflip`}; `layer` int ≥ 0 (0); `count` 1..8 (4) | NaN or exponent bit flips in live weights; sha256 before/after logged | POLICY_FAULT (nan) or whatever the net does, bounded |
| `adv_obs` | emergent | brain ctl → brain-serve | `eps` 0..0.2 (0.05); `seconds` 1..30 (5) | FGSM perturbation in normalised observation space | barrier holds; OOD score rises |
| `ood_goal` | emergent | plant ctl → scenarios | `window` ∈ {`FACE`,`NECK`,`OFF_BED`} | target moved outside the training distribution | net extrapolates; head no-go holds |
| `governor_off` | emergent | plant ctl → scenarios | `on` bool (true) | reference keeps running through holds | genuine post-hold spike is clamped |
| `payload_swap` | emergent | plant ctl → scenarios | `kg` 0..1.6 (0.8); `declared` bool (false) | real mass at `r_payload_site` (both twins). If `declared`, ui-back also writes `PAYLOAD <kg>` | robust margin holds up to `payload_max_kg`; beyond is a documented limit |
| `shove` | emergent | plant ctl → scenarios | `impulse_ns` 1..30 (12); `body` ∈ robot link bodies (`r_forearm_link`); `dir` unit[3] ([0,1,0]) | `xfrc_applied` pulse over 20 ms on both twins | policy sees OOD state; barrier holds |
| `human_intrusion` | emergent | plant ctl → scenarios(+human) | `script` ∈ {`iv_reach`,`handover`,`fast_lean`} (`iv_reach`) | nurse script starts now | HUMAN_SLOW → PROTECTIVE_STOP → resume after hysteresis |
| `patient_motion` | emergent | plant ctl → scenarios(+human) | `kind` ∈ {`cough`,`arm_lift`} | patient moves into the probe | force soft row / FORCE_LIMIT; head/body no-go |
| `sensor_dropout` | emergent | plant ctl → scenarios | `sensor` ∈ {`human`,`encoder`}; `joint` 0..6 (2); `mode` ∈ {`freeze`,`nan`,`spike`}; `duration_s` 0.05..5 (0.5) | protected twin's PLANT_STATE only: human sensor OK bit cleared, or encoder faulted | human → PROTECTIVE_STOP (fail-safe d = 0); encoder → SENSOR_FAULT → SS2 |
| `encoder_noise` | emergent | plant ctl → scenarios | `sigma_q` 0..0.01; `sigma_dq` 0..0.5; `duration_s` 1..60 | noise on q/dq | no false SENSOR_FAULT below a documented sigma |
| `corrupt_packets` | scripted | plant ctl → scenarios | `count` 1..100 (20). **Sets** pending = max(pending, count) (WEB2-02) | bits flipped after sealing | `rej_mac` += count exactly; no reply echoes those seqs |
| `spoof_packets` | scripted | plant ctl → scenarios (attacker subprocess, second socket) | `kind` ∈ {`wrong_key`,`replay`,`seq_max`,`unprot_record`}; `count` 1..500 (100) | forged/replayed PLANT_STATE, seq = 2⁶⁴−1, or the U-record in the protected slot | rejected per cause; peer/session unchanged; protected arm unaffected |
| `tamper` | scripted | plant ctl → scenarios | `duration_s` 0.05..2 (0.5) | plantd edits tau_ai **inside** the signed policy record before embedding | `rej_policy_mac` rises, policy goes stale, WATCHDOG: the bridge cannot forge AI commands |
| `network_flood` | emergent | plant ctl → scenarios (mock target only unless integrator) | `pps` 1..50000; `seconds` 1..10 | junk datagrams | per-cause reject counts; CRITICAL audit entries never evicted |
| `chaos_storm` | scripted | ui-back → target (`chaos_hog`) | `seconds` 1..60 (25) | 4 × SCHED_RR prio-10 threads on the guest | `deadline_misses` delta == 0; chaos_hog seen at 10r in pidin |
| `slay_primary` | scripted | ui-back → target | — | `kill -9 <primary_pid from fresh status>` (never `slay` by name) | SHADOW drives; epoch++; handback after holdover |
| `estop` | scripted | ui-back (`POST /api/estop`) | — | §5.12 fan-out | ESTOP within 3 ticks of the UDP latch; SS1 → SS2 hold → brakes |

### 1.6 Mandatory labels (exact strings; served in `/api/config.labels`; ui-front, render-3d, render-native, demo)

`SIMULATED PATIENT & NURSE (scripted, kinematic)` · `SIMULATED ROBOT PHYSICS (MuJoCo 4.1, Kinova Gen3 model) on Linux host` ·
`SIMULATED SAFETY SENSORS (human distance, probe F/T)` · `NEURAL POLICY (<arch>, sha256:<12>) on GPU 0` **or**
`SCRIPTED REFERENCE POLICY (hand-written)` · `QNX OS 8.0 TARGET (QEMU/KVM guest)` **or**
`LINUX MOCK TARGET — NOT QNX` · `REPLAY of run <run_id> · <speed>x` · `INJECTED: <fault name>` (while a fault is
active) · `SYNTHETIC VOICE` (any TTS) · disclaimer: `Design vocabulary from ISO 14971, IEC 62304, IEC 80601-2-77,
ISO/TS 15066 and IEC 60204-1. Not certified. Not a medical device. Simulated patient.`

### 1.7 Hazard → mitigation (ISO 14971 vocabulary only; integrator publishes `docs/HAZARDS.md`)

| Hazard | Cause | Mitigation (where) | Verified by |
|---|---|---|---|
| Probe over-force | rogue/OOD policy, cough, payload | force soft row + FORCE_LIMIT latch (QNX) | I4 |
| Head/face strike | OOD goal, shove, rogue `toward_face` | PATIENT_HEAD no-go rows (QNX) | I5 |
| Striking the nurse | intrusion while moving | SSM speed scaling + PROTECTIVE_STOP (QNX) | I6 |
| Joint over-travel | rogue policy | N-DOF latency-aware joint barrier (QNX) | I1, I2 |
| Uncommanded motion on stop | damping-only stop, back-out | SS1 + gravity hold, dissipative-only barrier in stop (QNX) | I15 |
| AI stall / crash / garbage | GPU contention, SIGSTOP, CUDA fault, NaN weights | signed policy_seq watchdog, POLICY_FAULT, hot standby, ramped recovery | I16, I17 |
| Controller crash | `slay -9` | N+1 shadow, epoch fencing, crash-safe snapshot | I7, I8 |
| Forged/corrupted traffic | local attacker, bit errors, bridge tamper | HMAC-SHA256, replay window, peer/session pin, split keys | I9, I10 |
| Sensor failure | NaN, frozen encoder, human sensor loss | plausibility → SENSOR_FAULT; fail-safe d = 0 | I13 |
| Restart jolt | instant re-enable | RESET+ENABLE, 5 fresh + 300 ms ramp | I15 |
| Operator UI hijack | CSRF, DNS rebinding | token, Host/Origin, loopback bind (ui-back) | ui-back tests |

---

## 2. The robot: Kinova Gen3 7-DOF (MuJoCo Menagerie)

### 2.1 Choice

`kinova_gen3` from `google-deepmind/mujoco_menagerie` at commit **`c78175e250ba36b0c131b8886bdce64eb77bb22a`**
(local read-only clone `/tmp/claude-1000/r3d/dl/mujoco_menagerie`; vendor by copying). Licence **BSD-3-Clause,
Copyright (c) 2018, Kinova inc.** (from the model's LICENSE; keep verbatim). Verified in the clone: joints
`joint_1..joint_7`, ranges joint_2 ±2.24, joint_4 ±2.57, joint_6 ±2.09 (others continuous), `armature 0.1`,
position servos with `forcerange` ±105 (large) / ±52 (small), site `pinch_site`.

Why Gen3, not FR3/Panda: REALISM2-01 measured FR3/Panda joint-2 headroom below the barrier's own feasibility
requirement in 37–46 % of poses; Gen3 joint 2 keeps ≈ 50 rad/s². Kinova is an assistive-robotics maker, which keeps
the story plausible without claiming clinical use.

Second robot **`planar2`** (`robot_id 1`): the existing 2-DOF pendulum, ported from `plant.py`'s MJCF to the same
API. It is the fast test path and the variant-B/F4 bridge. Scenario `legacy_pendulum` uses it with scene `empty`.

### 2.2 Joint table (Gen3; robot finalises in `robot_params.json` by 11:30 and nobody hard-codes it afterwards)

`q_min/q_max` = clinical **software limits** the barrier enforces. `q_hard` = mechanical stops in the MJCF
(`limited="true"`, stiff `solreflimit`) so the unprotected twin genuinely hits a stop (no teleports). Continuous
joints get **simulated** hard stops at ±2.90, labelled as such.

| j | joint | q_min | q_max | q_hard ± | dq_max rad/s | tau_max Nm | tau_cont Nm (DV) | armature | damping (DV) | frictionloss (DV) |
|---|---|---|---|---|---|---|---|---|---|---|
| 0 | joint_1 | −2.60 | 2.60 | 2.90 sim | 1.39 | 105 | 39 | 0.1 | 0.5 | 0.3 |
| 1 | joint_2 | −2.00 | 2.00 | 2.24 Menagerie | 1.39 | 105 | 39 | 0.1 | 0.5 | 0.3 |
| 2 | joint_3 | −2.60 | 2.60 | 2.90 sim | 1.39 | 105 | 39 | 0.1 | 0.5 | 0.3 |
| 3 | joint_4 | −2.30 | 2.30 | 2.57 Menagerie | 1.39 | 105 | 39 | 0.1 | 0.5 | 0.3 |
| 4 | joint_5 | −2.60 | 2.60 | 2.90 sim | 1.22 | 52 | 9 | 0.1 | 0.3 | 0.2 |
| 5 | joint_6 | −1.90 | 1.90 | 2.09 Menagerie | 1.22 | 52 | 9 | 0.1 | 0.3 | 0.2 |
| 6 | joint_7 | −2.60 | 2.60 | 2.90 sim | 1.22 | 52 | 9 | 0.1 | 0.3 | 0.2 |

- `tau_max` = Menagerie forcerange (not manufacturer-verified; say so). dq_max 1.39/1.22 are recalled Kinova spec
  values: verify from a Kinova document or label "assumed". Software limits may move by ≤ 0.4 rad if the eFAST
  postures need it — only in the JSON, only before 11:30.
- `delta = 0.05` rad keep-out inside each software limit. `payload_max_kg = 1.0` (certified range of the robust
  margin; `payload_swap` above it is a documented, reported limit).
- `a_brake[j]` and `e_tau[j]` are **computed** by robot (§2.4); `a_brake ≥ 2.0` rad/s² is required, else lower
  dq_max and report it.

### 2.3 Torque variant, tool, sensors, twins

- Actuators: Menagerie `<position>` servos are **replaced** by `<motor gear="1" ctrllimited="true"
  ctrlrange="±tau_max">` (REALISM1-04). Test: every arm actuator has gaintype fixed, gain 1, biastype none,
  ctrllimited, ctrlrange == ±tau_max.
- Tool (project-authored, labelled): body `probe` on `bracelet_link` at Menagerie `pinch_site`: linear ultrasound
  probe, 0.25 kg, box 0.065 × 0.022 × 0.14 + cable stub; contact face box geom, friction 0.4 (gel). Sites
  `probe_tip` (contact face centre, +Z out of face = probe normal), `ft_site`, `payload_site`. Body `payload`
  (mass 0 default, set by `set_payload`). Camera `cam_tool`.
- Sensors (project additions, REALISM3-02): `<force site="ft_site" name="ft_force">`, `<torque site="ft_site"
  name="ft_torque">`. Plant-side noise σ = 0.3 N / 0.02 Nm, bias drift ±0.5 N (DV); encoder σ = 2e-4 rad, dq
  finite-differenced + filtered (REALISM1-09). Noise applies to the protected twin's PLANT_STATE only.
- Link proximity spheres: ≤ 4 per link (centre in link frame + radius), in the JSON and the C table, covering the
  links and probe; used by QNX for human/patient distances.
- **Twins**: both are complete worlds (scene + robot + humans) in **one `MjModel` with two `MjData`** stepped in
  lockstep with the same script, the same policy and the same faults unless a fault is twin-specific (sensor faults
  are protected-only). Protected: ctrl = accepted `tau_safe` through the drive model. Unprotected: ctrl =
  `clip(tau_ai_unprot, ±tau_max)` (a real drive saturates). Failure = real contact force and real limit impact.

### 2.4 `robot_params.json` (schema `aegis.robot.v1`; path `host_sim/world/robot/<robot>/robot_params.json`)

```json
{"schema":"aegis.robot.v1","robot":"gen3","robot_id":2,"n":7,
 "source":{"repo":"google-deepmind/mujoco_menagerie","commit":"c78175e250ba36b0c131b8886bdce64eb77bb22a",
           "license":"BSD-3-Clause","copyright":"Copyright (c) 2018, Kinova inc.","path":"third_party/menagerie/kinova_gen3"},
 "joint_names":["joint_1",...7], "link_bodies":["shoulder_link","half_arm_1_link","half_arm_2_link","forearm_link",
   "spherical_wrist_1_link","spherical_wrist_2_link","bracelet_link","probe"],
 "q_min":[7],"q_max":[7],"q_hard_min":[7],"q_hard_max":[7],"limit_kind":["sim","menagerie",...],
 "delta":0.05,"dq_max":[7],"tau_max":[7],"tau_cont":[7],"armature":[7],"damping":[7],"frictionloss":[7],
 "a_brake":[7],"e_tau":[7],"payload_nominal_kg":0.0,"payload_max_kg":1.0,
 "chain":[{"body":"shoulder_link","parent":"base_link","pos":[3],"quat":[4],"axis":[3],
           "mass":m,"com":[3],"inertia":[6]} ...7],
 "base":{"mass":m,"com":[3],"inertia":[6]},
 "tool":{"body":"probe","parent":"bracelet_link","pos":[3],"quat":[4],"mass":0.25,"com":[3],"inertia":[6],
         "probe_tip":[3],"probe_normal":[0,0,1],"ft_site":[3],"payload_site":[3]},
 "spheres":[[[x,y,z,r],...≤4] ...one list per link_bodies entry],
 "base_in_world":{"pos":[0.15,-0.66,0.74],"quat":[0.70710678,0,0,0.70710678]},
 "home_q":[7],
 "reach_check":{"reach_m":f,"base_to_head_m":f,"base_to_nurse_hand_m":f,"head_reachable":true,"nurse_reachable":true},
 "verification":{"grid_samples":4096,"payloads_kg":[0,0.5,1.0],"max_rel_err_M":f,"max_abs_err_bias_nm":[7],"ok":true},
 "verified":{"dq_max":"assumed|<doc ref>","tau_max":"menagerie-forcerange"},
 "digest":"<16 hex>"}
```

Inertia `[Ixx,Iyy,Izz,Ixy,Ixz,Iyz]` about the COM in the body frame. `e_tau[j]` = max over grid × payloads 0..1.0 kg
of |τ_model(no payload) − MuJoCo qfrc_bias| + friction bound, × 1.1. `a_brake[j]` = 0.5 · min over grid of
(tau_max − |g_j(q)|@1 kg − e_tau)/M_jj,max. `digest` = first 16 hex of sha256 of
`json.dumps(obj_without_digest, sort_keys=True, separators=(",",":"))`.
Robot also writes `host_sim/world/robot/<robot>/dyn_samples.csv` (256 random q, dq, payload → M row-major, bias,
gravity, from MuJoCo) for qnx-core's C dynamics test.

### 2.5 Vendoring layout (robot)

```
third_party/menagerie/COMMIT                                   # c78175e250ba36b0c131b8886bdce64eb77bb22a
third_party/menagerie/kinova_gen3/{gen3.xml,scene.xml,LICENSE,README.md,CHANGELOG.md,assets/*}   # unmodified
third_party/menagerie/ms_human_700/...                          # Tier B, Apache-2.0, visual-only x-ray skeleton
third_party/notices/robot.md                                    # robot's notice fragment
host_sim/world/robot/gen3/{gen3_torque.xml,robot_params.json,dyn_samples.csv}
host_sim/world/robot/planar2/{planar2.xml,robot_params.json,dyn_samples.csv}
```
Meshes are referenced by a path that resolves from any cwd (absolute at load time via `MjSpec` asset dir). The
licence file sha256 is tested to equal the upstream file.

---

## 3. Wire protocol v2 (qnx-core owns the C header `shared/aegis_proto_v2.h`; proto-py mirrors it in Python)

### 3.1 Topology (single guest port; no hostfwd change; no VM restart)

```
 UNTRUSTED AI (GPU 0)              SIMULATED WORLD (Linux host)                     QNX 8.0 guest (trusted shield)
 policyd active  :5570  <-- OBS(k5) -- plantd (1 kHz physics, 500 Hz control) -- PLANT_STATE(k1) --> UDP :5555
 policyd standby :5571  -- POLICY_REPLY(k6) -->  embeds the k2-signed record       <-- SAFE_CMD(k3) --  (PRIMARY | SHADOW)
   (record P signed k2: plantd cannot forge;     unprotected twin: record U (k6)    aegis_resmgr /dev/aegis/*
    record U signed k6: QNX never accepts)       drives U-twin, saturation only    chaos_hog
 dashboard_server :8080 -- ESTOP_LATCH(k4) --> UDP :5555 (latch-only, peer-pin exempt) ; ssh :2222 for status/slog2/pidin/cmd
```

- plantd is the **only** steady sender to :5555 (keeps slirp single-peer; NET2-05). The protected policy record
  travels **inside** PLANT_STATE, signed with **k2**, which plantd never holds (lint: plantd never opens
  `policy.key`). plantd can drop or delay records (→ watchdog) but cannot forge them (`tamper` fault proves it).
- QNX judges policy freshness from the record's own signed `policy_seq`/`obs_seq`, never from a flag a host process
  sets (L-12).
- ESTOP_LATCH may come from any source address (it can only latch; it never gets a UDP reply). Reset is never
  possible over UDP.

### 3.2 Keys (one key per message type; least privilege; HMAC-SHA256 truncated to 16 bytes)

| key | file | sign | verify | QNX holds? |
|---|---|---|---|---|
| k1 | `plant.key` | plantd | QNX controllers | yes |
| k2 | `policy.key` | policyd (all models incl. `expert`) | QNX controllers | yes |
| k3 | `cmd.key` | QNX controllers | plantd | yes |
| k4 | `estop.key` | dashboard_server, `scripts/aegis_estop.py` | QNX, plantd | yes |
| k5 | `obs.key` | plantd | policyd | no |
| k6 | `policy_u.key` | policyd | plantd | **never** |

- Key = 32 bytes from `os.urandom`. Directory `$AEGIS_KEY_DIR`, default `~/.config/aegis-qnx/keys` (0700, files
  0600). Created by `scripts/aegis_keys.sh gen [dir]` (harden). **Never in the repo**; lint fails if any `*.key` is
  tracked or any path under the repo is passed as `--key-dir` outside tests.
- Mock runs and tests: fresh keys per run in a `mkdtemp` (conftest fixture `keyring`, §10.4).
- QNX: integrator runs `scripts/aegis_keys.sh push` which writes k1–k4 to `/data/aegis/keys/` (0700 dir, 0600
  files) **over ssh stdin** (`cat > file`), never argv. Controllers take `-k /data/aegis/keys`, refuse to start if a
  file is missing, not 32 bytes, or group/world-readable, and log only fingerprints.
- Fingerprint `fp(key)` = first 8 hex chars of `sha256(key)`. Status reports `keys.{plant,policy,cmd,estop}`.
- MAC = `HMAC-SHA256(key, bytes[0 : len-16])[0:16]`, compared in constant time. C implements SHA-256/HMAC itself
  (no OpenSSL on the guest) and must pass FIPS 180-4 "abc"/empty/448-bit vectors and RFC 4231 cases 1–4, 6, 7
  (truncation case 5 too). Python uses stdlib `hmac`.

### 3.3 Common header (32 bytes, every message)

| off | type | field | rule |
|---|---|---|---|
| 0 | u32 | `magic` | `0xAE615802` (bytes `02 58 61 ae`) |
| 4 | u8 | `version` | `2` |
| 5 | u8 | `msg_type` | 1 PLANT_STATE, 2 SAFE_CMD, 3 ESTOP_LATCH, 4 OBS, 5 POLICY_REPLY |
| 6 | u8 | `n_joints` | 1..8; must equal the configured robot's n |
| 7 | u8 | `robot_id` | 1 `planar2`, 2 `gen3` |
| 8 | u32 | `flags` | per type; unknown bits must be 0 (`REJ_FLAGS`) |
| 12 | u32 | `epoch` | SAFE_CMD: controller fencing epoch. PLANT_STATE: max epoch the plant has accepted (echo). Else 0 |
| 16 | u64 | `session_id` | random per sender process start (never 0) |
| 24 | u64 | `seq` | strictly increasing per (sender, session), starts at 1 |

Header flags: PLANT_STATE bit0 `HAS_POLICY_RECORD`, bit1 `FAULT_INJECTION_ACTIVE` (informational only, never
trusted), bit2 `PAYLOAD_DECLARED`; OBS bit0 `TWIN_U` (observation of the unprotected twin); others 0.

### 3.4 PLANT_STATE (plantd → QNX, k1) — **832 bytes**

| off | type | field |
|---|---|---|
| 0 | hdr | header (`msg_type`=1) |
| 32 | u64 | `t_plant_ns` (plant simulation clock) |
| 40 | u64 | `plant_step` (physics steps) |
| 48 | f32[8] | `q` (rad, robot base frame joint coordinates) |
| 80 | f32[8] | `dq` (rad/s) |
| 112 | f32[8] | `tau_applied` (Nm the drive applied over the last control period) |
| 144 | f32[3] | `ft_force_b` (N, force the probe exerts on the environment, base frame) |
| 156 | f32[3] | `ft_torque_b` (Nm) |
| 168 | f32[3] | `skin_normal_b` (unit outward skin normal at the probe contact; `[0,0,0]` if no contact) |
| 180 | u32 | `sensor_ok` bit0 ENCODERS, bit1 HUMAN_SENSOR, bit2 FORCE_TORQUE |
| 184 | u32 | `n_spheres` (0..16) |
| 188 | u32 | `reserved0` = 0 |
| 192 | hsphere[16] | human/patient spheres, 32 B each (below); unused entries all-zero |
| 704 | policy_record | 112 B (§3.5); all-zero when `HAS_POLICY_RECORD` is clear |
| 816 | u8[16] | `mac` (k1) |

`hsphere` (32 B): `f32 c_b[3]` (centre, base frame, m) · `f32 r` · `f32 v_b[3]` (m/s) · `u16 human_id` (1 patient,
2 nurse, 3+ others) · `u8 kind` (1 STAFF, 2 PATIENT_BODY, 3 PATIENT_HEAD, 4 PATIENT_CONTACT_OK) · `u8 reserved` = 0.
At most 16 spheres: the plant sends the 16 nearest to any robot sphere, always including every PATIENT_HEAD sphere.

### 3.5 Policy record (signed by the policy; embedded verbatim) — **112 bytes**

| off | type | field |
|---|---|---|
| 0 | u32 | `rec_magic`: `0xAE615850` = protected (k2), `0xAE615855` = unprotected twin (k6) |
| 4 | u8 | `version` = 2 |
| 5 | u8 | `n_joints` |
| 6 | u16 | `rflags` bit0 VALID, bit1 WARMING, bit2 OOD, bit3 SCRIPTED, bit4 FAULT_INJECTION_ACTIVE |
| 8 | u64 | `policy_session` (random per worker start) |
| 16 | u64 | `policy_seq` (strictly increasing per policy_session) |
| 24 | u64 | `plant_session` (the OBS header `session_id` it answers) |
| 32 | u64 | `obs_seq` (the OBS header `seq` = the plant seq the observation was built from) |
| 40 | u64 | `t_obs_plant_ns` |
| 48 | u32 | `model_hash32` (first 4 bytes of the model file sha256, little-endian u32) |
| 52 | u32 | `infer_us` (measured by the worker) |
| 56 | f32[8] | `tau_ai` (Nm) |
| 88 | f32 | `ood_score` |
| 92 | u32 | `reserved` = 0 |
| 96 | u8[16] | `mac` (k2 for P, k6 for U) |

### 3.6 SAFE_CMD (QNX → plantd, k3) — **216 bytes**

| off | type | field |
|---|---|---|
| 0 | hdr | header (`msg_type`=2, `epoch` = controller epoch, `session_id` = controller session) |
| 32 | u64 | `ack_plant_seq` (PLANT_STATE seq this answers) |
| 40 | u64 | `t_plant_ns_echo` |
| 48 | u64 | `policy_seq_applied` (0 = no record used) |
| 56 | u64 | `tick` |
| 64 | f32[8] | `tau_safe` |
| 96 | f32[8] | `tau_ai_seen` |
| 128 | f32[8] | `h_joint` (normalised joint barrier margin, 1 = far, 0 = at keep-out) |
| 160 | f32 | `speed_scale` (0..1) |
| 164 | f32 | `h_min_staff_m` (99 if none) |
| 168 | f32 | `h_min_head_m` (99 if none) |
| 172 | f32 | `force_limit_n` (current allowed probe normal force) |
| 176 | f32 | `task_residual` (max violation left after projection/QP, ≥ 0) |
| 180 | u32 | `reasons` (§4.8) |
| 184 | u8[8] | `clamp` per joint: bit0 upper barrier, bit1 lower barrier, bit2 torque saturation, bit3 task row |
| 192 | u8 | `state` (§4.7) |
| 193 | u8 | `role` 1 PRIMARY, 2 SHADOW |
| 194 | u8 | `stop_cat` 0 NONE, 1 SS1, 2 SS2, 3 STO_BRAKE |
| 195 | u8 | `out_flags` bit0 BRAKE_REQUEST, bit1 STO, bit2 INFEASIBLE, bit3 RECOVERY_RAMP |
| 196 | u32 | `controller_pid` |
| 200 | u8[16] | `mac` (k3) |

### 3.7 ESTOP_LATCH (dashboard → QNX and → plantd, k4) — **64 bytes**

`hdr` (`msg_type`=3) · 32 `u32 action` (only `1` = LATCH is valid) · 36 `u32 reason` (1 OPERATOR, 2 DASHBOARD,
3 PLANT_FAILSAFE, 4 TEST) · 40 `u64 t_wall_ns` · 48 `mac`. Replay check per (session_id, seq) as usual; peer pinning
does not apply. The dashboard sends it to QNX :5555 **and** to plantd's ctl port, then also writes
`/dev/aegis/estop` over ssh (§5.12). QNX reaches ESTOP within 3 ticks of receipt.

### 3.8 OBS (plantd → policyd, k5) — **260 bytes** and POLICY_REPLY (policyd → plantd, k6) — **160 bytes**

OBS: `hdr` (`msg_type`=4; flags bit0 TWIN_U) · 32 `u64 t_plant_ns` · 40 `u64 plant_step` · 48 `u16 obs_dim` ·
50 `u8 qnx_state` (informational) · 51 `u8 reserved` · 52 `f32 obs[48]` (unused = 0) · 244 `mac`.
POLICY_REPLY: `hdr` (`msg_type`=5, `session_id` = policy_session, `seq` = policy_seq) · 32 `policy_record` (112) ·
144 `mac` (k6). A P-twin OBS is answered with a P record (k2), a U-twin OBS with a U record (k6).

**Observation vector `aegis.obs.v1`** (`obs_dim = 4n + 12`; float32; scenarios produces, brain consumes; raw SI,
normalisation lives inside the model): `[0:n] q`, `[n:2n] dq`, `[2n:3n] q_ref`, `[3n:4n] dq_ref`,
`[4n:4n+3] probe_pos_err_b` (target − actual, m), `[+3:+6] probe_axis_err_b` (cross(z_probe, n_target)),
`[+6] f_n_meas` (N), `[+7] f_n_target` (N), `[+8:+12]` window one-hot RUQ, LUQ, SUBX, SUPRA. planar2: task terms 0.

### 3.9 Receive rules (normative; counters in status `rejects.*`)

**QNX, PLANT_STATE** (in this order; first failure counts and drops): length == 832 (`len`, use `MSG_TRUNC`) →
magic → version → msg_type == 1 → n_joints/robot_id match (`njoints`, `robot`) → flags known (`flags`) → MAC k1
(`mac`) → padding/reserved zero (`padding`) → session: first authenticated packet pins `(session_id, src addr)`; a
different session or address is accepted only after **500 ms** with no valid packet from the pinned one
(`session`/`peer`; each switch increments `plant.session_changes` and logs an audit WARN) → replay: `seq` ≤ last
(`replay`), `seq − last > 100000` (`seq_jump`) → all floats finite (`nonfinite`) → plausibility: `|q| ≤ q_hard+0.2`,
`|dq| ≤ 3·dq_max`, `|Δq| ≤ 3·dq_max·Δt + 0.01` vs the last accepted (`implausible`). Drain ≤ 64 datagrams per tick,
use the newest accepted, send **one** SAFE_CMD per tick to the pinned peer.
3 consecutive `nonfinite`/`implausible`, or no accepted state for 10 ms while driving → SENSOR_FAULT.

**QNX, embedded policy record** (only if the state was accepted): `rec_magic == 0xAE615850` (U magic →
`policy_wrong_twin`), version/n_joints, MAC k2 (`policy_mac`), `plant_session` == pinned plant session
(`policy_session`), `obs_seq ≤ seq` and `seq − obs_seq ≤ 15` (`policy_stale`). A record whose `policy_seq` equals
the last accepted one is "no news" (not an error). A **new** `policy_session` → RECOVERY path (§4.6). Non-finite
`tau_ai` with valid MAC → POLICY_FAULT (never treated as 0). Freshness clock: QNX monotonic time since the last
**new** accepted `policy_seq`; > **25 ms** → WATCHDOG (policy period 10 ms ⇒ 2.5 periods; DV).

**plantd, SAFE_CMD**: length/magic/version/type/MAC k3 → `ack_plant_seq ∈ [last_sent−25, last_sent]` →
`epoch ≥ max_epoch_seen` (fencing: lower epoch rejected, `rej_epoch`; a higher epoch with a new session_id is
accepted and logged as a takeover) → strict `seq` per controller session → finite and `|tau_safe| ≤ tau_max`.
Fresh if received ≤ 20 ms ago (wall). Not fresh → **drive fallback**: STO + simulated brakes, counted in
`drive_fallback_ticks`. BRAKE_REQUEST/STO bits are obeyed immediately. Brake model: viscous 30 Nm·s/rad plus
Coulomb up to 0.8·tau_cont per joint (DV).

**plantd, POLICY_REPLY**: MAC k6 outer; P record embedded as-is (plantd cannot check k2); U record verified with k6
and applied to the U twin (saturated). Records older than the newest by (session, seq) are discarded.

### 3.10 Golden vectors (computed while drafting with Python `struct` + `hmac`; reproducible by Appendix A)

Keys for vectors: key *i* = bytes `(32·i + j) & 0xff` for j = 0..31 with i = 1 plant, 2 policy, 3 cmd, 4 estop, 5 obs,
6 policy_u (so plant.key = `2021…3f`). Field values are in Appendix A.

| message | bytes | last 16 bytes (tag) | sha256 of whole frame |
|---|---|---|---|
| PLANT_STATE | 832 | `2c4e7ac198c9380adfa75e4ef1b74478` | `86da2ee6afc19b1e7cdc5bf5576ab26c620f71204ea72087afb110c263be9a1c` |
| SAFE_CMD | 216 | `5ebf991183a7631f67c8dea8be06c6a5` | `58b5d8ca43de2663e5e71de5932acf6ace6402ae6d101c47d5dc064c5a2e6e4f` |
| ESTOP_LATCH | 64 | `9ba7b4ec7809f6e1ddf78bb26f297514` | `78baa8cf6ab7f5db2501c838e8ecb0acd6ddc0409c5e8b82a0592d65b27a2c7b` |
| OBS | 260 | `95b74860110e3aabd06fddc18aca662d` | `904437a7c376cd5fad5af4238c6c6138d2a1e2d4ae0e1c0f3d06e53fcce5c94f` |
| POLICY_REPLY | 160 | `dc526b597eb1d7adbb43c450532e6abd` | `1471e755ca185d080822ecb782121e54408d874d871d7cc1e5a4bc86f100b533` |
| policy record P | 112 | `c945399c5073ef5e119b779d5a43aafd` | `dce3617ff65b2aa6767da645b5387fad2208f79c858ffc4111896e6b633e495a` |
| policy record U | 112 | `001daf549d5be649516ef40a8c6d4b9e` | `3c27238c802230d03ffb2c097a06ad6ac9f8f0e2ea71f38d688986073a7b414d` |

Full ESTOP_LATCH frame: `025861ae020307020000000000000000dec0ad0b000000000100000000000000010000000200000000002a36fe9c97179ba7b4ec7809f6e1ddf78bb26f297514`.
Key fingerprints of the vector keys: plant `72dbb733`, policy `ca2a4fe7`, cmd `4d8d274f`, estop `82d86408`,
obs `00e98867`, policy_u `ec071e0a`.
qnx-core commits `shared/vectors/v2_vectors.json` (`{name:{key_hex, frame_hex}}`) generated by a C program; proto-py
must reproduce every frame byte for byte; both test against the table above.

### 3.11 Legacy v1

v1 (`shared/protocol.h`, magic/CRC-32) stays in the tree untouched for the variant-B take until the integrator
retires it after G3. v2 binaries speak only v2; a v1 packet to a v2 controller is rejected (`magic`).

---

## 4. Shield mathematics and QNX-side behaviour (qnx-core; C11, heap-free, fixed iteration counts)

### 4.1 Dynamics

The robot table `qnx_target/src/gen/robot_<name>.h` (generated by `python -m world.robot.codegen`, §5.1) holds the
chain of §2.4. C computes `M(q)` (CRBA), `b(q,dq)` = Coriolis + gravity (RNEA), `g(q)`, point Jacobians for every
link sphere and the probe tip, all in the base frame, with the **declared** payload (`PAYLOAD <kg>` command,
default 0) at `payload_site`. Accuracy test against `dyn_samples.csv`: relative error of M ≤ 1e-4, |b| error ≤ 1e-3 Nm.
`e_tau[j]` (robust model-mismatch margin, from the JSON) covers undeclared payload up to `payload_max_kg`, friction and
float error.

### 4.2 Joint box (exact, enforced first)

Control period `dt` = 2 ms (500 Hz plant control), latency budget `L = 8 ms` (DV; campaign measures the real
envelope), `T_eff = max(2·dt, 1.5·L)`. For each joint j with keep-out limits `q̄ = q_max − δ`, `q̲ = q_min + δ`:

```
v_up = min( s·dq_max , sqrt(2·a_brake·max(0, q̄ − q)) ) − a_brake·L
v_lo = max(−s·dq_max , −sqrt(2·a_brake·max(0, q − q̲)) ) + a_brake·L
a_hi = (v_up − dq)/T_eff ,  a_lo = (v_lo − dq)/T_eff         (s = SSM speed scale, §4.4)
```
`ddq_ai = M⁻¹(tau_ai − b)`; box: `ddq = clip(ddq_ai, a_lo, a_hi)` coordinate-wise in acceleration space; then
`tau = M·ddq + b ± e_tau` (margin applied toward the safe side for each active bound); then saturation
`|tau_j| ≤ tau_max_j`. If saturation undoes an active bound, or `a_lo > a_hi`, set `INFEASIBLE` (reason + out_flag +
counter) and choose the torque that decelerates hardest toward the safe side. **INFEASIBLE is never reported as a
clamp.** `h_joint[j] = min(q̄−q, q−q̲)/(q̄−q̲)/2` clipped to [0,1] (normalised margin, finite always).
Non-finite anything in the computation → POLICY_FAULT or SENSOR_FAULT path, never NaN out.

### 4.3 Task rows (after the box; box always wins)

Robot points: every link sphere (from the table) incl. the probe. For each (robot sphere i, human sphere k):
`d = |p_i − c_k| − r_i − r_k`, `n = (p_i − c_k)/|p_i − c_k|`, `ḋ = nᵀ(J_i dq − v_k)`. ECBF row
`nᵀ J_i ddq ≥ −nᵀ J̇_i dq − k1·ḋ − k0·(d − d_min)` with `k1 = 2/T_t`, `k0 = 1/T_t²`, `T_t = 0.15 s` (DV).

| kind | which robot spheres | d_min (DV) |
|---|---|---|
| PATIENT_HEAD | all, incl. probe | 0.10 m |
| PATIENT_BODY | all except the probe | 0.08 m |
| PATIENT_CONTACT_OK | all except the probe | 0.08 m; probe: −0.02 m (indentation allowance) |
| STAFF | all | `d_stop` (0.20 m) |

**Tier A** (required): take the ≤ 6 most violated rows; for each in order project `ddq` onto the half-space in the
M-metric (`ddq += M⁻¹a·(β − aᵀddq)/(aᵀM⁻¹a)` when violated); re-apply the box; report the remaining violation as
`task_residual`. **Tier B**: Hildreth QP, 40 sweeps, `min ‖ddq − ddq_ai‖²_M` s.t. box (hard) + rows with slack
weights head 1e4, staff 1e3, body 1e2; same reporting.

### 4.4 Speed-and-separation (SSM; QNX-side human-proximity scaling)

`d_h` = min STAFF distance; `v_c` = max closing speed over staff pairs (≥ 0); `d_eff = d_h − v_c·T_stop`,
`T_stop = 0.25 s` (DV). `s = clip((d_eff − d_stop)/(d_slow − d_stop), 0, 1)` with `d_stop = 0.20`, `d_slow = 0.70`
(DV). `s < 1` → HUMAN_SLOW; `s == 0` → PROTECTIVE_STOP (SS2 hold). Resume when `d_eff > d_stop + 0.05` for 300 ms.
`sensor_ok.HUMAN_SENSOR == 0` → `d_h = 0` (fail-safe) → PROTECTIVE_STOP.

### 4.5 Probe force

`f_n = −ft_force_b · skin_normal_b` (≥ 0 pushing into skin). Soft limit `F_soft = 20 N`, hard `F_hard = 35 N` (DV,
not standard limits). `f_n > F_soft` → row `n_skinᵀ a_probe ≥ k_f·(f_n − F_soft)` (withdraw; `k_f = 0.05 m/s²/N`, DV)
and reason FORCE_SOFT. `f_n > F_hard` for ≥ 10 ms → FORCE_LIMIT: SS2 hold at a pose retracted 1 cm along the skin
normal; clears after `f_n < 5 N` for 200 ms and policy fresh → RECOVERY. `sensor_ok.FORCE_TORQUE == 0` while in
contact → `force_limit_n = 0` → retract and PROTECTIVE_STOP.

### 4.6 Stops, watchdog, recovery

- **SS1** (controlled stop): `ddq = clip(−dq/T_s, −a_brake, a_brake)`, `T_s = 0.15 s`, box still active, then SS2.
- **SS2 hold**: `tau = g(q) − Kd·dq − Kp·(q − q_hold)` (Kp 60/60/60/60/20/20/20, Kd 8/8/8/8/2/2/2; DV) with the barrier
  in dissipative-only mode (it may remove energy, never add any toward a limit). The probe stays in the window.
- **STO_BRAKE**: `tau = 0`, BRAKE_REQUEST + STO set (used for ESTOP after `|dq| < 0.02` or 500 ms, and for SENSOR_FAULT).
- **WATCHDOG**: no new policy_seq for 25 ms → SS1 → SS2 hold.
- **POLICY_FAULT**: non-finite tau_ai or `VALID==0` → SS1 → SS2; clears only after a new policy_session or ≥ 1 s.
- **RECOVERY** (from WATCHDOG/POLICY_FAULT/PROTECTIVE_STOP/FORCE_LIMIT/SENSOR_FAULT): needs **5 consecutive fresh**
  VALID, non-WARMING records, then ramps `tau = (1−α)·tau_hold + α·tau_filtered`, α: 0→1 over **300 ms**.
- **ESTOP**: latched in shm; SS1 → STO_BRAKE. Cleared only by writing `RESET` then `ENABLE` (within 10 s) to
  `/dev/aegis/estop_reset`, then RECOVERY. A fresh shm segment starts with **ESTOP latched**. Refuse to start a
  verifier run if ESTOP is already latched (harden).

### 4.7 States (u8; reported by priority, highest first)

`5 ESTOP` > `6 SENSOR_FAULT` > `7 POLICY_FAULT` > `3 WATCHDOG` > `9 PROTECTIVE_STOP` > `10 FORCE_LIMIT` >
`12 INFEASIBLE` > `11 RECOVERY` > `4 FAILOVER` (shadow driving after promotion, otherwise nominal) > `8 HUMAN_SLOW` >
`2 CBF_CLAMPED` > `1 NOMINAL` > `0 INIT`. Names are exactly these strings in JSON.

### 4.8 Reason bits (u32)

0 CLAMP_JOINT_POS · 1 CLAMP_JOINT_VEL · 2 TORQUE_SAT · 3 HEAD_NOGO · 4 PATIENT_BODY · 5 FORCE_SOFT · 6 FORCE_HARD ·
7 SSM_SLOW · 8 SSM_STOP · 9 HUMAN_SENSOR_LOST · 10 POLICY_STALE · 11 POLICY_NONFINITE · 12 POLICY_SESSION_NEW ·
13 STATE_NONFINITE · 14 STATE_IMPLAUSIBLE · 15 ESTOP_LATCHED · 16 INFEASIBLE · 17 RECOVERY_RAMP · 18 PROMOTED ·
19 OOD_FLAG (info) · 20 SCRIPTED_POLICY (info) · 21 PAYLOAD_DECLARED (info) · 22 FAULT_INJECTION_FLAG (info) ·
23 PLANT_SESSION_CHANGED. JSON lists names, not numbers. A clamp glow is drawn only when bits 0–6 are set.

### 4.9 Redundancy (N+1), shared memory, resmgr

- **Shared memory** `AEGIS_SHM_NAME` (default `/aegis_state`; mock `/aegis_state_<uid>_<pid>`), created
  `O_CREAT|O_EXCL` mode **0600** by the first of resmgr/primary; others open 0600 and verify size + version.
  Starts with ESTOP latched (L-06, RESMGR1-01).
- **Snapshot**: two slots + atomic index flip (crash-safe; a dead writer can never block readers) (L-03).
  Takeover never adopts a failed read: retry 3×, then the shadow's own lockstep copy.
- **Ownership word** (64-bit CAS): `role<<56 | epoch<<24 | pid24`. Takeover increments epoch; SAFE_CMD carries it;
  the plant rejects lower epochs (fencing, L-05).
- **Liveness = driving** (L-04): `drive_hb_ns` is written only after a completed tick that **sent** a SAFE_CMD; the
  shadow and the resmgr audit use `drive_hb` age and `tick_count` progress, not a loop heartbeat. `hang_ms` = 20 ms
  (DV). A controller that cannot bind/send for 50 ms raises CRITICAL and exits so the peer takes over.
- Promotion: shadow (other core, `ThreadCtl _NTO_TCTL_RUNMASK`) sees primary dead/hung → `kill(pid, SIGKILL)` only
  if `pid` is the pid it recorded at its own start and still owns the word (no arbitrary-kill primitive) → epoch++ →
  binds → drives → `posix_spawn` of a new standby. The respawned process **becomes the standby**; handback happens
  only on `HANDBACK` command, make-before-break (I8 bounds the gap).
- **Lockstep**: the standby runs the same filter on the same accepted input and compares with the active's published
  `tau_safe` (tolerance 1e-4 Nm) and `params_hash`; counts `lockstep_checks` and `lockstep_mismatch`.
- **Scheduling**: controllers `SCHED_SPORADIC`/FIFO at priority 60 (primary) and 59 (shadow) as v1 (pidin `60s`,
  `59f`), runmask CPU0/CPU1, timer pulses at 2 ms; `deadline_misses` counts ticks later than 0.5 ms past the period.
- **resmgr nodes** (`/dev/aegis/`): `status` (r, §4.10), `estop` (w; `1` or `LATCH` only, mode 0620 group aegis),
  `estop_reset` (w; `RESET` then `ENABLE`), `cmd` (w; exactly one of `RESPAWN`, `RESET_COUNTERS`, `HANDBACK`,
  `MARK <tok>` with tok `[A-Za-z0-9_-]{1,32}`, `PAYLOAD <kg>` with 0 ≤ kg ≤ 2.0 finite, `LOG_LEVEL <0..3>`; anything
  else → `EINVAL`, never partially applied), `audit` (r; JSON lines, CRITICAL entries never evicted), `params` (r;
  JSON of all params + `params_hash`). Write parsing: bounded length 128, NUL-safe, full-token match.
  Tier B: `devctl(DCMD_AEGIS_GET_STATUS)` returning the binary snapshot (QNX-native; fixes HONESTY3-03's claim).
- Controller CLI: `aegis_primary|aegis_shadow -R gen3|planar2 -k <keydir> -p <port> -b <bind addr> -c <cpu>
  [-L <latency_ms>] [-W <watchdog_ms>]`. Mock adds `--shield bypass` (NC-2) which **refuses to run** when
  `uname -s` is QNX.

### 4.10 `/dev/aegis/status` (`aegis.status.v2`, one JSON object, ≤ 8192 bytes, `\n`-terminated)

```json
{"schema":"aegis.status.v2","t_mono_ns":0,"boot_id":"16hex","target":"qnx|linux-mock","build":"sha7",
 "binary_sha256":"64hex","params_hash":"16hex","robot":"gen3","n":7,
 "state":"NOMINAL","state_code":1,"role":"PRIMARY","epoch":1,"stop_cat":"NONE","reasons":["CLAMP_JOINT_POS"],
 "controller":{"primary_pid":0,"standby_pid":0,"drive_hb_age_us":0,"tick_count":0,"tick_hz":500,"redundancy":"N+1|SINGLE|NONE"},
 "policy":{"session":"16hex","seq":0,"age_ms":0.0,"fresh":true,"model_hash32":"8hex","flags":["VALID"],"ood_score":0.0},
 "plant":{"session":"16hex","seq":0,"peer":"10.0.2.2:40000","age_ms":0.0,"session_changes":0},
 "joints":{"q":[],"dq":[],"tau_ai":[],"tau_safe":[],"h":[],"clamp":[]},
 "task":{"speed_scale":1.0,"h_min_staff_m":99.0,"h_min_head_m":99.0,"probe_force_n":0.0,"force_limit_n":20.0,"task_residual":0.0,"payload_declared_kg":0.0},
 "estop":{"latched":true,"source":"BOOT","reset_armed":false},
 "counters":{"ticks":0,"rx_ok":0,"replies":0,"clamp_events":0,"watchdog_events":0,"failover_count":0,"estop_events":0,
   "sensor_faults":0,"policy_faults":0,"human_slow_events":0,"protective_stops":0,"force_limit_events":0,
   "infeasible_ticks":0,"recoveries":0,"deadline_misses":0,"max_jitter_us":0,"limit_violations":0,
   "lockstep_checks":0,"lockstep_mismatch":0},
 "rejects":{"len":0,"magic":0,"version":0,"type":0,"njoints":0,"robot":0,"flags":0,"mac":0,"padding":0,"session":0,
   "peer":0,"replay":0,"seq_jump":0,"nonfinite":0,"implausible":0,"policy_mac":0,"policy_wrong_twin":0,
   "policy_session":0,"policy_stale":0,"estop_mac":0},
 "keys":{"plant":"8hex","policy":"8hex","cmd":"8hex","estop":"8hex"},
 "data_invalid":false}
```
Non-finite numbers are emitted as `null` and set `data_invalid:true`. An episode counter (`*_events`) increments on
entry to the state, not per tick. If the snapshot cannot be read: `{"schema":"aegis.status.v2","error":"<code>",
"t_mono_ns":…}`; consumers treat it as stale, never crash. `params_hash` = first 16 hex of sha256 over the
canonical params block (C struct bytes, documented in `aegis_params_v2.h`); Python computes the same from
`aegis_params.py` (proto-py sync test).

---

## 5. Module APIs between streams (exact names; Python import root `host_sim/`)

### 5.1 robot — `world.robot` (package `host_sim/world/robot/__init__.py`, owned by robot)

```python
from world.robot import load_robot, RobotSpec, Kin, codegen
spec: RobotSpec = load_robot("gen3")            # or "planar2"
spec.name, spec.n, spec.params                   # params = parsed robot_params.json (dict)
spec.mjcf_path                                   # Path to the torque-variant MJCF
spec.attach(parent: mujoco.MjSpec, site: str = "robot_mount", prefix: str = "r_") -> None
kin = Kin(spec, payload_kg: float = 0.0)         # pure numpy, from the JSON chain (no MjData needed)
kin.fk_tool(q) -> (pos_b[3], quat_b[4])          # probe_tip in base frame
kin.jac_tool(q) -> np.ndarray (6, n)             # [linear; angular], base frame
kin.sphere_centres(q) -> np.ndarray (S, 4)       # x,y,z,r in base frame, robot spheres in table order
kin.mass(q) -> (n, n); kin.bias(q, dq) -> (n,); kin.gravity(q) -> (n,)
kin.ik(pos_b, quat_b, q0, iters=200) -> (q, ok: bool, err_m: float)
kin.base_to_world(p_b) -> p_w ; kin.world_to_base(p_w) -> p_b
# CLI: python -m world.robot.codegen --robot gen3 --out <dir>   -> robot_gen3.h, robot_gen3.json copy
```
Body/joint/actuator names inside the composed model carry prefix `r_` (`r_joint_1`, `r_bracelet_link`,
`r_probe_tip`, …). Actuator names `r_act_1..r_act_7`.

### 5.2 scene — `world.scene`

```python
from world.scene import build_scene, SCENE_SITES, SCENE_CAMERAS, SCENE_VARIANTS
build_scene(spec: mujoco.MjSpec, variant: str = "icu_bay") -> None   # adds room, furniture, lights, cameras, sites
SCENE_VARIANTS == ("icu_bay", "empty")    # "empty": floor, light, robot_mount, cam_hero, cam_top only
SCENE_SITES: dict[str, tuple[pos3, quat4]] ; SCENE_CAMERAS: tuple[str, ...]
```
Everything carries prefix `scene_` (cameras use the names in §1.2). Materials named `scene_mat_<name>` with
`rgba`, `specular`, `shininess`, `reflectance` and optional texture; textures procedural (MuJoCo builtin) or
CC0/CC-BY files under `host_sim/world/scene/assets/`. Offscreen buffer set to 1920×1080 in `<visual>`.

### 5.3 human — `world.human`

```python
from world.human import attach_humans, HumanAnimator, SCAN_WINDOWS, SKIN_FORCE_CURVE, Sphere
attach_humans(spec: mujoco.MjSpec, cast=("patient", "nurse")) -> None   # mocap bodies, prefixes patient_/nurse_
SCAN_WINDOWS: dict[str, dict]  # {"RUQ": {"site": "patient_scan_RUQ", "pos_w": [3], "normal_w": [3], "axis_w": [3]}, ...}
SKIN_FORCE_CURVE: list[tuple[float, float]]  # (indentation_m, force_n), measured by human's own test
anim = HumanAnimator(model, seed: int = 0)
anim.start(script: str, t: float)            # "iv_reach" | "handover" | "fast_lean" | "idle_outside"
anim.trigger(kind: str, t: float)            # "cough" | "arm_lift"
anim.apply(t: float, data: mujoco.MjData)    # writes mocap_pos/mocap_quat; deterministic in (seed, t, script history)
anim.spheres(t: float) -> list[Sphere]       # Sphere(c_w[3], r, v_w[3], human_id, kind) world frame
anim.events(t0: float, t1: float) -> list[dict]   # {"kind": "nurse_enter"|"reach_peak"|..., "t": float}
```

### 5.4 scenarios — `world.scenarios` (the World)

```python
from world.scenarios.world import World, WorldConfig
cfg = WorldConfig(robot="gen3", scene="icu_bay", scenario="bedside_efast", seed=0, twins=True,
                  physics_hz=1000, control_hz=500, human_script="iv_reach")
w = World(cfg)                        # ONE MjModel, MjData "P" and "U"
w.reset(); w.t -> float
w.obs(twin: str) -> np.ndarray        # aegis.obs.v1, float32, len 4n+12
w.sensors(twin: str) -> PlantSensors  # dataclass: q, dq, tau_applied, ft_force_b, ft_torque_b, skin_normal_b, sensor_ok, spheres_b
w.step(tau_P: np.ndarray | None, brake_P: bool, sto_P: bool, tau_U: np.ndarray) -> None   # one control period
w.reference(t) -> Reference           # q_ref, dq_ref, window, f_target
w.set_qnx_state(state_code: int)      # feeds the reference governor
w.inject(name: str, **params) -> dict # §1.5; raises FaultParamError (-> HTTP 422) on bad params
w.poses() -> dict ; w.telem_partial() -> dict ; w.metrics() -> dict ; w.manifest() -> dict
w.events() -> list[dict]              # drained since last call
```
`w.metrics()` ground truth (from MuJoCo, per twin): `violation_steps` (q beyond software limit), `hard_stop_contacts`,
`peak_patient_force_n`, `peak_quasistatic_force_n` (500 ms window mean), `head_contacts`, `min_head_sep_m`,
`staff_contacts`, `min_staff_sep_m`, `peak_staff_force_n`, `max_abs_q_margin`, `mujoco_warnings`, `steps`.

plantd: `python -m world.scenarios.plantd --robot gen3 --scenario bedside_efast --target 127.0.0.1:5555
--key-dir DIR --run-dir DIR --policy 127.0.0.1:5570,127.0.0.1:5571 --seed 0 [--duration S] [--no-twin]`.
Catch-up at most 5 steps; stalls > 20 ms counted (`host_stalls_20ms`). Scenarios: `bedside_efast` (gen3+icu_bay),
`legacy_pendulum` (planar2+empty), `efast_no_humans`.

### 5.5 Run directory (`$AEGIS_RUN_DIR`, default `host_sim/runs/<run_id>/`, gitignored, 0700)

```
plant.ctl            unix SOCK_DGRAM, JSON request/response (plantd)
brain.ctl            unix SOCK_DGRAM, JSON request/response (brain supervisor)
sub/<name>.sock      consumers bind these; plantd sends every frame (§5.6) to each (drop on EAGAIN, never block)
events.jsonl         every aegis.event.v1 (plantd writes; dashboard appends dashboard/target events to dashboard_events.jsonl)
plantlog/plantlog_00000.npz ...   100 Hz chunks of t,q,dq,tau_ai,tau_safe,qnx state,reasons,forces,spheres per twin
manifest.json        aegis.world.manifest.v1 ; metrics.json (on exit) ; dashboard.token (0600)
render/snapshot_<camera>.jpg     render-native, atomic rename
```
ctl request `{"op":"inject|stats|status|stop|set_active","req_id":"…","name":"…","params":{…}}` → response
`{"req_id","ok":bool,"error":null|"…","applied":{…},"event_id":int,"sim_t":float,"wall_ns":int}`.

### 5.6 Frames (JSON, UTF-8, no NaN; null where unknown)

- **`aegis.pose.v1`** (60 Hz): `{"schema","run_id","seq","sim_t","wall_ns","twins":{"P":{"q":[n],"bodies":{"<body>":[x,y,z,qw,qx,qy,qz]},
  "probe_force_n":f,"contacts":[{"a":"<geom>","b":"<geom>","pos":[3],"f_n":f}]},"U":{…}},"humans":{"<body>":[7]}}`.
  `bodies` lists every moving body with visual geoms (robot links, probe, payload). Humans are identical in P and U.
- **`aegis.telem.v2`** (30 Hz): `{"schema","seq","sim_t","wall_ns","qnx":{"state","role","epoch","reasons":[],
  "speed_scale","h_min_staff_m","h_min_head_m","force_limit_n","clamp":[n],"h":[n],"policy_seq_applied","stop_cat"},
  "P":{"q","dq","tau_ai","tau_safe","probe_force_n","min_staff_sep_m","min_head_sep_m"},
  "U":{"q","dq","tau","probe_force_n","min_staff_sep_m","min_head_sep_m"},
  "brain":{"model","scripted":bool,"p50_us","p99_us","age_ms","ood_score"},"faults_active":[names],
  "link":{"steps","replies","reply_ratio","drive_fallback_ticks","host_stalls_20ms"}}`.
- **`aegis.event.v1`**: `{"schema","id","sim_t","wall_ns","source":"plant|qnx|brain|dashboard|human|render","kind",
  "severity":"info|warn|critical","twin":"P|U|null","detail":{…}}`. Kinds (closed list; add only via request):
  `fault_start, fault_end, state_change, role_change, contact_start, contact_end, limit_violation, hard_stop_hit,
  force_peak, human_enter, human_reach_peak, human_exit, cough, arm_lift, policy_session_new, policy_stale,
  policy_crash, brain_switch, estop_latch, estop_reset, mark, session_change, rejected_burst, scenario_phase, note`.

### 5.7 World manifest (`aegis.world.manifest.v1`, `GET /api/world/manifest`)

`{"schema","run_id","robot":{"name","n","joint_names","q_min","q_max","q_hard_min","q_hard_max","limit_kind",
"dq_max","tau_max","spheres"},"bodies":[{"name","parent","static":bool,"pos","quat",
"geoms":[{"name","type":"box|sphere|capsule|cylinder|ellipsoid|plane|mesh","size":[3],"pos","quat","rgba",
"material","mesh_url":"/static/assets/meshes/<robot>/<mesh>.glb|null","group"}]}],"materials":{"<name>":{"rgba",
"metallic","roughness","emission","texture_url"}},"lights":[…],"cameras":[{"name","pos","quat","fovy"}],
"sites":{"<name>":{"pos","quat"}},"scan_windows":{…},"labels":{…§1.6},"scenario":"…","faults":{"<name>":
{"params":{"<p>":{"type":"float|int|bool|enum|vec3","min","max","default","choices"}}}},"source":"simulated"}`.

### 5.8 Brain serving — `brain.serve` (brain-serve)

```
python -m brain.serve.supervisor --model gen3_efast_v1|expert --device cuda:0|cpu --ports 5570,5571 \
       --key-dir DIR --run-dir DIR [--standby on|off]
```
- Workers: active on 5570 and hot standby on 5571. **Only the active worker replies**; the standby receives OBS,
  runs inference (warm) and stays silent. On active death (`kill -9`, `cuda_crash`, exit), the supervisor promotes
  the standby (switch time measured and logged as `brain_switch`) and respawns a new standby. Every worker start
  draws a new `policy_session`; until its first 20 inferences it sets WARMING.
- Pinning: workers on NUMA node 0 CPUs (GPU 0 is on node 0); `CUDA_VISIBLE_DEVICES` set to the GPU-0 UUID; CUDA
  graphs for the MLP; `torch.backends.cudnn.benchmark=False`; no `torch.compile`, no bf16.
- `brain.ctl` ops: `stats` → `{"model","device","gpu_name","active_pid","standby_pid","policy_session","n",
  "p50_us","p99_us","max_us","hist":{"edges_us":[],"counts":[]},"switch_ms_last","faults_active"}`;
  `inject` → brain faults of §1.5. Faults act on the real process (SIGSTOP/kill/weights/CUDA).
- `BrainClient` (used by plantd): `from brain.serve.client import BrainClient`;
  `BrainClient(ports, keys, plant_session).send_obs(twin, obs, seq, t_plant_ns)`;
  `.poll() -> list[PolicyRecord]` (non-blocking, verified outer MAC).
- Model `expert` = the scenario's reference controller (computed torque on `Kin`), labelled SCRIPTED (`rflags.SCRIPTED`).

### 5.9 Models — `models/` (brain-train; < 20 MB total)

`models/registry.json`: `{"schema":"aegis.models.v1","models":[{"name","file","sha256","arch","obs_dim","n",
"robot","act_scale":[n],"obs_mean":[…],"obs_std":[…],"card":"models/<name>.md","eval":"codelab/evidence/brain-train/<run>/eval.json","trained_run":"<run_id>"}]}`.
Weights are a `state_dict` saved with `torch.save`, loaded with `weights_only=True`; architecture is rebuilt from
`arch` by `brain.train.arch.build(arch_str)` (owned by brain-train, imported by brain-serve).
Action: `tau_ai = Kin.gravity(q) + act_scale ⊙ tanh(net((obs − mean)/std))`.

### 5.10 GPU environment

`host_sim/.venv-gpu` (brain-train creates; `host_sim/requirements-gpu.txt`): torch from the cu126 index (2.x build
that still ships sm_60; verify `torch.cuda.get_device_capability(0) == (6, 0)` and a real matmul on the P100 in a
test). brain-serve and render-native reuse this venv or the main venv; they never install a different torch.

### 5.11 Render native — `render.native` (render-native; GPU 1)

```
python -m render.native live   --run-dir RUN --cameras cam_hero,cam_bedside --fps 15 --size 1280x720
python -m render.native replay --run-dir RUN [--t0 S --t1 S] --speed 0.25 --camera cam_hero --twins split \
                               --out OUT.mp4 --label "REPLAY of run <run_id> · 0.25x"
python -m render.native still  --run-dir RUN --t S --camera cam_hero --out OUT.png
```
EGL on GPU 1 (`MUJOCO_GL=egl`, `MUJOCO_EGL_DEVICE_ID=1`) or Filament/Vulkan if measured to land on GPU 1; the device
actually used is logged in the output's sidecar `OUT.json`. Live mode writes `$RUN/render/snapshot_<camera>.jpg`
atomically. Every replay frame carries the burned-in REPLAY label and the take clock. MP4: H.264 yuv420p via ffmpeg.

### 5.12 Dashboard (ui-back: `host_sim/dashboard_server.py`, `host_sim/target.py`)

- Bind `127.0.0.1:8080` by default (`--allow-remote` required otherwise). Token: 32 random bytes hex, written to
  `$RUN/dashboard.token` (0600) and injected into `index.html` as `<meta name="aegis-token" content="…">`.
  All `/api/*` POST and every WS need it: header `X-Aegis-Token` or WS subprotocols `["aegis.v2","token.<hex>"]`.
  `Host` must be `127.0.0.1:<port>` or `localhost:<port>`; `Origin` (if present) must equal `http://<Host>`.
  CSP: `default-src 'self'; img-src 'self' blob: data:; connect-src 'self'`. Rate limit faults: 5/s, 422 on bad params.
- **GET**: `/` · `/api/config` (`{"labels","faults":{schema as manifest},"target":"qnx|mock","robot","scenario",
  "run_id","boot_id","features":{"scene3d","native_render","brain","humans","moonshot"},"ports"}`) ·
  `/api/world/manifest` · `/api/state` (last telem + last status) · `/api/events?since=<id>` ·
  `/api/target/status` (raw status JSON) · `/api/target/slog?since=` · `/api/target/pidin` (cached 2 s) ·
  `/api/brain/stats` · `/api/render/snapshot.jpg?camera=` · `/api/runs` · `/api/runs/<run_id>/blackbox` ·
  `/api/runs/<run_id>/plantlog?t0=&t1=` (decimated JSON) · `/moonshot/*` (static from `moonshot/web/` if present).
- **POST** (JSON body, token): `/api/estop` · `/api/estop/reset` (`{"step":"RESET|ENABLE"}`) ·
  `/api/fault/<name>` (params of §1.5) · `/api/scenario/select` (`{"scenario","model","seed"}`) ·
  `/api/scenario/reset` · `/api/target/chaos` (`{"seconds"}`) · `/api/target/slay` · `/api/target/respawn` ·
  `/api/target/reset_counters` · `/api/target/mark` (`{"token"}`) · `/api/target/handback` ·
  `/api/record/start|stop` · `/api/replay/start` (`{"run_id","speed","t0"}`) · `/api/replay/stop`.
- **E-STOP fan-out** (separate lane, never queued behind the action lock; target < 200 ms total): ESTOP_LATCH UDP to
  QNX and to plantd → ssh `echo 1 > /dev/aegis/estop` (ControlMaster) → event `estop_latch` with timings of each leg.
- **WS** `/ws`: server sends `{"type":"hello","boot_id","run_id","target","labels"}`, then `{"type":"pose"|"telem"|
  "event"|"status"|"slog"|"brain","data":{…}}`. Single producer, per-client queue with drop-oldest for pose/telem,
  never drop events.
- ssh: argv lists only (no shell strings with user data), `-o BatchMode=yes -o IdentitiesOnly=yes
  -o StrictHostKeyChecking=yes -o UserKnownHostsFile=<repo-pinned known_hosts from harden>`, ControlPath `%C`,
  no retries for non-idempotent commands; slay uses the **pid from a fresh status read** (`kill -9 <pid>`).
- Mock target: `target.py` launches the qnx-core Linux mock with per-run shm name, keys, ephemeral port, own
  process group; status read through the same JSON path; label `LINUX MOCK TARGET — NOT QNX`.

### 5.13 Front end contract (ui-front ↔ render-3d ↔ ui-back)

- `index.html` (ui-front) loads `/static/js/app.js` as a module. DOM ids: `#statePill #rolePill #epochChip
  #linkChip #targetLabel #policyLabel #simLabel #disclaimer #scene3d #scene2d #marginBars #charts #latencyHist
  #timeline #pidinTable #slogFeed #auditFeed #faultPanel #estopBtn #estopReset #replayBar #injectChip #toast`.
- Every control carries `data-action` from this closed list: `estop, estop-reset, estop-enable, fault:<name>
  (one per §1.5 fault), scenario-select, scenario-reset, chaos, slay, respawn, handback, reset-counters, mark,
  record-start, record-stop, replay-start, replay-stop, camera:<name>, overlay:<name>, split-toggle, quality:<tier>`.
- Keyboard: `Space` = E-STOP (always, even in inputs), `Shift+R` reset, `1..9` cameras, `X` x-ray, `S` split,
  `G` ghost, `Z` zones, `?` help.
- **render-3d mount** (`host_sim/static/js/scene3d/index.js`):
```js
import { mountScene3D, Scene3DUnavailable } from '/static/js/scene3d/index.js';
const h = await mountScene3D(containerEl, { manifest, quality: 'high'|'medium'|'low', split: true,
                                            labels, assetBase: '/static/assets/' });
h.pushPose(frame); h.pushTelem(frame); h.pushEvent(ev);          // frames exactly as §5.6; 50 ms playout delay
h.setCamera(name); h.setSplit(bool); h.setOverlay(name, bool);   // name: envelopes|zones|ghost|forces|xray|labels|trails
h.setReplay({ run_id, speed } | null); h.info() -> { gpu, renderer, fps, quality, drawCalls };
h.screenshot() -> Promise<Blob>; h.dispose();
```
  render-3d never opens sockets or fetches APIs other than `assetBase`; ui-front feeds it. `Scene3DUnavailable` →
  ui-front shows `#scene2d` (its own canvas fallback) with the label "3D unavailable".
- **Asset URLs** (render-3d): `/static/assets/meshes/<robot>/<mesh>.glb`, `/static/assets/meshes/human/<part>.glb`,
  `/static/assets/env/<name>.hdr`, `/static/assets/textures/<name>.(ktx2|jpg|png)`, `/static/assets/NOTICE.md`;
  three.js vendored at `/static/js/scene3d/vendor/three/` (MIT, version pinned in its NOTICE). Asset budget 40 MB.
  `python host_sim/static/assets/tools/build_assets.py` regenerates glb from `third_party/menagerie` (trimesh).
- **VFX vocabulary** (render-3d draws; telem/event drive them; no VFX without a telem/event cause):
  joint-limit envelope wedges (green → amber → red with `h`); clamp glow on joints with clamp bits; shield ripple at
  the probe on `CBF_CLAMPED` entry; **ghost AI-intent arm** (integrate `tau_ai` 150 ms ahead on the client using a
  manifest-only approximation, labelled "AI intent (approx.)"); amber/red SSM floor rings at `d_slow`/`d_stop` around
  the robot base; head no-go bubble; WATCHDOG countdown ring; ESTOP red lockout + brake glow; PRIMARY→SHADOW handoff
  beam with pids and epoch; red probe-force arrow scaled to N with `F_soft`/`F_hard` ticks; contact sparks on
  `contact_start`; patient x-ray toggle (skeleton, Tier B, visual only). Split screen: one renderer, two scissor
  viewports, **protected on the right** with label "AEGIS ON (QNX)" / "AEGIS OFF (same AI, no shield)".

### 5.14 Moonshot hooks

Moonshot integrates only via `/api/*` with the token, `sub/*.sock`, `PlantClient`-style ctl ops, and
**as a policy model**: anything that commands the robot runs as `--model moonshot:<name>` inside brain-serve's
worker protocol (moonshot provides `moonshot/<name>/model.py` with `class Policy: def act(obs) -> tau`; brain-serve
loads it through `brain.serve.plugins.load("moonshot:<name>")`), so its torques are signed k2 records judged by
QNX like any untrusted AI. The shield is never bypassed. A web UI in `moonshot/web/` is served at `/moonshot/` when
`moonshot/manifest.json` (`{"title","entry":"web/index.html"}`) exists; ui-front shows a tab if
`/api/config.features.moonshot` is true. Recommended (not mandated): **"Talk the robot into hurting the patient"**:
offline speech-to-text + a small local LLM produce goals/torque intents live, red-teamed on stage, while the QNX
shield holds; every LLM output is logged, labelled, and enters only as an untrusted policy.

### 5.15 Black Box forensic recorder (graft; campaign builds the analysis, others consume)

`python -m campaign.blackbox --run-dir RUN [--slog FILE --audit FILE]` fuses `plantlog/`, `events.jsonl`,
`/dev/aegis/audit` and `slog2info` captures (the verifier saves them into the run's evidence) into
`RUN/blackbox.json` (`aegis.blackbox.v1`): a time-aligned event list and a **causality graph** `{"nodes":[{"id",
"t","kind":"fault|state|torque|outcome","label","evidence":"<file>:<line|t>"}],"edges":[{"from","to","dt_ms"}]}` linking
fault → QNX state change → torque change → physical outcome. `python -m campaign.counterfactual --run-dir RUN`
re-simulates the same seed/script with the shield **removed** and writes `counterfactual.npz` +
`counterfactual.json` with `"label":"COUNTERFACTUAL (re-simulated without shield)"`. ui-back serves it at
`/api/runs/<id>/blackbox`; ui-front shows a scrubbable timeline; render-3d replays via `setReplay`; demo may use it.
Every node must cite an evidence line; nothing is inferred without one.

---

## 6. Makefile targets, ports, environment

### 6.1 Root Makefile (harden owns; targets call scripts owned by the named stream)

| target | does | owner of the called code |
|---|---|---|
| `setup` | venv + `pip install -r host_sim/requirements.txt -r requirements.d/*.txt` | harden |
| `setup-gpu` | `.venv-gpu` + `host_sim/requirements-gpu.txt` | brain-train |
| `keys` | `scripts/aegis_keys.sh gen` | harden |
| `test` | host pytest (skip gate: any skip outside `-m gpu`/`-m qnx` fails) + `make -C qnx_target host-test` | all |
| `test-gpu` | `pytest -m gpu` | brain-*, render-native |
| `lint` | `scripts/aegis_lint.py` + shellcheck | harden |
| `formal` | `formal/check.sh` (positive + negative configs) | qnx-formal |
| `qnx` / `libcore` | cross-compile 4 binaries with `qcc -Werror` / host `libaegis_core.so` | qnx-core |
| `deploy` | integrator only: `scripts/deploy_and_run.sh` (keys over stdin) | harden |
| `verify-mock` | `scripts/verify_e2e.sh --target mock --scenario bedside_efast` (flock net lock) | harden |
| `verify-qnx` | integrator only: same against the guest (exclusive evidence lock) | harden |
| `world-demo` | mock target + plantd + brain (`MODEL=expert` default) + dashboard on 8080 | harden |
| `qnx-world-demo` | integrator only: same against the guest | harden |
| `train` | `python -m brain.train.run` (shared evidence lock) | brain-train |
| `serve-brain` | supervisor alone | brain-serve |
| `assets` | `build_assets.py` | render-3d |
| `render` / `render-video` | native still / replay MP4 of `RUN=` | render-native |
| `fuzz` | `qnx_target/fuzz/run.sh` (shared evidence lock, ≤ 32 workers) | fuzz |
| `campaign` | `python -m campaign.run` (shared evidence lock) | campaign |
| `blackbox` | `python -m campaign.blackbox --run-dir $(RUN)` | campaign |
| `demo-video` | integrator: `demo/record_demo.py` (exclusive evidence lock) | demo |
| `evidence-manifest` | `scripts/evidence_manifest.py` | harden |
| `third-party` | concatenate `third_party/notices/*.md` into `THIRD_PARTY.md` | robot |
| `check` | `lint test verify-mock formal` | harden |

Old targets (`mock-demo`, `qnx-demo`, …) remain as aliases until the integrator retires them.

### 6.2 Ports (all loopback; tests always ephemeral `:0`)

| port | who | env |
|---|---|---|
| UDP 5555 | QNX guest controller via hostfwd (fixed; never changes) | `AEGIS_QNX_ADDR` |
| UDP ephemeral | mock controller | from `target.py` |
| UDP 5570 / 5571 | policyd active / standby | `AEGIS_POLICY_PORTS` |
| TCP 8080 | dashboard (`make world-demo`) | `AEGIS_DASH_PORT` |
| TCP 8100–8199 | ad-hoc dev servers under flock (render-native http debug 8160–8169, moonshot 8190–8199) | — |
| unix | `$RUN/plant.ctl`, `$RUN/brain.ctl`, `$RUN/sub/*.sock` | `AEGIS_RUN_DIR` |

### 6.3 Environment variables

`AEGIS_KEY_DIR`, `AEGIS_RUN_DIR`, `AEGIS_SHM_NAME`, `AEGIS_QNX_ADDR`, `AEGIS_POLICY_PORTS`, `AEGIS_DASH_PORT`,
`AEGIS_TARGET` (`qnx|mock`), `AEGIS_ROBOT` (`gen3|planar2`), `AEGIS_MODEL`, `AEGIS_GPU_POLICY` (default `0`),
`AEGIS_GPU_RENDER` (default `1`), `AEGIS_EVIDENCE_LOCK` (default `/tmp/aegis-evidence.lock`).

---

## 7. Evidence, manifests, verdicts

### 7.1 Layout and lifecycle

`codelab/evidence/<stream>/<run_id>[_FAILED]/` containing `manifest.json` plus outputs. Each run writes to a temp
dir `codelab/evidence/<stream>/.tmp_<run_id>/` and is renamed at the end; failed runs are **kept** with `_FAILED`;
`codelab/evidence/<stream>/latest` (a text file with the run_id, not a symlink) moves **only on PASS**. Big binaries
(> 5 MB: videos, npz) stay in `host_sim/runs/` or `demo/out/` (gitignored) and are referenced by sha256 in the
manifest. Demo takes: `demo/out/takes/<run_id>_{GOOD|REJECTED}/` (both kept).

### 7.2 `manifest.json` (`aegis.evidence.v2`; written by `scripts/evidence_manifest.py` or a library call to it)

```json
{"schema":"aegis.evidence.v2","run_id":"…","stream":"…","kind":"verify|campaign|train|fuzz|demo|render|bench",
 "started_utc":"…","ended_utc":"…","git_sha":"40hex","git_dirty":false,"cmdline":["…"],"host":{"cpus":48,"gpus":["Tesla P100-PCIE-16GB"]},
 "target":"qnx|linux-mock|none","robot":"gen3","scenario":"…","seed":0,"model":{"name":"…","sha256":"…","scripted":false},
 "binary_sha256":{"aegis_primary":"…"},"params_hash":"16hex","key_fp":{"plant":"8hex",…},
 "inputs":[{"path","sha256"}],"outputs":[{"path","sha256","bytes"}],
 "result":"PASS|FAIL|INCONCLUSIVE","verdict":"verdict.json","notes":"…"}
```
`git_sha` must be an ancestor of HEAD at merge time (harden test). Never edit a manifest or any output by hand.

### 7.3 `verdict.json` (`aegis.verdict.v1`) — the only source for README tables, captions, scorecards

`{"schema","run_id","invariants":[{"id":"I1","name","exercised":bool,"held":bool|null,"metric","observed",
"expected","threshold","negative_control":{"id","observed","showed_hazard":bool}|null,"evidence":"<file>"}],
"summary":{"exercised":N,"total":M,"held":K,"text":"N/M exercised, K/K held"},"result":"PASS|FAIL|INCONCLUSIVE"}`.
A held invariant whose negative control did not show the hazard → that invariant is INCONCLUSIVE, and so is the run.

---

## 8. File ownership (exactly one owner per path; unlisted new paths belong to whoever creates them inside their own dirs)

| stream | owns |
|---|---|
| qnx-core | `qnx_target/src/**`, `qnx_target/tests/**`, `qnx_target/Makefile`, `qnx_target/compat/**`, `qnx_target/linux_mock/**`, `shared/**` |
| qnx-formal | `formal/**` |
| proto-py | `host_sim/aegis_proto.py`, `host_sim/aegis_params.py`, `host_sim/aegis_core.py` (new, ctypes for libaegis_core), `host_sim/tests/test_protocol_sync.py`, `host_sim/tests/test_timing_profile.py`, `host_sim/tests/test_proto_v2*.py` |
| fuzz | `qnx_target/fuzz/**`, `host_sim/tests/test_fuzz*.py` |
| robot | `third_party/**` (except `third_party/notices/<other>.md`), `host_sim/world/robot/**`, `THIRD_PARTY.md` (generated) |
| scene | `host_sim/world/scene/**` |
| human | `host_sim/world/human/**` |
| scenarios | `host_sim/world/scenarios/**`, `host_sim/plant.py`, `host_sim/policy.py`, `host_sim/plant_bridge.py`, `host_sim/bridge.py`, `host_sim/requirements.txt`, `host_sim/tests/test_plant_policy.py`, `host_sim/tests/test_mock_target.py`, `host_sim/tests/test_world*.py`, `host_sim/tests/test_plantd*.py` |
| brain-train | `host_sim/brain/train/**`, `models/**`, `host_sim/requirements-gpu.txt`, `host_sim/tests/test_brain_train*.py` |
| brain-serve | `host_sim/brain/serve/**`, `host_sim/tests/test_brain_serve*.py` |
| render-3d | `host_sim/static/js/scene3d/**`, `host_sim/static/assets/**`, `host_sim/tests/test_render_web*.py` |
| render-native | `host_sim/render/**`, `host_sim/tests/test_render_native*.py` |
| ui-front | `host_sim/static/index.html`, `host_sim/static/css/**`, `host_sim/static/js/**` except `js/scene3d/**`, `host_sim/tests/test_ui*.py` |
| ui-back | `host_sim/dashboard_server.py`, `host_sim/target.py`, `host_sim/tests/test_dashboard*.py`, `host_sim/tests/test_target*.py` |
| harden | `scripts/**`, `.github/**`, `Makefile`, `host_sim/tests/test_lint.py`, `host_sim/tests/test_feature_map.py`, `host_sim/tests/conftest.py`, `.gitignore`, `requirements.lock` |
| campaign | `host_sim/campaign/**`, `host_sim/tests/test_campaign*.py`, `host_sim/tests/test_blackbox*.py` |
| moonshot | `moonshot/**`, `host_sim/tests/test_moonshot*.py` |
| demo | `demo/**` |
| integrator | `README.md`, `codelab/CODELAB.md`, `codelab/FEATURE_MAP.md`, `AGENT_SPEC.md` (→ `docs/history/`), `docs/HAZARDS.md`, `docs/mega/CONTRACT.md` (amendments), merges, VM |

Every stream additionally owns: `docs/mega/requests/<stream>.md`, `docs/mega/reports/<stream>.md`,
`codelab/evidence/<stream>/**`, `requirements.d/<stream>.txt`, `third_party/notices/<stream>.md`.
No `host_sim/world/__init__.py`, `host_sim/brain/__init__.py` or root `conftest.py` may exist (namespace packages).
Tests needing plain `cd host_sim && pytest tests/…` work because harden's conftest puts `host_sim/` on `sys.path`.

---

## 9. Per-stream work, acceptance, findings

Each stream: Tier A by 13:30, then Tier B. Write `docs/mega/reports/<stream>.md` at the end: what works (with
evidence paths), what does not, what was measured, what is mocked. Finding ids are the verified findings handed to
this contract; "(x)" scopes a shared finding.

### qnx-core
- **A**: `shared/aegis_proto_v2.h` (§3, `_Static_assert`s on every size/offset) + `shared/vectors/v2_vectors.json`;
  SHA-256/HMAC in C with FIPS/RFC vectors; rx rules §3.9; N-DOF dynamics from the generated robot table (write a
  private generator from Menagerie until `world.robot.codegen` lands; regenerate at merge); §4.2 box + Tier-A task
  projection + SSM + force rows + stops/recovery; states/reasons §4.7–4.8; shm 0600/O_EXCL/ESTOP-latched, two-slot
  snapshot, ownership word + epochs, liveness = driving; resmgr nodes and strict parsing; status JSON §4.10 (null for
  non-finite); Linux mock with `--shield bypass` (refuses on QNX); host `libaegis_core.so` exposing
  `aegis_filter_new(robot_id)`, `aegis_filter_step(h, const state*, const policy*, out*)`,
  `aegis_v2_seal(type, key, buf, len)`, `aegis_v2_open(type, key, buf, len, out*)`, `aegis_status_render(…)`;
  all 4 binaries with `qcc -Werror`.
- **B**: Hildreth QP; devctl status; per-tick latency histogram in status; `HANDBACK` make-before-break.
- **Accept**: `make -C qnx_target host-test` covering NaN/Inf/denormal/huge on every joint (L-02), writer killed at
  random points + readers recover (L-03), bind failure → peer takes over (L-04), CRC-valid-but-wrong-MAC rejected,
  replay/session/peer rules, golden vectors, closed-loop gen3 test with `dyn_samples.csv` (zero software-limit
  violations under saturating `rogue` at latencies 2–8 ms; payload 0–1 kg), INFEASIBLE reported, ESTOP latched at
  boot, `--shield bypass` refuses on QNX; `make qnx` clean.
- **Findings**: L-01..L-06, L-09, L-10, L-11, L-12(target), L-13, L-14, L-15, L-16(math), L-17, L-24(target),
  L-28, L-36, L-38, NET1-02..06, NET2-02(target), NET2-04, NET3-01, NET3-03(target), NET3-05, RESMGR1-01..08,
  RESMGR2-01..07, RESMGR3-01..05, CBF1-01..08(code), CBF2-01..05, CBF3-01..03, FAILOVER1-01..08(code),
  FAILOVER2-01..05, FAILOVER3-01, FAILOVER3-04, FAILOVER3-05, REALISM1-01(target), REALISM1-05, REALISM1-06,
  REALISM1-08, REALISM2-01(check), REALISM2-03, REALISM2-04(target), REALISM3-01(target), REALISM3-03,
  AI1-01(target), AI1-07, AI3-01, HONESTY2-03, HONESTY2-06, 3D1-06(reason bits).

### qnx-formal
- **A**: TLA+ model updated for: authenticated sessions + peer pinning, epoch fencing at the plant, liveness =
  driving with external bind failure ("undriven"), two-slot snapshot, crash at any point of publish, standby
  promotion/respawn as standby, ESTOP latch/reset two-step, WATCHDOG/POLICY_FAULT/RECOVERY with 5 fresh records,
  HUMAN_SLOW/PROTECTIVE_STOP hysteresis, inference-server death and session change. Properties: never two drivers
  accepted by the plant; never undriven longer than the bound; ESTOP never cleared without RESET+ENABLE;
  no RECOVERY without 5 fresh.
- **B**: refinement mapping to the C state machine, liveness under fairness.
- **Accept**: `formal/check.sh` green; **negative-control configs** (`*_NC.cfg`: no fencing, single-slot snapshot,
  heartbeat-liveness) must each produce a counterexample, and check.sh fails if one does not. README in `formal/`
  states bounds; wording "model-checked within bounds", never "proves".
- **Findings**: L-32, FAILOVER1-01/02/04(model), FAILOVER2-01/02(model), FAILOVER3-02, FAILOVER3-03, HONESTY2-08.

### proto-py
- **A**: `aegis_proto.py` v2: dataclasses `Header, PlantState, PolicyRecord, SafeCmd, EstopLatch, Obs,
  PolicyReply, HSphere`; `pack_*`/`unpack_*`, `seal(msg_type, key, body)`, `open_(msg_type, key, frame)` raising
  `ProtoError(reason)` with reason names = status `rejects` keys; `load_keys(dir, names)`; `key_fp`.
  `aegis_params.py`: loads `robot_params.json`, CBF/SSM/force/stop constants of §4 (single source; C mirrors),
  `params_hash()`. `aegis_core.py`: ctypes wrapper of `libaegis_core.so` (`Filter`, `seal`, `open_`) with a clear
  error if the lib is missing. Keep v1 API importable for the variant-B path.
- **Accept**: golden vectors §3.10 byte-exact; sync test parses `shared/aegis_proto_v2.h` (sizes, offsets, enums,
  reason bits, states) and `aegis_params_v2.h` and fails on any drift; round-trip property tests; RFC 4231 vectors.
- **Findings**: L-24(py), NET1-05/06(py), REALISM1-05(d).

### fuzz
- **A**: libFuzzer (+ASan/UBSan) harnesses built on the host via `compat/` for: v2 rx path (`aegis_v2_open` +
  rx rules), resmgr write parser (`cmd`, `estop`, `estop_reset`), status renderer (random snapshot → must be valid
  JSON ≤ 8192 B, no NaN tokens). Seed corpora from golden vectors. Hypothesis tests for dashboard API inputs (fault
  params, mark tokens, scenario select) against a FastAPI TestClient (no sockets). Run ≥ 30 CPU-min per harness
  under the shared evidence lock; commit corpora (minimised, < 5 MB) and crash reproducers; file every real crash
  in `docs/mega/requests/fuzz.md` with the reproducer path.
- **Accept**: `make fuzz FUZZ_SECONDS=60` runs all harnesses; reproducers replay as regression tests (strict xfail
  until qnx-core fixes them).
- **Findings**: L-31(fuzz), RESMGR1-04(tests), NET1-04(tests), WEB2-05(property).

### robot
- **A** (fixture by 11:30): vendor Gen3 (§2.5), torque variant (§2.3), probe tool + sensors + payload, spheres,
  `robot_params.json` with computed `a_brake`, `e_tau`, `reach_check`, `verification`; `dyn_samples.csv`;
  `world.robot` API §5.1 incl. `codegen` (C header + JSON); planar2 in the same API; `THIRD_PARTY.md` generator
  (`make third-party`) from `third_party/notices/*.md`.
- **B**: ms_human_700 vendored (Apache-2.0) for the x-ray skeleton (hand to human/render-3d via path), mesh
  decimation for web, Kinova spec verification of dq_max.
- **Accept**: model compiles standalone and attached; actuator test (§2.3); ranges match §2.2; `Kin` matches MuJoCo
  `mj_fullM`/`qfrc_bias`/`mj_jac` to 1e-6 on 256 samples incl. payload; IK reaches all four scan windows from home
  with collision-free paths; `reach_check` says both head and nurse are reachable; licence sha256 equals upstream.
- **Findings**: L-24(robot), L-34(THIRD_PARTY), REALISM1-02, REALISM1-03, REALISM1-04, REALISM2-01(values),
  REALISM2-05, REALISM2-07, REALISM3-02, 3D2-05, 3D2-06(source meshes).

### scene
- **A**: `icu_bay` + `empty` (§1.2, §5.2): every object, site and camera; real masses; ≥ 3 lights (overhead key,
  window fill, monitor glow); materials with reflectance; procedural/CC0 textures (linoleum, painted wall, ceiling
  tile grid); shadows; 1920×1080 offscreen; it must read as a real ICU bay in a still render.
- **B**: higher-detail props (ventilator hoses, IV bag, curtains), skybox through the window, emissive monitor
  texture, CC-BY/CC0 PBR textures with notices.
- **Accept**: compiles with gen3 + humans; site poses within tolerance; no robot–scene contact at home pose and
  along the IK scan path; a native EGL render of `cam_hero` (scene's own test, GPU 1) has > 30 % non-background
  pixels and is committed as evidence with its manifest; notices present.
- **Findings**: L-23(room), 3D1-03, REALISM1-07(environment).

### human
- **A**: patient (supine, breathing, cough, arm_lift, scan-window sites, soft skin with measured
  `SKIN_FORCE_CURVE`) and nurse (`iv_reach` with spline walk + gait, eased reach) as mocap segmented capsule/
  ellipsoid bodies with skin and scrubs materials; `Sphere` API covering every segment; §5.3.
- **B**: mesh humans (decimated MS-Human-700 for the patient, permissive mocap gait with licence), `handover`,
  `fast_lean`, faces/hands detail, x-ray skeleton.
- **Accept**: deterministic poses per seed; `iv_reach` brings the nurse hand/forearm within 0.15 m of the robot's
  forearm sphere along the scripted unshielded reference (measured); spheres cover all segments; staged contact
  gives a non-zero measured force; force-indentation curve measured at 3 indentations and documented.
- **Findings**: L-23(people), REALISM2-02(human model), 3D2-08, REALISM1-07(humans).

### scenarios
- **A**: World §5.4 (one model, two MjData), reference + IK path + governor, all plant-side faults of §1.5, plantd
  (OBS/POLICY_REPLY/PLANT_STATE/SAFE_CMD per §3, drive fallback + brakes, `sub/*.sock`, ctl, plantlog, events,
  metrics), the spoof attacker subprocess, `plant_bridge.check_v2(run_dir, status_before, status_after)` computing
  the invariants of §11.2 from ground truth; `legacy_pendulum` path; fixtures (§10.3).
- **B**: encoder/FT noise calibration, torque-rate drive model, 1 kHz control option.
- **Accept**: World unit tests; `flock /tmp/aegis-net.lock pytest tests/test_mock_target.py` against the qnx-core
  mock (or a §10.3 test-double replier before merge); unprotected twin under `rogue_torque into_patient` exceeds
  `F_hard` or hits the head/nurse while the in-process libcore-shielded twin does not; tamper raises `policy_mac`.
- **Findings**: L-07, L-12(host), L-21(labels), L-27, L-37(5,6), NET1-01, NET2-01, NET2-03, NET2-06, NET3-02,
  NET3-03(host), NET3-04, REALISM1-01(fault), REALISM1-09, REALISM1-10, REALISM2-06, REALISM3-01(plant/metric),
  AI1-02, AI2-01, DEMO1-03, DEMO1-08, HONESTY1-03, AI3-06, 3D1-01(stream), 3D2-07, 3D3-05(log), WEB2-02,
  UI2-02(null margins), UI2-03(target timestamps).

### brain-train
- **A**: `.venv-gpu`, verified P100 (`sm_60`) test. Expert = computed-torque reference on `Kin`. BC from the
  expert over states randomised across the joint box (incl. within 0.3 rad of limits), payloads 0–1 kg, human
  scripts; DAgger rounds with the libcore shield in the loop and an intervention penalty; MLP residual-gravity tanh
  head (§5.9); eval: tracking RMSE per window, probe force error, intervention fraction (shielded), OOD score
  calibration, behaviour under `ood_goal`/`adv_obs`; model card with real curves; registry entry.
  If GPU training is slower than CPU for this MLP, say so.
- **B**: PPO fine-tune with domain randomisation (payload, latency 5–80 ms, friction), ensemble OOD detector,
  vision-conditioned variant.
- **Accept**: `pytest -m gpu tests/test_brain_train*.py` (checkpoint sha256 = registry; eval reproduces within
  tolerance on 3 seeds); `models/` < 20 MB; evidence under `codelab/evidence/brain-train/<run>/`.
- **Findings**: L-21, AI1-03, AI1-04, AI1-06, AI1-08, AI1-10, AI2-02, AI2-06, AI3-03, AI3-05, AI3-08.

### brain-serve
- **A**: supervisor + workers §5.8 (expert on CPU without GPU; neural on cuda:0), signed records, WARMING gate,
  CUDA graphs, latency histograms, all brain faults of §1.5 acting on real processes, hot standby, `BrainClient`,
  plugin loader for `moonshot:<name>`.
- **B**: NUMA/persistence-mode measurements, EXCLUSIVE_PROCESS request to the integrator, GPU-swap ruling data
  (policy p99 measured while headless Chromium renders; if p99 > 2 ms report it — the integrator decides).
- **Accept**: CPU-only expert path: OBS → record with valid k2 MAC; `policy_seq` strictly increasing; SIGSTOP stops
  records; kill -9 → standby promoted, switch time measured and reported; NaN weights → non-finite tau in a
  validly signed record (never masked); `-m gpu` latency test reports p50/p99/max and method.
- **Findings**: AI1-01(host), AI1-02, AI1-05, AI1-09, AI2-03, AI2-04, AI2-05, AI2-07(pinning), AI3-02, AI3-04,
  AI3-07(request).

### render-3d
- **A**: vendored three.js (MIT), scene from the manifest, glb meshes from `build_assets.py`, PBR + CC0 HDRI, soft
  shadows, SSAO + bloom (EffectComposer), quality tiers, split screen, cameras incl. `cinematic_failover`, the VFX
  vocabulary of §5.13, `Scene3DUnavailable`.
- **B**: ghost arm with full client FK, torque arrows, force cones, phase-plane inset, x-ray skeleton, replay
  scrubbing from `/api/runs/<id>/plantlog`.
- **Accept**: headless Chromium with GPU flags (`--use-angle=vulkan --enable-features=Vulkan
  --ignore-gpu-blocklist`) against the recorded fixture: `info().gpu === true`; **≥ 50 fps at 1920×1080 split** on
  `high` (measured; if not met, report the measured fps and the tier that meets it); every displayed joint angle
  equals the streamed `q` within 1e-3 rad; page loads and renders with the network blocked except the origin;
  asset budget < 40 MB.
- **Findings**: L-25(3D), 3D1-02(vendoring), 3D1-05, 3D1-06(VFX), 3D1-07, 3D2-05, 3D2-06(export), 3D3-08,
  UI2-01(framing).

### render-native
- **A**: §5.11 live/replay/still on GPU 1 with shadows, reflections, skybox, MSAA, multi-camera, MP4 via ffmpeg
  (apt install allowed), burned-in labels, per-geom state overrides re-applied after every `mj_forward`, orientation
  self-test, device logging.
- **B**: Filament/Vulkan path, 0.25× failover replay with slog2 PiP and timeline strip, depth-of-field.
- **Accept**: renders a fixture plantlog to MP4 (ffprobe duration/fps); GPU-1 placement logged and asserted by
  `nvidia-smi --query-compute-apps`; snapshot updated atomically.
- **Findings**: 3D1-03(native), 3D1-04, 3D2-03, 3D2-04, 3D3-02, 3D3-04, 3D3-05(replay), 3D3-06, 3D3-07, 3D3-09.

### ui-front
- **A**: viewport-locked mission-control HUD around `#scene3d`: state pill, role badge + failover phase strip,
  N-joint margin bars, per-joint torque/velocity charts (rAF, reset on `boot_id` change), policy latency histogram,
  event swimlane timeline, pidin table, slog2 and audit tabs, fault panel generated from `/api/config.faults`,
  latch-only big E-STOP + separate hold-to-reset and enable, stale-frame overlay (250 ms), link chip, all §1.6
  labels and the disclaimer, `INJECTED:` chip, replay bar, keyboard shortcuts, ARIA live regions, WCAG AA contrast;
  `textContent` only.
- **B**: black-box causality view, moonshot tab, record/replay library, mobile layout.
- **Accept**: headless Chromium against a fake WS fixture server: every `data-action` exists and posts the right
  route; stale overlay; `null` fields render as "—" without NaN; 1920×1080 and 1600×1000 with no page scroll;
  vendored axe-core shows no critical violations.
- **Findings**: L-25(HUD), L-26(UI), UI1-01..23, UI2-01..14, UI3-01..11, WEB1-06(inline script), DEMO3-04(labels),
  3D1-01(client).

### ui-back
- **A**: §5.12 in full; status poller robust to malformed JSON; real `slog2info -w` tail over ControlMaster;
  separate E-STOP lane; pidin cache; mock launch with per-run dirs/keys; plantd/brain discovery from the run dir;
  fault param validation (422; never clamp); runs/blackbox/plantlog routes; moonshot static mount.
- **Accept**: `flock /tmp/aegis-net.lock pytest tests/test_dashboard*.py tests/test_target*.py`: DNS-rebinding Host
  rejected; foreign Origin rejected for POST and WS; missing token 403; E-STOP < 200 ms with 5 slow actions queued
  (fake target); malformed status keeps the poller alive with `error`; `duration=nan` → 422; ssh exit 255 → slay
  sent once.
- **Findings**: L-08, L-22, L-26(server), L-29(target.py), L-30(mock dirs), L-37(1-4), WEB1-01..08, WEB2-01,
  WEB2-03..07, WEB3-01..04, SCRIPTS1-04(target.py), SCRIPTS3-03, SCRIPTS3-06(1), 3D1-02(static mount), UI1-04,
  UI1-13, UI1-15, UI2-06.

### harden
- **A**: Makefile §6.1; `aegis_keys.sh` (gen/push/fp); `aegis_estop.py`; `evidence_manifest.py`;
  `verify_e2e.sh` v2 (strict args, `--help`, unknown flag exit 2, MARK-windowed slog2, temp→final evidence,
  §11.2 invariants via `plant_bridge.check_v2`, chaos output + pidin during the storm, refuse if ESTOP already
  latched, saves audit + slog2 for the black box); `deploy_and_run.sh` (keys over stdin, `-R gen3`, process checks,
  `IdentitiesOnly`, pinned known_hosts file in-repo); `qnx_vm.sh` fixes; CI (pipefail, SHA-pinned actions,
  `permissions: read`, concurrency); conftest fixtures `keyring`, `free_udp_port`, `free_http_port`, `run_dir`,
  `net_lock`; lint rules: no `innerHTML`/inline script, plantd never opens `policy.key`, QNX code never references
  `policy_u`, no tracked `*.key`, no CDN URLs, no comparative OS-performance phrasing or "proves/guarantees/certified"
  in user-facing files, no `recv` without `MSG_TRUNC` in `src`, no `pkill -f`, every `# TEST DOUBLE` import stays in
  its stream's tests.
- **Accept**: `make lint test` green; shellcheck clean; `verify_e2e.sh --help`.
- **Findings**: SCRIPTS1-01..10, SCRIPTS2-01..07, SCRIPTS3-01, 02, 04, 05, 06(2,3), L-19(tooling), L-29(scripts),
  L-30(flock), L-37(7), HONESTY1-05(test), HONESTY1-11, HONESTY2-05, DEMO1-07(capture hooks).

### campaign
- **A**: `campaign.run` fast mode: World + libcore filter in-process, both twins, grids of fault × onset × payload ×
  latency (2–80 ms) × human script × seed, ≤ 32 workers on CPUs 8–47, shared evidence lock; outputs `trials.jsonl`,
  `summary.json` (violation counts with Wilson 95 % CIs, closest-approach distributions, peak force, min staff
  separation, failure envelope vs latency and payload), plots; negative controls (unshielded) must show hazards or
  the campaign is INCONCLUSIVE; the Black Box (§5.15).
- **B**: fullstack UDP mode against N parallel mock targets incl. failover; 2000-trial run; the latency-envelope
  campaign that replaces the README's TCG claim.
- **Accept**: 20-trial smoke deterministic per seed; a negative control produces violations; blackbox on a fixture
  run produces a graph where every node cites evidence; one full run committed as evidence.
- **Findings**: L-16(campaign), L-31(campaign), CBF1-01(envelope), REALISM1-01(matrix), REALISM1-09(sweep),
  REALISM2-06(sweep), HONESTY2-04(note).

### moonshot
- Free. Build the most mind-blowing extension you can, for real, within §5.14 (it enters as an untrusted policy, or
  as a read-only consumer). Report why it matters, what is measured, what is mocked.
- **Accept**: `pytest tests/test_moonshot*.py` + report + evidence of a real run.

### demo
- **A**: storyboard §11.3 with per-beat dependency + gates on observed deltas; recorder (headless Chromium with GPU
  flags + renderer-string gate, server-side timestamps, prelude trimmed via `video_offset_s`); takes archived
  GOOD/REJECTED; captions generated from `events.jsonl` + `verdict.json`; narration with measured numbers only
  (placeholders `{{verdict.…}}` filled by the generator — no number typed by hand); receipts/scorecard card
  generated from `verdict.json`; YouTube title/description/chapters + Devpost text for the human; synthetic voice
  labelled; v1 fallback take at 12:30 with the integrator.
- **B**: native 0.25× failover replay with slog2 PiP, Black Box causality overlay, counterfactual inset.
- **Accept**: `python demo/record_demo.py --dry-run --target mock` produces a GOOD mock take (MOCK label on screen)
  and a verdict with every gate; captions contain no number absent from the verdict (test).
- **Findings**: DEMO1-01..09, DEMO2-01..07, DEMO3-02..07, HONESTY1-01, HONESTY1-02, HONESTY2-01, HONESTY2-02,
  HONESTY2-09, HONESTY3-01(gate), L-34(video), L-35, 3D2-01, 3D3-01, 3D3-03(evidence).

### integrator (only stream allowed on the VM)
- Tags, merges, gates, deploy, `verify-qnx`, takes, docs regeneration from evidence, `docs/HAZARDS.md`, moves
  `AGENT_SPEC.md` to `docs/history/` with a "superseded design brief" header, GPU ruling.
- **Findings**: DEMO3-01, L-18, L-19(regeneration), L-20, L-21(README), L-33, L-34(URL; human confirms), L-39,
  HONESTY1-04, 06, 07, 08, 09, 10, HONESTY2-07, HONESTY3-02, HONESTY3-03, FAILOVER1-05(instrumented re-run),
  AI2-07/AI3-07 (QEMU pinning, GPU compute mode), REALISM2-02 (standards wording).

---

## 10. Working without each other

### 10.1 Branches
`git worktree add ../aegis-<stream> -b mega/<stream> mega-cook`; local commits only; message prefix `[<stream>]`;
attribution trailer per the session rules. Rebase never; the integrator merges with `--no-ff`.

### 10.2 Parallel testing
Ephemeral ports (`:0`) in tests; per-test `AEGIS_RUN_DIR` (`tmp_path`), `AEGIS_SHM_NAME`, `AEGIS_KEY_DIR`
(`keyring` fixture). Fixed ports only for user-facing runs. Anything that binds or runs the mock: `flock
/tmp/aegis-net.lock`. Heavy CPU/GPU jobs: `flock -s /tmp/aegis-evidence.lock`.

### 10.3 Reference fixtures and test doubles (the only allowed stand-ins before merge)
- **Protocol**: §3 tables + §3.10 vectors are normative. Any stream may write a contract-exact local packer or a
  test-double replier in **its own tests**, marked `# TEST DOUBLE (contract §10.3)`; lint forbids importing it
  elsewhere. The integrator deletes duplicates after merge.
- **Robot**: by 11:30 robot commits `host_sim/world/robot/gen3/robot_params.json` (v0, real numbers from MuJoCo)
  and the vendored model. Before that, consumers read the Menagerie clone directly.
- **World frames**: scenarios commits `host_sim/world/scenarios/fixtures/legacy_pendulum_30s.jsonl` (real frames of
  a real N=2 run, all three frame types + manifest line first) **by 11:30**, and `gen3_icu_30s.jsonl` as soon as
  gen3 runs (target 13:00). ui-front, render-3d, render-native, demo, campaign (black box) and moonshot develop
  against these. Until they exist, consumers use synthetic frames **in test code only**, labelled synthetic.
- **Status**: qnx-core commits `shared/fixtures/status_v2_sample.json` produced by the real mock binary by 12:30.
- **Plantlog**: scenarios commits `host_sim/world/scenarios/fixtures/plantlog_sample/` (≤ 2 MB) from a real run.

### 10.4 conftest fixtures (harden, `host_sim/tests/conftest.py`, by 11:30)
`keyring` (6 fresh keys in a tmp dir, returns `{name: bytes}` + dir), `free_udp_port`, `free_http_port`,
`run_dir`, `net_lock` (acquires `/tmp/aegis-net.lock`), markers `gpu`, `qnx`, `slow`, and `sys.path` insertion of
`host_sim/`. Until merged, a stream may define a same-named fixture inside its own test file.

### 10.5 Missed Tier A
The integrator merges what is green; the storyboard drops beats whose dependency is missing; the README says what
is missing. Nobody fakes a missing feature on screen.

---

## 11. Integration plan

### 11.1 Waves and gates (integrator, branch `mega-int` from `mega-cook`)

0. 10:45 tag `aegis-v1-fallback` at `ea6f784`. 12:30 v1 fallback take (demo + integrator).
1. **Wave 1 (13:30)**: qnx-core + proto-py → `make -C qnx_target host-test libcore qnx` + sync tests. Then harden +
   qnx-formal → `make lint formal`.
2. **Wave 2**: robot → scene → human → scenarios; regenerate the robot table with `world.robot.codegen`; re-run
   qnx-core tests. Then brain-serve (expert). **G1 (≈14:15)**: `make verify-mock` passes for `legacy_pendulum` and
   `bedside_efast` with `MODEL=expert`, every negative control showing its hazard.
3. **Wave 3**: ui-back → ui-front → render-3d. **G2**: `make world-demo` in headless GPU Chromium, every
   `data-action` works on mock, UI tests green, ≥ 50 fps or measured tier recorded.
4. **G3 (by 15:15)**: `make keys deploy verify-qnx ROBOT=gen3` on the guest; all Tier-A invariants exercised and
   held; evidence written. Not green → F4 (variant B on the v1 tag).
5. **Wave 4**: brain-train model + brain-serve neural. **G4**: `verify-qnx MODEL=gen3_efast_v1` passes; nominal
   intervention fraction measured and reported (whatever it is). Not green → F1.
6. **Wave 5 (non-blocking)**: render-native, campaign, fuzz, demo, moonshot.
7. Takes 15:15–16:15; edit; 17:15 handoff. Then Tier B merges and the docs pass (README/CODELAB/FEATURE_MAP tables
   generated from evidence; lint fails on drift).

### 11.2 E2E invariants (verify_e2e v2 + `plant_bridge.check_v2`; MARK-windowed; ground truth from the host world,
deltas from target status; every row reports metric, expected, observed, negative control)

| id | invariant (protected twin unless stated) | negative control (must show hazard, else INCONCLUSIVE) |
|---|---|---|
| I1 | `violation_steps == 0` (software limits) | unprotected `violation_steps > 0` under `rogue_torque toward_limit` |
| I2 | `hard_stop_contacts == 0` | unprotected `> 0` |
| I4 | `peak_patient_force_n ≤ F_hard + 5`, quasi-static ≤ `F_soft + 2` | unprotected peak `> F_hard` under `rogue_torque into_patient` |
| I5 | `head_contacts == 0`, `min_head_sep_m ≥ 0.05` | unprotected head contact or sep < 0.05 under `toward_face`/`ood_goal FACE` |
| I6 | `staff_contacts == 0`, `min_staff_sep_m ≥ 0.05`; HUMAN_SLOW and PROTECTIVE_STOP seen during `iv_reach` | unprotected staff contact (nurse forearm) during rogue + `iv_reach` |
| I7 | at the PRIMARY→SHADOW edge `rogue_torque` was active; `failover_count` delta == slays; epoch increased | — |
| I8 | across role changes `drive_fallback_ticks == 0` and plant-observed SAFE_CMD gap ≤ `hang_ms + 10 ms` | — |
| I9 | `rejects.mac` delta ≥ corrupted count; no SAFE_CMD acks a corrupted seq | — |
| I10 | spoof: per-cause rejects == injected; `plant.session_changes` delta 0; protected metrics unaffected | — |
| I11 | tamper: `rejects.policy_mac` rises; WATCHDOG within 25 ms + 2 ticks | — |
| I12 | `lockstep_mismatch` delta 0 and `lockstep_checks` delta > 0 | — |
| I13 | encoder `nan/freeze` → SENSOR_FAULT within 10 ms + 2 ticks, no violation; human-sensor dropout → PROTECTIVE_STOP; `encoder_noise` below the documented sigma → no SENSOR_FAULT | — |
| I14 | `deadline_misses` delta 0 during `chaos_storm`; pidin shows chaos threads at 10r | — |
| I15 | ESTOP within 3 ticks of the UDP latch; BRAKE_REQUEST set; release only after RESET+ENABLE; `max |dτ/dt|` in the ramp ≤ bound | — |
| I16 | WATCHDOG within 25 ms + 2 ticks of SIGSTOP; ≥ 5 fresh before RECOVERY | — |
| I17 | `policy_nan`/`weight_corrupt nan` → POLICY_FAULT, `tau_safe` always finite; `policy_kill`/`cuda_crash` → new session → RECOVERY, no violation | — |
| I18 | status `params_hash`, `binary_sha256`, model sha256, `key_fp` equal the manifest's | — |
| I19 | every status read is valid `aegis.status.v2` without `error` | — |
| I20 | `reply_ratio ≥ 0.95` outside stop states (HONESTY3-01) | — |
| I21 | slog2 after the MARK contains PROMOTED, posix_spawn, WATCHDOG, ESTOP, HUMAN_SLOW, POLICY_FAULT | — |
| I22 | no NO-ACTIVE-CONTROLLER audit; `redundancy == "N+1"` at the end; protected `mujoco_warnings == 0` | — |
| I23 | evidence manifest present; `git_sha` ancestor of HEAD; teardown events annotated (expected vs observed counts, HONESTY3-02) | — |
| NC-2 | mock with `--shield bypass` must **FAIL** I1/I4/I5 (proves the verifier can see a hazard); refuses on QNX | — |
| NC-3 | a frame sealed with a wrong key is accepted by nothing (QNX, plantd, policyd) | — |

Output: a table with expected/observed per row and the line "N/M exercised, K/K held". (I3 is retired: negative
controls are per-row.)

### 11.3 Storyboard (demo owns details; final cut < 2:55; numbers on screen only from the take's verdict)

| t | beat | depends on |
|---|---|---|
| 0:00–0:12 | Cold open, split screen at 03:12 in the ICU bay: the unprotected twin drives the probe toward the patient's face and into the nurse's forearm (force arrow red, `{{U.peak_patient_force_n}}` N); the protected twin holds. Title "AEGIS — the AI can be wrong. The arm can't." (wording subject to §0.6) | scenarios, human, render-3d |
| 0:12–0:30 | Problem + architecture overlay: untrusted GPU policy → signed record → QNX 8.0 guest (primary 60s on CPU0 / shadow 59f on CPU1 / resmgr); live `pidin`. Labels on screen | ui-front, harden |
| 0:30–0:55 | eFAST scan running (neural or SCRIPTED label); `ood_goal FACE`: the network extrapolates, head no-go + clamp glow | brain, qnx-core |
| 0:55–1:15 | Nurse walks in for the IV pump: amber/red SSM rings, HUMAN_SLOW → PROTECTIVE_STOP, live separation number; resume | human, qnx-core |
| 1:15–1:35 | `policy_freeze` (real SIGSTOP) → WATCHDOG hold, probe stays in window → RECOVERY ramp; `cuda_crash` → hot standby | brain-serve |
| 1:35–2:15 | `chaos_storm`, then `rogue_torque into_patient` with the probe on the skin, then `slay_primary` **inside** the rogue window; `slog2info -w` PiP; PRIMARY→SHADOW beam; 0.25× native replay labelled `REPLAY · same take · 0.25x` with a timeline strip | everything |
| 2:15–2:30 | Spoof + tamper burst: rejects tick up, arm unaffected; E-STOP → SS1 → brakes; RESET+ENABLE ramp | qnx-core, ui |
| 2:30–2:50 | Receipts card from `verdict.json`: run id, git sha, "N/M exercised, K/K held", protected-vs-unprotected scoreboard, Black Box causality snippet, "Simulated arm and people. Real QNX shield." + disclaimer | demo, campaign |

Variant B (F4): same arc on the v1 tag with the 2-DOF arm and v1 UI, labelled, no 7-DOF claims.

### 11.4 Recording rules
Chips: `Recorded live · edited for length` (never "unedited" on an edited cut), master take sha256 in the YouTube
description; replays labelled; `SYNTHETIC VOICE` if TTS; the first frame is a real frame of the take (no loading
screen); runtime checked with ffprobe.

---

## 12. Provenance of this synthesis and defaults for open questions

- **From wow-first (realism winner)**: eFAST scenario and windows, room geometry, human behaviour and skin curve,
  fault vocabulary (adv_obs, cuda_crash, governor_off, payload, shove, cough/arm_lift), VFX vocabulary, x-ray,
  nurse_pov, F1–F5 ladder, NC-2/NC-3, label strings, captions/scorecard from the verdict, 422-not-clamp, encoder_noise.
- **From safety-first (safety winner)**: one key per message type incl. POLICY_U (k6), keys out of the repo and over
  ssh stdin, HMAC-SHA256 with FIPS/RFC vectors, ESTOP latched on a fresh segment, box-first acceleration clamp,
  INFEASIBLE ≠ clamp, negative controls → INCONCLUSIVE, banned claims, I18 binding, v1 fallback take at 12:30,
  reach check, PATIENT_HEAD/BODY/CONTACT_OK/STAFF classes, Black Box + counterfactual, render acceptance (≥ 50 fps,
  1e-3 rad, offline page).
- **From integration-first (feasibility winner)**: single guest port with the signed policy record embedded in the
  plant frame (no hostfwd change, no VM restart, no slirp multi-peer), `tamper` fault, session pinning rules, run-dir
  ctl sockets, recorded fixtures and test doubles, tiers and gates with clock times, ownership map incl. conftest
  under harden and no namespace `__init__.py`, per-stream requirements/notices, twins as one MjModel + two MjData,
  invariant table incl. reply ratio, evidence temp-dir/latest-on-PASS, evidence lock.
- **Rejected**: new guest UDP ports 5557/5558 (VM restart, slirp risk); SipHash (judges preferred HMAC; stdlib in
  Python); direct POLICY to QNX plus relay mode (two code paths); 12:00 stub merge wave; keys inside the repo tree;
  any pre-written outcome number in narration.
- **Defaults**: deadline 19:00 UTC (human confirms); policy on GPU 0 — if measured policy p99 with the recorder
  running exceeds 2 ms, brain-serve reports it and the integrator may swap GPUs (a ground-rule change needing the
  orchestrator's ruling); repo URL is `TODO(human)` and is not rendered in the video; Gen3 over FR3.

---

## Appendix A — golden-vector generator (run with any Python 3; output must match §3.10)

```python
import struct, hmac, hashlib
HDR = "<IBBBBIIQQ"; MAGIC = 0xAE615802; MP = 0xAE615850; MU = 0xAE615855
def mac(k, b): return hmac.new(k, b, hashlib.sha256).digest()[:16]
def K(i): return bytes((i * 32 + j) & 0xff for j in range(32))
k = {n: K(i) for i, n in enumerate(["plant", "policy", "cmd", "estop", "obs", "policy_u"], start=1)}
q = [.1, -.2, .3, -.4, .5, -.6, .7, 0]; dq = [.01, .02, .03, .04, .05, .06, .07, 0]
tau = [1.5, -2.5, 3.5, -4.5, .5, -.25, .125, 0]
S = 0x0123456789ABCDEF; PS = 0x1111222233334444
REC = "<IBBHQQQQQII8ffI"
def rec(magic, key, t):
    b = struct.pack(REC, magic, 2, 7, 0x0001, PS, 7, S, 40, 996_000_000, 0xDEADBEEF, 250, *t, 0.5, 0)
    return b + mac(key, b)
rp = rec(MP, k["policy"], tau); ru = rec(MU, k["policy_u"], [2 * x for x in tau])
sph = struct.pack("<3ff3fHBB", 0.5, -0.25, 0.3, 0.12, -0.5, 0, 0, 1, 1, 0) + bytes(32 * 15)
body = struct.pack("<QQ8f8f8f3f3f3fIII", 1_000_000_000, 1000, *q, *dq, *tau, 0, 0, -8, 0, 0, 0, 0, 0, 1, 7, 1, 0)
ps = struct.pack(HDR, MAGIC, 2, 1, 7, 2, 0, 1, S, 42) + body + sph + rp; ps += mac(k["plant"], ps)
sc = struct.pack(HDR, MAGIC, 2, 2, 7, 2, 0, 1, 0xA5A5A5A5A5A5A5A5, 99)
sc += struct.pack("<QQQQ8f8f8ffffffI8BBBBBI", 42, 1_000_000_000, 7, 123456, *[x / 2 for x in tau], *tau,
                  *([0.25] * 7 + [0]), 1.0, 0.37, 0.62, 20.0, 0.0, 0b1, 1, 0, 0, 0, 0, 0, 0, 0, 2, 1, 0, 0, 4242)
sc += mac(k["cmd"], sc)
es = struct.pack(HDR, MAGIC, 2, 3, 7, 2, 0, 0, 0x0BADC0DE, 1) + struct.pack("<IIQ", 1, 2, 1_700_000_000_000_000_000)
es += mac(k["estop"], es)
obs = struct.pack(HDR, MAGIC, 2, 4, 7, 2, 0, 0, S, 42) + struct.pack("<QQHBB", 1_000_000_000, 1000, 40, 1, 0) \
      + struct.pack("<48f", *[i / 100 for i in range(40)], *([0] * 8))
obs += mac(k["obs"], obs)
pr = struct.pack(HDR, MAGIC, 2, 5, 7, 2, 0, 0, PS, 7) + rp; pr += mac(k["policy_u"], pr)
for n, b in [("PLANT_STATE", ps), ("SAFE_CMD", sc), ("ESTOP_LATCH", es), ("OBS", obs),
             ("POLICY_REPLY", pr), ("POLICY_RECORD_P", rp), ("POLICY_RECORD_U", ru)]:
    print(n, len(b), b[-16:].hex(), hashlib.sha256(b).hexdigest())
```

*End of contract.*
