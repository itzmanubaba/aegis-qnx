# ui-back report: dashboard back end and target adapters (branch `mega/ui-back`)

**Owner files:**
- `host_sim/dashboard_server.py`
- `host_sim/target.py`
- `host_sim/tests/test_dashboard.py`
- `host_sim/tests/test_target.py`
- `docs/mega/requests/ui-back.md`
- `codelab/evidence/ui-back/`

Commits are `4a8a7cd`, `908fc76`, `ced99d0` and `38afbc7`, plus this report. No other files were changed. Requests for
other owners are in `docs/mega/requests/ui-back.md`. I did not touch the QNX guest VM: no deploy, no slay, no restart.

## What was built

### `host_sim/dashboard_server.py` (v2, contract §5.12)

**Security** (L-08, WEB1-01..07, WEB2-03, WEB2-07). A pure-ASGI middleware applies to every HTTP and WS request:
- Bind:
  - The default bind is `127.0.0.1`.
  - A non-loopback `--host` without `--allow-remote` is refused, with an argparse error.
- Host allowlist (blocks DNS rebinding): `127.0.0.1:<port>`, `localhost:<port>`, `[::1]:<port>`. Anything else gets 421.
- Origin, if present, must equal `http://<Host>`; otherwise 403.
- Token:
  - 32 random bytes as hex, generated per launch.
  - Written 0600 to `$RUN/dashboard.token` and injected into `/` as `<meta name="aegis-token">`.
  - Required as `X-Aegis-Token` on every non-GET request (403 without it).
  - Required on `/ws` as the subprotocols `aegis.v2` + `token.<hex>`; a WS without it is closed with 1008.
  - Compared with `hmac.compare_digest`.
- Response headers on every response:
  - `Content-Security-Policy: default-src 'self'; img-src 'self' blob: data:; connect-src 'self'; frame-ancestors 'none'`
  - `X-Frame-Options: DENY`
  - `nosniff`
  - `Referrer-Policy: no-referrer`
- `/docs`, `/redoc` and `/openapi.json` are disabled.
- Browser-facing errors carry only public text; ssh stderr stays server-side (`TargetError.detail`).

**Routes**: all of §5.12.
- GET:
  - `/`, `/api/config` (labels per §1.6, fault schema, features, ports, E-STOP lane state)
  - `/api/world/manifest`, `/api/state`, `/api/events?since`
  - `/api/target/status|slog|pidin` (pidin cached 2 s)
  - `/api/brain/stats`, `/api/render/snapshot.jpg?camera` (name regex-checked)
  - `/api/runs`, `/api/runs/<id>/blackbox`, `/api/runs/<id>/plantlog?t0&t1` (npz windows, decimated, NaN → null)
  - `/static`, plus `/moonshot` when `moonshot/manifest.json` exists
- POST:
  - `/api/estop`, `/api/estop/reset` (`{"step":"RESET|ENABLE"}`), `/api/fault/<name>`
  - `/api/scenario/select|reset`
  - `/api/target/chaos|slay|respawn|reset_counters|mark|handback`
  - `/api/record/start|stop`, `/api/replay/start|stop`

**Faults** (§1.5): the full 23-entry catalogue is checked by a strict validator.
- These all give 422 and are never clamped:
  - NaN or Inf, in a query string or as a JSON `NaN` literal
  - out of range, wrong type, booleans given as numbers, unknown keys, missing required keys
  - a non-unit `dir`
  - a `joint` ≥ the robot's `n_joints`
- Plant faults go to `$RUN/plant.ctl` and brain faults to `$RUN/brain.ctl` (unix datagram JSON, bounded receive).
  If the socket is missing the answer is 503, with the reason stated.
- `payload_swap` with `declared` also sends `PAYLOAD <kg>` to the target.
- `network_flood` on a QNX target is refused unless `--allow-qnx-flood` is given.
- Faults and target actions share a 5/s token bucket; over the limit gives 429.

**Target actions**: no queueing.
- A busy action lock gives an immediate 409 (WEB1-03).
- Each action is logged after its outcome, with the client address and Origin (WEB1-05).
- `reset_counters` logs the counter values from before the reset.
- An uncertain outcome (ssh exit 255 on a non-idempotent command) gives 502 with `uncertain:true` and is never retried.

**E-STOP lane** (WEB1-02, L-26). The lane has its own executor and never waits on the action lock.
- Legs:
  1. A §3.7 ESTOP_LATCH UDP frame (HMAC-SHA256/16 with `estop.key`) to the QNX control port. The packer reproduces
     the §3.10 golden frame byte for byte, including its sha256.
  2. `{"op":"estop"}` to plantd.
  3. The ssh/device latch. A second ssh latch is not started while one is still in flight.
- Each leg is timed. The lane waits up to a deadline, then emits a critical `estop_latch` event with the leg timings.
- An `estop.key` that is group- or world-readable, or not 32 bytes, disables the UDP leg loudly, and `/api/config`
  shows the reason.

**Status poller** (WEB3-02, WEB3-03).
- Catches every exception.
- On malformed or `{"error":…}` status, or an unknown schema, it keeps the last good status and publishes `error`,
  `age_ms`, `stale` and `poller_alive`.
