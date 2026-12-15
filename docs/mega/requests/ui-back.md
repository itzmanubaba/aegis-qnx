# Requests from ui-back (files ui-back does not own)

These are changes needed outside the ui-back files for the v2 dashboard to work end to end. Each item
names the owner, the file, the exact change, and why.

## integrator

1. **`.gitignore`: add `host_sim/runs/`.** The dashboard creates `host_sim/runs/<run_id>/` (0700) when no
   `--run-dir` or `$AEGIS_RUN_DIR` is given, and writes `dashboard.token` (0600) and `dashboard_events.jsonl`
   there. The directory is not ignored today (`git check-ignore host_sim/runs/x` gives nothing), so a careless
   `git add -A` would commit a live token.
2. **Merge ui-front's token-aware `index.html` together with this branch.** The v1 `host_sim/static/index.html`
   sends bare `fetch(path, {method:"POST"})` calls and opens `/ws/telemetry`. With this branch every POST
   without `X-Aegis-Token` gets 403 and the WS is now `/ws` (the token goes in a subprotocol), so the v1 page
   renders, but its buttons and live feed do not work until ui-front's page lands.
3. **Retire the v1 alias routes** once FEATURE_MAP and `test_feature_map.py` move to v2. The aliases are
   `/api/fault/rogue|freeze|corrupt`, `/api/sim/reset` and `/api/target/estop`, where the last one is now
   latch-only. They exist only because `test_feature_map.py` regex-checks for literal `@app.post("/api/...")`.
4. **`Makefile` `qnx-demo`:** `--plant-port` is still accepted (it sets the QNX UDP port). The v1 meaning of
   `--drive-timeout-ms` survives only in `--world legacy-v1`. Under v2, plantd owns the drive timeout.

## ui-front (`host_sim/static/**`)

- Read the token from `<meta name="aegis-token">`, which the server fills in on every `/` load. Send it as the
  `X-Aegis-Token` header on every POST. POST bodies are JSON objects, as in contract §5.12.
- Open the WS with `new WebSocket(url + "/ws", ["aegis.v2", "token." + tok])`. The first message is `hello`, and
  every later message is `{"type", "data"}`. Replay frames also carry `replay.label`, which must be shown verbatim
  (`REPLAY of run <id> · <speed>x`).
- Handle these statuses:
  - 409: busy, or not available in this world;
  - 422: a validation error, with the message in `error`;
  - 429: rate limited;
  - 502 with `uncertain: true`: outcome unknown; show it as such and do not retry automatically;
  - 503: plantd or brain not attached.
- Show `/api/config` `estop.udp_lane` and `estop.error` when the UDP E-STOP lane is disabled (no `estop.key`).

## scenarios (plantd, `host_sim/world/**`, `plant_bridge.py`)

- **plant.ctl ops the dashboard sends beyond `inject|stats|status|stop|set_active`:**
  - `{"op":"estop","frame_hex":<64-byte ESTOP_LATCH hex or null>,"reason":2}`: latch the plant-side stop
    (the plantd leg of the E-STOP fan-out, 150 ms reply budget);
  - `{"op":"select","scenario","model","seed"}`;
  - `{"op":"reset"}`.

  Every reply echoes `req_id` and carries `ok`/`error`.
- **Frame subscription:** the dashboard binds `$RUN/sub/dashboard.sock` (0600) and expects `aegis.pose.v1`,
  `aegis.telem.v2` and `aegis.event.v1` JSON datagrams there, with no NaN (`allow_nan=False`).
- **Unix path length:** a run dir path longer than about 70 characters makes `sub/*.sock` exceed the
  107-byte `sun_path` limit. The dashboard reaches such paths through a symlink in a private `/tmp/aegis-d-*`
  dir. plantd needs the same workaround, or shorter run dirs.
- `plant_bridge.py` still uses the v1 target API (`make_target`, `start_stack`, `set_estop(False)`,
  `set_chaos`, `command`, `slog`). All of it is kept in `target.py`. The mock no longer uses `/tmp/aegis_mock`
  unless `AEGIS_MOCK_DIR` is set (see harden below). `MockLocalTarget._pkill(name)` is kept for
  `test_mock_target.py`, but it now kills only processes in the stack's own process group.

## qnx-core (`qnx_target/**`)

- **Names of the v2 Linux mock binaries.** `MockLocalTarget` switches to v2 when all of these exist in
  `qnx_target/build/linux-mock/`: `aegis_resmgr_mock`, `aegis_primary` and `aegis_shadow`. The v2 invocation
  used is `aegis_resmgr_mock -r`, then `aegis_primary|aegis_shadow -R <robot> -k <keydir> -p <port> -b
  127.0.0.1 -c <cpu>`. Please confirm the names or tell ui-back the real ones.
- **Environment the mock is given:** `AEGIS_MOCK_DIR`, `AEGIS_DEV_DIR`, `AEGIS_UDP_PORT` and `AEGIS_SHM_NAME`.
  The v1 binaries honour the first three. The shm name is fixed to `/aegis_state`, so two mock stacks still
  share one segment. Please honour `AEGIS_SHM_NAME` in `aegis_shm.h` (finding L-30).
- In v2, `/dev/aegis/audit` is read as JSON lines (`id`, `sev`, `msg`, `t_mono_ns`), and the status `error`
  form is `{"schema":..., "error":...}`. The dashboard handles both.

## harden (`scripts/**`)

- **Pinned known_hosts:** `QnxSshTarget` refuses to connect unless `scripts/qnx_known_hosts` exists (or
  `$AEGIS_KNOWN_HOSTS`). Please generate that file in the hardening flow, from the guest's host key fetched
  once over the console, never with `StrictHostKeyChecking=no`.
- **Dedicated ssh key:** if `~/.ssh/aegis_qnx_ed25519` exists it is preferred over `~/.ssh/id_ed25519`
  (SCRIPTS3-06(1)). `QNX_SSH_KEY` still overrides both.
- **`scripts/verify_e2e.sh`** copies `${AEGIS_MOCK_DIR:-/tmp/aegis_mock}/slog2.log`. The mock now uses a
  private `mkdtemp` dir unless `AEGIS_MOCK_DIR` is set, so export `AEGIS_MOCK_DIR` to a private dir before
  starting the mock, or read the path from `MockLocalTarget.mock_dir`.

## demo (`demo/record_demo.py`) and `scripts/capture_dashboard.py`

- Both POST without a token and read v1 `/api/state` fields such as `qnx`, `raw` and `metrics`. Under v2 they
  must read the token from `$RUN/dashboard.token` or the page `<meta>`, and send it as `X-Aegis-Token`.
  `/api/state` now returns `telem` (the last `aegis.telem.v2`, or `aegis.telem.legacy-v1` in the legacy
  world), `target_status`, `last_event_id`, `replay` and `recording`.

## proto-py

- `dashboard_server.pack_estop_latch` is a local ESTOP_LATCH packer, checked against the §3.10 golden frame
  in `test_dashboard.py`. Once `aegis_proto` v2 exposes an equivalent, ui-back will switch to it.
