# Requests from harden

Changes harden needs in files it does not own, plus contract points that are ambiguous. Each item names the owner.
Lint entries listed under "KNOWN_DEBT" in `scripts/aegis_lint.py` are reported but do not fail the lint. An entry
that no longer matches fails the lint, so it has to be deleted once the owner fixes the file.

## integrator

1. **VM marker file.** `bootstrap_qnx_qemu.sh` now refuses to `rm -rf` a VM directory unless it contains
   `.aegis-qnx-vm` (SCRIPTS1-07). The current `~/qnxvm-x86_64` predates the marker. Before the next
   `FORCE_REBUILD=1` run: `touch ~/qnxvm-x86_64/.aegis-qnx-vm`.
2. **tmux socket.** `qnx_vm.sh` uses a private tmux socket (`tmux -L aegis-qnx`, exact target `=aegis-qnx-vm`).
   The VM that is running now was started on the default socket, so `qnx_vm.sh stop` will not see its session.
   It still finds and stops QEMU through the verified pidfile. After the next restart everything uses the new
   socket. Attach with `tmux -L aegis-qnx attach -t aegis-qnx-vm` (or `./scripts/qnx_vm.sh console`).
3. **Pinned host key.** `scripts/qnx_known_hosts` holds the guest's ed25519 and RSA keys, taken from
   `~/qnxvm-x86_64/local/misc_files/ssh_host_*_key.pub` and checked against `ssh-keyscan` on 2026-12-15. Every ssh
   call now uses `StrictHostKeyChecking=yes`. After a VM rebuild, `bootstrap_qnx_qemu.sh` re-pins the keys
   automatically (`scripts/aegis_known_hosts.sh pin`). Commit the new file.
4. **Dedicated guest ssh key.** `qnx_env.sh` prefers `~/.ssh/aegis_qnx_ed25519` when it exists and otherwise falls
   back to `~/.ssh/id_ed25519`, so the current VM keeps working. The bootstrap creates the dedicated key for new VMs.
5. **v2 deploy.** `make deploy` defaults to `PROTO=v2`, which needs qnx-core's `aegis_primary` and `aegis_shadow`
   binaries plus `make keys`. The shipped v1 stack is `make deploy PROTO=v1`. A fresh v2 stack starts with ESTOP
   latched (source BOOT). `verify_e2e.sh --target qnx` refuses a latched ESTOP unless `--reset-boot-latch` is
   given and the source is BOOT.
6. **Evidence stream name.** Verifier runs go to `codelab/evidence/verify/<run_id>[_FAILED]`. The older layout
   `codelab/evidence/{qnx,mock}/` is v1 history. Neither the verifier nor `make check` rewrites it any more.
7. **CI.** `.github/workflows/ci.yml` runs `make verify-v1` (the shipped path). It also runs the v2 world verifier,
   which is allowed to exit 3 only while `host_sim/world/scenarios/plantd.py` is not tracked. Once G1 is merged,
   exit 3 fails CI.
8. **README / CODELAB wording** (HONESTY1-11, DEMO3-05). These are listed as known debt in the lint:
   `codelab/CODELAB.md` lines 33, 215 and 526 ("prove(s)"). Use "model-checked within <bounds>" or "held in N
   runs" instead.
9. **`make check` is red until the v2 world exists.** `verify-mock` is `--scenario bedside_efast` per §6.1. On this
   branch alone it exits 3 and lists the missing modules. `make verify-v1` covers the v1 path.

## qnx-core

1. **recv without MSG_TRUNC** (lint `recv-msg-trunc`, known debt): `qnx_target/src/aegis_ctrl.h:172`. The v2 drain
   must pass `MSG_TRUNC` and compare the returned length with the exact frame size (§3.9).
2. **Mock binaries the verifier expects:** `qnx_target/build/linux-mock/{aegis_resmgr,aegis_primary,aegis_shadow,
   chaos_hog}`, all built by `make -C qnx_target host`. `scripts/verify_world.py` starts them as:
   - `aegis_resmgr -k KEYDIR`
   - `aegis_primary -R ROBOT -k KEYDIR -p PORT -b 127.0.0.1 -c 0 [--shield bypass]`
   - `aegis_shadow ... -c 1`

   The environment is `AEGIS_MOCK_DIR` (status node at `$AEGIS_MOCK_DIR/dev/aegis/status`, slog at
   `$AEGIS_MOCK_DIR/slog2.log`), `AEGIS_SHM_NAME` and `AEGIS_KEY_DIR`. `--shield bypass` is the NC-2 negative
   control and must be mock-only. Each process runs in its own process group. If the names or paths differ, tell
   harden and the preflight will be changed. Please do not add aliases.
3. **`host-test` target.** `make test` runs `make -C qnx_target host-test` when that target exists and otherwise
   falls back to `host test`. It prints which one ran.

## ui-back (`host_sim/target.py`, `host_sim/dashboard_server.py`)

