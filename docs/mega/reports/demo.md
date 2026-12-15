# Demo stream report (branch `mega/demo`)

## What I built

All of it is under `demo/`. The original `demo/record_demo.py`, `demo/director.html` and
`demo/NARRATION.md` were rewritten.

| File | What it does |
|---|---|
| `demo/record_demo.py` | Records one take and judges it. Runs headless Chromium with GPU flags (`--use-angle=vulkan`). Reads the WebGL renderer string, and a software renderer fails gate `G-ALL-gpu-webgl`. Runs the storyboard and the per-beat and global gates. Writes the verdict after the browser has closed. Measures the video offset. Archives every take as `demo/out/takes/<run_id>_{GOOD\|REJECTED}/`, crashed takes included, and mirrors the small files to `codelab/evidence/demo/<run_id>[_FAILED]/` (`latest` only on PASS). `--dry-run --target mock` is self-contained: it builds the mock and starts its own mock stack and dashboard on a free port in 8100-8199, a free mock UDP port and a temp `AEGIS_MOCK_DIR`. It takes `/tmp/aegis-net.lock`; set `AEGIS_NET_LOCK_HELD=1` when the caller already holds it. It kills its process group at the end. `--target qnx` is for the integrator only: it needs the `qnx_env.sh` variables and takes `AEGIS_EVIDENCE_LOCK`. |
| `demo/aegisdemo/storyboard_v1.py` | **Variant B** (contract §0.4 F4): the shipped v1 stack, with the 2-DOF arm, the scripted reference policy and the v1 dashboard. Beats: B0 cold open (rogue 4 s, split screen); B1 architecture (target shell, status, N+1 check); B2 stuck inference (0.1 s rogue then 1.2 s freeze, so the stale command is hazardous, DEMO1-03); B3 storm, 8 s rogue, then the kill about 2 s in, while the rogue is still active (DEMO1-01, HONESTY1-02); B4 audit log; B5 20 corrupted packets plus E-STOP latch and release (HONESTY1-01); B6 receipts card. Every gate compares counters before and after (DEMO1-05). Each protected-arm gate carries a negative control on the unprotected arm (`INCONCLUSIVE` if the unprotected arm showed no hazard). |
| `demo/aegisdemo/storyboard_v2.py` | The contract §11.3 ICU/eFAST arc (C0–C7: patient/nurse cold open, OOD face goal, nurse SSM, freeze plus CUDA crash, storm plus rogue `into_patient` plus slay with epoch, spoof/tamper plus E-STOP RESET+ENABLE, receipts). Each beat lists the features and faults it depends on. If the dashboard lacks one, the beat is dropped and the timeline shows it struck through. **It has only run against a test double.** |
| `demo/aegisdemo/{engine,clients,terminal,verdict,templating}.py` | Take clock; 60 Hz telemetry sampler with a render_native trajectory and role/state edges; v1 client (server-side event sim time per action); v2 client per §5.12 (token, JSON POSTs, `event_id`/`sim_t`); qnx/mock terminals (QNX commands with `retries=0`); verdict builder (`aegis.verdict.v1`: NOT_EXERCISED / INCONCLUSIVE / HELD / FAILED, `N/M exercised, K/K held`, no NaN); `{{verdict.path\|filter}}` templating that refuses missing values. |
| `demo/director.html` + `director.js` | Director page. All text goes through `textContent`; there is no innerHTML. Chips: target label (red `LINUX MOCK TARGET — NOT QNX` on the mock), physics label, policy label, `Recorded live · raw take · run <id>` (the word "unedited" is gone, DEMO3-06), and an `INJECTED: …` chip while a fault is active. Also: a large live readout (DEMO2-05), the terminal with `#`/`$`/`dashboard>` prompts, a beat timeline, and the receipts card built from the verdict (✓ ✗ ? – per gate, never static ticks, DEMO2-06). |
| `demo/aegisdemo/sync.py` | Measures the video offset (DEMO3-07). For each beat start it finds the first frame where the segment label changes and takes the median. The spread is gated (`G-ALL-video-sync`, spread ≤ 0.2 s). |
| `demo/edit_take.py`, `demo/aegisdemo/{edit,cutplan,captions,narration,cards,publish}.py` | Final cut, and only of a GOOD take. Trims the prelude. Inserts a native MuJoCo replay of the failover (`host_sim/render_native.py`, EGL on GPU 1), built from the take's own samples, slowed to 0.25x and labelled `REPLAY of run <id> · 0.25x`. Overlays the receipts card rendered from the final verdict. Burns in captions (ASS) and also writes VTT/SRT. Adds a CMU Flite voice-over (voice `slt`), labelled `SYNTHETIC VOICE`. Lines that do not fit their beat are reported as `too_long`, never cut. Overlays the banner `Recorded live · edited for length`, encodes H.264/AAC and gates the runtime with ffprobe (< 175 s). Writes `youtube.md` (title, labels, chapters at real cut times, master and final sha256) and `devpost.md`. |
| `demo/NARRATION.md` | Explains how narration and captions are generated and the wording rules. It no longer contains hand-typed script or timestamps. |
| `demo/tests/` | 20 tests. `test_templating` (no digit outside placeholders in any v1 or v2 beat text); `test_captions` (every number in captions, narration and card cells is in the verdict: synthetic fixture and **every real GOOD take on disk**); `test_verdict` (gate rules, beat dropping, runtime budget); `test_edit` (full edit on a labelled synthetic test clip); `test_v2_client` (contract §5.12 test double, run under the net lock). |
| `docs/mega/requests/demo.md` | Requests for the integrator (Makefile `demo-video`/`demo-dry`, the QNX take, requirements, the "unedited" wording), ui-back (event ids in v1 responses, `deadline_misses`, the mock's global `pkill`) and render-native (`--window/--speed`). |

## Commands run and real results

All of these were run on this host on 2026-12-15 (UTC).

- `make -C qnx_target host` succeeded and built the linux-mock binaries (the recorder also runs it each time).
- `python3 scripts/aegis_lint.py` gave `0 finding(s), 8 rules + shellcheck`, run several times, the last after the final code change.
- `host_sim/.venv/bin/python -m pytest -q demo/tests --ignore=demo/tests/test_v2_client.py` gave **18 passed** in 54.65 s. That includes `test_edit` and the real-take caption check over the GOOD takes on disk.
- `flock /tmp/aegis-net.lock env AEGIS_NET_LOCK_HELD=1 … pytest -q demo/tests/test_v2_client.py` gave **2 passed**. The first attempt failed: `detect()` did not retry `/api/config` with the token when the double required it on GET. I fixed that in commit 6600ad0.
- `host_sim/.venv/bin/python -m pytest -q host_sim/tests/test_protocol_sync.py -k comparative` gave 1 passed (no comparative claims in demo/director.html, record_demo.py or NARRATION.md).
- **Takes**: all are mock dry runs. They took the net lock and waited 2.5 to 7 minutes for it each time.

  | run_id | mode | result |
  |---|---|---|
  | 20261215T121842Z_99b41b9-dirty_d7ac | fast, no video | **REJECTED (crash)**: `TypeError` in `gate()` signature. Fixed. |
  | 20261215T122701Z_99b41b9-dirty_c944 | fast, no video | **REJECTED (crash)**: finalize queried the dashboard after it was stopped. I fixed the code. I also renamed the leftover `.tmp_` dir to `_REJECTED` by hand and put the console log in `error.txt`. |
  | 20261215T123027Z_9a4dda6-dirty_b525 | fast, no video | Never ran: the outer `timeout 900` expired while it waited for the lock. The empty tmp dir was removed. |
  | 20261215T125349Z_9a4dda6-dirty_cc18 | fast, no video, `--no-evidence` | **GOOD**: 23/26 exercised, 23/23 held. The 3 browser gates were not exercised because the take had no browser. |
  | 20261215T125424Z_9a4dda6-dirty_7309 | film, video | **GOOD**: 26/26 held. Its `video_offset_s` = 1.54 came from the end-of-video estimate. Frame analysis later measured 0.68, so this take's cut is about 0.86 s off. It is superseded. |
  | 20261215T130746Z_9c08eb4_03a9 | film, video | **GOOD**: 27/27 held. The first frame of the cut showed the page before the label chips had painted. I added a 1 s pre-roll and recorded again. |
  | **20261215T131439Z_6600ad0-dirty_3859** | film, video | **GOOD**: 27/27 exercised, 27/27 held, PASS. This is `latest`. The dirty tree differed from 6600ad0 only in publish.py text, committed next as 27530a5. |

- What take 3859 measured (all values from its `verdict.json`):
  - Cold open: unprotected arm 3.948 s past its limit with 8 hard-stop crashes; protected arm 0 violation steps, clamped for 4.346 s.
  - Freeze: watchdog held for 1.176 s; the unprotected arm was 1.154 s past its limit on the stale rogue command.
  - Failover: server event at sim t 62.01 s, inside the rogue window 59.94–67.94 s and 2.07 s into it. Shadow drove for 3.01 s; then handback to a new primary pid (629568 → 631902) with 0 drive-fallback ticks.
  - Corrupted packets: 20 sent, 20 CRC rejects.
  - Whole take: protected 0 violation steps vs unprotected 6,503; closest approach 0.0384 rad; reply ratio 0.9938; lockstep 0 mismatches over the take's checks.
  - WebGL renderer: `ANGLE (NVIDIA, Vulkan 1.3.280 (NVIDIA Tesla P100-PCIE-16GB …))`. Video offset 1.2 s, spread 0.04 s.
- `python demo/edit_take.py demo/out/takes/20261215T131439Z_6600ad0-dirty_3859_GOOD` produced `final.mp4` (not committed; in demo/out):
  - **157.033 s** (runtime_ok), H.264 1920x1080 30 fps plus AAC.
  - final sha256 `dc3f1ed6…49ff`; master raw.webm sha256 `0c511c8d…e8be`.
  - 8 caption cues, none skipped; all 7 narration lines fit (`narration.json`); the replay clip is 12.07 s.
  - On the earlier 03a9 cut, ffmpeg volumedetect gave a mean of −21.3 dB for the voice track.
  - The edit outputs (edit.json, captions, narration.json, youtube.md, devpost.md) are copied into `codelab/evidence/demo/20261215T131439Z_6600ad0-dirty_3859/`.
- I checked frames of the cuts by eye: the labels are on the first frame, the terminal scrolls, the card renders, and the replay is labelled. That check led to the fixes for the terminal overflow, the card rows, the banner truncation and the pre-roll.

## Findings addressed

- **DEMO1-01 / HONESTY1-02**: the kill happens inside the rogue window, gated on the server's sim time (`G-B3-failover-inside-rogue`) and cross-checked against the sampler edge.
- **DEMO1-03**: the freeze is made hazardous, with a negative control.
- **DEMO1-04**: every take is archived, GOOD and REJECTED.
- **DEMO1-05**: gates compare before/after deltas.
- **DEMO1-08 / DEMO3-05**: the narration contains only measured numbers and no absolute claims.
- **DEMO1-09**: the hook comes first and the receipts last.
- **DEMO2-01**: the verdict is written after the last frame, and the drive-fallback gate covers the card.
- **DEMO2-02 / HONESTY2-02**: server-side timestamps per action.
- **DEMO2-05**: a large live readout.
- **DEMO2-06**: the card is built from the verdict.
- **DEMO3-02**: chapters and the YouTube/Devpost kit. Impact is still weak on v1 (see below).
- **DEMO3-04**: simulation labels.
- **DEMO3-06**: no "unedited".
- **DEMO3-07**: offset measured and the prelude trimmed.
- **HONESTY2-01**: steps, replies and the ratio are in the verdict.
- **HONESTY3-01**: reply ratio gate ≥ 0.95.
- **3D2-01 / 3D3-01**: the GPU renderer is gated and recorded.
- **L-35**: chips and labels.

## What does not work yet, and limits

- **No QNX take exists.** Every take above is `LINUX MOCK TARGET — NOT QNX`, and the video says so. The QNX take needs the integrator (`record_demo.py --target qnx`; see the requests). The QNX terminal path (`QnxTerminal`, ssh `retries=0`) has never run.
- **The medical (v2) storyboard has never run against a real v2 dashboard.** Only the contract test double exists. The delivered video is variant B: a 2-DOF arm with no patient or nurse, a scripted policy and no neural network. Beats that need scene3d, humans or brain are dropped automatically. When ui-back, scenarios and brain land, the v2 gates (event kinds and detail fields) will need checking against the real event payloads.
- `G-B3-storm` checks only that `chaos_hog` threads are listed on the target. v1 exposes no deadline-miss counter, so I14 is not gated.
- On the mock the storm threads run as `TS` (ordinary Linux scheduling), so they say nothing about QNX priorities.
- `crc_rejects` in v1 counts every reject cause (NET1-06), so `G-B5-crc` is "≥ sent", not "== sent".
- E-STOP in v1 is latch/release only. There is no RESET+ENABLE, brake stage or ramp, so L-10 is not demonstrated.
- The native replay repeats frames (180 samples at 60 Hz stretched 4x). It is not a true slow-motion render, because render_native has no speed option (request filed).
- The narration voice is CMU Flite (robotic but offline, no model download). Contract Tier-B items not done: the Black Box causality overlay, the counterfactual inset, and a slog2 PiP during the replay (the replay shows the native render only).
- Lock contention: every port-binding run waited 2.5–7.5 minutes for `/tmp/aegis-net.lock`.
- Publishing is a human step. Agents never upload. `youtube.md` leaves the repository URL as a placeholder for the human to confirm.