- NaN in status is replaced with null, and `data_invalid` is set.
- v1 audit-ring entries are deduplicated by id and tagged `audit` / `resmgr audit ring`, not slog2 (L-22).
  Reported gaps or restarts in the ids become events. v2 reads the `/dev/aegis/audit` JSON lines.
- The `slog2info -w` follower feeds the WS on QNX; the mock tails its `slog2.log` instead.

**WebSocket `/ws`**.
- The first message is `hello` (boot_id, run_id, target, labels); after that every message is `{"type","data"}`.
- A single producer feeds per-client queues: pose, telem, status and brain drop the oldest entry when full; events
  and slog lines are never dropped (an overflowing client is closed with 1013).
- At most 16 clients. Client messages are ignored.

**World modes**.
- `rundir`: binds `$RUN/sub/dashboard.sock` for plantd frames (`aegis.pose.v1`, `aegis.telem.v2`, `aegis.event.v1`).
  Unix-socket paths longer than about 70 characters go through a private `/tmp/aegis-d-*` symlink.
- `legacy-v1`: the existing in-process 2-DOF `PlantBridge`, publishing telem with schema `aegis.telem.legacy-v1`.
  The v1 alias routes `/api/fault/rogue|freeze|corrupt`, `/api/sim/reset` and `/api/target/estop` (now latch-only)
  are kept for FEATURE_MAP and `test_feature_map.py`.
- `auto` (default): `rundir` when a run dir is given, otherwise `legacy-v1`.

**Recorder and replayer**.
- The recorder writes `$RUN/dashboard_record/<UTC>.jsonl`.
- Replay accepts recorded frames, `frames.jsonl` or a `fixture:<name>`. Every replayed frame carries
  `replay.label = "REPLAY of run <id> · <speed>x"`, and live pose/telem are suppressed while a replay runs.

### `host_sim/target.py`

**`QnxSshTarget`** (L-29, SCRIPTS1-04, SCRIPTS3-03, SCRIPTS3-06(1)).
- Argv-only ssh with `BatchMode=yes`, `IdentitiesOnly=yes`, `StrictHostKeyChecking=yes`, a pinned
  `UserKnownHostsFile`, and a `%C` ControlMaster path. It refuses to run at all if the known_hosts file is missing.
- Remote commands are fixed templates. The only values inserted are validated ints/floats or regex-checked tokens,
  and they are `shlex.quote`-d.
- Idempotent reads are retried once on exit 255 or timeout. Non-idempotent commands are never retried and raise
  `TargetUncertain`.
- `slay_primary` runs `kill -9 <pid>` with the pid from a fresh status read (v1 or v2 schema). It never kills by name.
- `chaos(seconds)` accepts integers 1..60. `estop_reset` takes RESET or ENABLE. `command()` accepts only the
  §4.9 cmd lines. `slog2info -w` is followed with backoff.
- It prefers `~/.ssh/aegis_qnx_ed25519` if that key exists; `QNX_SSH_KEY` overrides it.

**`MockLocalTarget`** (L-30).
- A private 0700 `mkdtemp` directory, unless `AEGIS_MOCK_DIR` is set; an ephemeral UDP port; a per-run
  `AEGIS_SHM_NAME`; one process group.
- `close()` kills only that group and removes the directory it created.
- `slay_primary` refuses a pid outside the group.
- `pidin` is a Linux `/proc` view labelled `linux /proc (mock target, not QNX pidin)`.
- In v1, RESET → ENABLE is enforced on the dashboard side within 10 s. In v2 (once qnx-core ships the binaries)
  it goes through `estop_reset`.
- Label: `LINUX MOCK TARGET — NOT QNX`.
- The v1 API used by `plant_bridge.py` and `test_mock_target.py` is kept, including `_pkill`, which is now limited to
  the stack's own process group.

## Commands run and real results

All of these ran from `host_sim/` in the worktree.

| Command | Result |
|---|---|
| `flock /tmp/aegis-net.lock .venv/bin/python -m pytest tests -q` on `mega-cook`, before any change | 40 passed, 1 failed. The failure is `test_mock_target.py::test_respawn_ignored_while_primary_alive_and_reset_counters` (pid mismatch), a known pre-existing flake in a test scenarios owns. |
| `flock /tmp/aegis-net.lock .venv/bin/python -m pytest tests/test_dashboard.py -q` | 22 passed |
| `flock /tmp/aegis-net.lock .venv/bin/python -m pytest tests/test_target.py -q` | 9 passed, including a real v1 mock failover in a private directory |
| `flock /tmp/aegis-net.lock .venv/bin/python -m pytest tests -q -p no:cacheprovider`, run twice in a row at the end | `68 passed` and `68 passed` (rc=0 both times). This covers test_mock_target, test_feature_map and test_lint. |
| `python3 scripts/aegis_lint.py` | `aegis_lint: 0 finding(s), 8 rules + shellcheck` |
| `flock /tmp/aegis-net.lock .venv/bin/python codelab/evidence/ui-back/smoke_live.py ...`: a real uvicorn server on 127.0.0.1:8137 with `--target mock --start-mock --world legacy-v1` | Output saved unedited in `codelab/evidence/ui-back/smoke_live_output.json`. The server was stopped by killing its process group (rc -15). |