1. **ssh options** (SCRIPTS1-04, lint `no-insecure-ssh`, known debt): `target.py:80` uses
   `StrictHostKeyChecking=no` and `UserKnownHostsFile=/dev/null`. Use the §5.12 options, which match
   `scripts/qnx_env.sh`:
   - `-o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes`
   - `-o UserKnownHostsFile=<repo>/scripts/qnx_known_hosts`
   - `-o ControlMaster=auto -o ControlPath=~/.ssh/aegis-cm-%C -o ControlPersist=600`

   Use the same identity selection as `qnx_env.sh`: `$QNX_SSH_KEY`, else `~/.ssh/aegis_qnx_ed25519` if present,
   else `~/.ssh/id_ed25519`. Do not retry non-idempotent commands.
2. **pkill -f** (L-37(7), lint `no-pkill-f`, known debt): `target.py:205`. Kill the mock by the process group you
   started (`start_new_session=True`, then `os.killpg`).
3. **world-demo contract.** `scripts/world_demo.sh` starts the mock (`verify_world.py mock-serve`, which writes
   `$RUN/target.json` with `addr`, `dev_dir`, `slog` and `shm_name`), then brain, then plantd, then
   `dashboard_server.py --target mock|qnx --run-dir RUN --key-dir KEYDIR --port PORT`. The dashboard should attach
   to the target described in `$RUN/target.json` rather than launch a second mock when `--run-dir` is given.
   If you prefer the dashboard to own the mock launch, say so and `world_demo.sh` will stop starting it.

## ui-front (`host_sim/static/index.html`)

- Lint `no-inline-script` (known debt) flags the inline `<script>` and the `style=` attributes. §0.6 and the CSP
  (`default-src 'self'`) forbid them. `test_feature_map.py` switches to the v2 checks as soon as `index.html`
  contains `data-action=`:
  - every `data-action` value must be in the §5.13 closed list, and `fault:<name>` must be a §1.5 name;
  - FEATURE_MAP.md must list exactly the shipped actions as rows of the form `` | `data-action=<value>` | ... | ``;
  - every §5.13 DOM id must exist.

## demo

1. `demo/director.html` lines 94, 109 and 117 use `innerHTML` (lint `no-unsafe-dom`, known debt). Use
   `textContent`.
2. `demo/NARRATION.md:7` says "guarantees" (lint `no-overclaims`, known debt; DEMO3-05).
3. Boot capture hook (DEMO1-07). A fresh `qnx_vm.sh start` now writes `qemu-console-<UTC>.log` and
   `qemu-console-<UTC>.boot.json` (`aegis.boot.v1`: start time, time ssh came up, seconds to ssh, uname). A demo
   boot beat can show the real log and the measured time of a real boot.

## proto-py

- `host_sim/tests/test_timing_profile.py::test_resmgr_and_shadow_get_the_same_hang_threshold` greps the text of
  `deploy_and_run.sh`. It should test behaviour instead:
  `AEGIS_TIMING_PROFILE=tcg scripts/deploy_and_run.sh --proto v1 --print-commands` prints the exact guest command
  lines without touching the guest. Assert that the resmgr line and the shadow line both carry `-T 250`.
  `test_lint.py::test_deploy_commands_are_quoted_and_share_the_hang_threshold` already does this.

## scenarios

- `plant_bridge.check_v2(run_dir, status_before, status_after)` must return an `aegis.verdict.v1` dict with
  `invariants[]` rows `{id, name, exercised, held, metric, observed, expected, threshold, negative_control,
  evidence}`. `verify_world.py` adds I21 (slog2 after the MARK) and the NC-2 link for I1, I4 and I5. It recomputes
  the summary from the rows, so check_v2 does not need to know about NC-2.
- The verifier injects faults through `plant.ctl` and `brain.ctl` as `{"op":"inject","name":<§1.5
  name>,"params":{...},"req_id":...}` and expects a reply with the same `req_id`. `rogue_torque` goes to brain.ctl
  with `direction` set to `toward_limit`, `into_patient` or `toward_face`. If the op name or the routing differ,
  tell harden.

## Contract ambiguities (for the orchestrator)

1. **ESTOP_LATCH to plantd.** §3.7 says the dashboard sends the frame to "plantd's ctl port", but plantd's ctl is a
   unix SOCK_DGRAM JSON socket (§5.5), not a binary port. `aegis_estop.py --to unix:/path` sends the raw 64-byte
   frame. If plantd expects a JSON wrapper instead, for example `{"op":"estop","frame_hex":...}`, say so.
2. **§6.1 `check` includes `verify-mock`**, which cannot pass before G1. Harden kept the contract target as written
   and added `verify-v1` for CI.
3. **Ownership.** The task prompt for harden lists `scripts/**`, `.github/**`, `Makefile`, `test_lint.py`,
   `test_feature_map.py` and the requests/report files. §8 also gives harden `host_sim/tests/conftest.py`,
   `.gitignore` and `requirements.lock`, and §10.4 requires the conftest fixtures. Harden edited those three
   files following §8.
