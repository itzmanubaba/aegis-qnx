# Requests from the demo stream

The demo stream owns `demo/**` and nothing else. Everything below needs a file owned by another stream.

## integrator

1. **Makefile `demo-video`** (Makefile:11 and :50). The recorder now writes
   `demo/out/takes/<run_id>_{GOOD|REJECTED}/raw.webm` instead of `demo/out/aegis_qnx_demo.webm`.
   Proposed:
   ```make
   demo-video:   ## integrator only: record a take on the QNX guest, then cut it if GOOD
   	source scripts/qnx_env.sh && taskset -c 0-7 $(PY) demo/record_demo.py --target qnx
   	$(PY) demo/edit_take.py $$(ls -d demo/out/takes/*_GOOD | tail -1)
   demo-dry:     ## any stream: self-contained mock rehearsal (takes /tmp/aegis-net.lock itself)
   	$(PY) demo/record_demo.py --dry-run --target mock
   ```
   `record_demo.py --target qnx` takes `AEGIS_EVIDENCE_LOCK` (default `/tmp/aegis-evidence.lock`)
   itself (exclusive flock for the whole take).
2. **Run the QNX take (variant B, v1 stack).** This is the only video that may say
   `QNX OS 8.0 TARGET`. `record_demo.py --target qnx` needs `QNX_SSH_PORT`, `QNX_HOST_UDP_PORT` and
   `AEGIS_DRIVE_TIMEOUT_MS` from `scripts/qnx_env.sh`. Keep every take (GOOD and REJECTED) and cut
   only a GOOD one with `demo/edit_take.py`.
3. **Requirements**: `playwright` (+ `playwright install chromium`) is in the venv but not in
   `host_sim/requirements.txt`. The edit needs system `ffmpeg`/`ffprobe` and `flite`
   (`sudo apt-get install ffmpeg flite`). Proposed `requirements.d/demo.txt`: `playwright>=1.45`.
4. **The "Live, unedited run" wording** is gone from demo/director.html. If README or codelab text
   quotes it, replace it with "Recorded live · edited for length" (contract §11.4).

## ui-back (v1 dashboard_server.py, or the v2 replacement)

5. v1 POST responses carry no server event id or sim time. The recorder recovers them by matching
   event text in `/api/events`, which is fragile: it keys on substrings such as "N+1 FAILOVER".
   v2 §5.12 (`event_id`, `sim_t`, `wall_ns` in every action response) fixes this, and the v2 client
   already reads them.
6. v1 `/api/state` → `target.status` has no `deadline_misses`, so the storm beat can only check that
   `chaos_hog` is present, not that zero deadlines were missed (I14). Please expose it (L-15).
7. v1 `MockLocalTarget.slay_primary/stop` use a global `pkill -9 -f`, so two mock stacks cannot run
   at once, even under different `AEGIS_MOCK_DIR`s. Please scope the kill to the mock dir or the pid.

## render-native

8. `host_sim/render_native.py render` has no `--t0/--t1/--speed`. The demo writes a windowed copy
   of the take's trajectory and slows the clip with ffmpeg. Native `--speed` and `--window` would
   render true 0.25x frames instead of repeated frames, which is smoother.

## ui-front

9. Dashboard header label: the iframe shows `backendLabel` small (DEMO3-04). The director now carries
   the physics and target labels as large chips, so no change is required. The contract §1.6
   strings belong in the v2 header.