**Acceptance items.**
- In `test_dashboard.py`:
  - DNS-rebinding Host gives 421 for HTTP and closes WS with 1008: `test_dns_rebinding_host_rejected_http_and_ws`.
  - A foreign Origin gives 403 for POST and is rejected on WS: `test_foreign_origin_rejected_for_post_and_ws`.
  - A missing or wrong token gives 403 on POST and WS: `test_missing_or_wrong_token_is_403_for_post_and_ws`.
  - E-STOP finishes in under 200 ms while 5 slow (2 s) slays are in flight, and the UDP frame is a valid §3.7 frame:
    `test_estop_lane_under_200ms_with_5_slow_actions_queued`. Only one slay ran; the other four got 409.
  - Malformed status keeps the poller alive and reports it in `error`:
    `test_malformed_status_keeps_poller_alive_with_error`.
  - `duration=nan` gives 422: `test_fault_params_are_validated_never_clamped`.
- In `test_target.py`:
  - ssh exit 255 means the slay is sent exactly once and reported uncertain:
    `test_slay_on_ssh_255_is_sent_exactly_once_and_reported_uncertain`, using a fake ssh.

**Live smoke figures** (one run, Linux mock, not QNX):
- `/` returned the token meta and the CSP.
- Rebinding Host → 421. Foreign Origin → 403. No token → 403. `duration=nan` → 422. `/docs` → 404.
- `rogue_torque` → 200 in 3.2 ms; a CBF clamp episode followed in the audit feed.
- slay → `kill -9 398911`, 66.6 ms on the client. Status then showed `FAILOVER` / `SHADOW`, and the audit feed
  logged `N+1 FAILOVER #1`.
- E-STOP → 200: UDP leg 0.089 ms, device leg 0.275 ms, total 1.418 ms server-side, 3.2 ms on the client.
  Status then read `ESTOP`.
- WS without a token was rejected (InvalidStatus). With the token, in 3 s: 90 telem, 7 status, 7 slog and 3 event
  frames.
- These are local-loopback timings against the Linux mock, not QNX figures, and not a comparison between operating
  systems.

## What does not work yet / known gaps (honest)

- **Nothing was run against the real QNX guest.** I am not the integrator. `QnxSshTarget` was tested only against a
  fake ssh. It also refuses to connect until harden ships `scripts/qnx_known_hosts`, so `--target qnx` fails with
  "pinned known_hosts file missing" until then. That is deliberate.
- **The UDP E-STOP leg does not latch the current v1 controllers.**
  - In the smoke run, the v1 mock counted the v2 ESTOP_LATCH datagram as a format reject (`CRC32/format rejects
    total=1`). The latch actually came from the device-write leg.
  - The leg is now reported as `sent:true, acknowledged:false`. This change came after the smoke run, so the saved
    smoke output still shows only `ok:true`.
  - The UDP leg will only work once qnx-core's v2 controller handles msg_type 3.
- **plantd and brain do not exist on this branch.**
  - The `rundir` world, every non-legacy fault, scenario select/reset, the plantd E-STOP leg, brain stats and the
    neural-policy label were tested only against the fake ctl sockets in the tests.
  - The ctl ops `estop`, `select` and `reset` are my proposal and are filed with scenarios.
- **v2 mock binary names are a guess** (`aegis_resmgr_mock`, `aegis_primary`, `aegis_shadow`). Only the v1 mock was
  run.
- **v1 mock shm is still the fixed `/aegis_state`**, so two mock stacks still collide. The binaries do not read
  `AEGIS_SHM_NAME` yet; this is filed with qnx-core.
- **The v1 mock's slog line says `bound UDP :5555`** even when it uses the ephemeral port from `AEGIS_UDP_PORT`.
  The log text prints the compile-time constant. That code belongs to qnx-core and is not changed here.
- **The v1 UI (`static/index.html`), `demo/record_demo.py` and `scripts/capture_dashboard.py` do not send the
  token**, so their POSTs now get 403. The v1 UI also still opens `/ws/telemetry`. Each needs its owner's update
  (filed). Until then, `make mock-demo` renders the page but its buttons and live feed do not work.
- **`host_sim/runs/` is not git-ignored.** The default run dir holds the 0600 token, so I asked the integrator to
  add it to `.gitignore`.
- **Moonshot static mount and plantlog/blackbox routes** were tested only with synthetic files made in the tests.
  No real campaign or plantlog output exists yet.
- **Not done:** a per-client WS rate on inbound messages (they are just ignored), and authentication of GET routes.
  GET routes are side-effect-free and protected only by the Host and Origin checks.
- **Untracked locally, never committed:** a `host_sim/.venv` symlink to the main repo's venv (excluded through
  `.git/info/exclude`) and the `qnx_target/build/linux-mock` binaries from `make -C qnx_target host`.
