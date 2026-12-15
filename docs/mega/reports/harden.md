# harden report (branch `mega/harden`, base `mega-cook` 99b41b9)

Everything below was run in this worktree on 2026-12-15. All numbers come from those runs. Every port-binding run
held `/tmp/aegis-net.lock`. The QNX guest was not deployed to, slayed or restarted. Two things touched it: a
read-only `uname -a` / `ssh-keyscan` to pin and check the host key, and a sandboxed `qnx_vm.sh start` whose fake
QEMU went into a scratch VM dir and whose ssh probe ran `uname -a`.

## What was built

| Area | Files | Findings addressed |
|---|---|---|
| ssh pinning and timeouts | `scripts/qnx_env.sh`, `scripts/aegis_known_hosts.sh` (new), `scripts/qnx_known_hosts` (new, pinned ed25519 + RSA keys of `[127.0.0.1]:2222`) | SCRIPTS1-04, SCRIPTS2-02, SCRIPTS2-03, SCRIPTS2-07, SCRIPTS3-06(2), L-29 (scripts) |
| VM lifecycle | `scripts/qnx_vm.sh`, `scripts/bootstrap_qnx_qemu.sh` | SCRIPTS1-07, SCRIPTS1-10, SCRIPTS2-01, SCRIPTS3-01, SCRIPTS3-06(3), DEMO1-07 (capture hook) |
| Keys, ESTOP, evidence | `scripts/aegis_keys.sh`, `scripts/aegis_estop.py`, `scripts/evidence_manifest.py` (all new) | L-19 (tooling), SCRIPTS1-03 |
| Verifier | `scripts/verify_e2e.sh` (rewritten), `scripts/verify_world.py` (new) | SCRIPTS1-02, SCRIPTS1-03, SCRIPTS2-05, SCRIPTS3-02, SCRIPTS3-04, HONESTY2-05, L-30 (per-run mock dir and port) |
| Deploy | `scripts/deploy_and_run.sh` | SCRIPTS1-10, SCRIPTS2-04, SCRIPTS3-05 |
| Make, locks, demo | `Makefile`, `scripts/net_lock.py`, `scripts/world_demo.sh`, `scripts/lock_requirements.sh`, `requirements.lock` | §6.1, SCRIPTS1-05 (`make ci-qnx`), SCRIPTS1-06, SCRIPTS2-06, L-30 (flock in the Makefile) |
| CI | `.github/workflows/ci.yml` | SCRIPTS1-01, SCRIPTS1-05 (gap stated), SCRIPTS1-08, L-37(7) |
| Tests and lint | `scripts/aegis_lint.py`, `host_sim/tests/test_lint.py`, `host_sim/tests/test_feature_map.py`, `host_sim/tests/conftest.py`, `.gitignore` | HONESTY1-05 (test), HONESTY1-11, L-37(7), §10.4 fixtures |

### ssh and the VM

- **ssh options and timeouts.**
  - Every guest command now goes through `qnx_ssh`, with `BatchMode`, `IdentitiesOnly`,
    `StrictHostKeyChecking=yes` and `UserKnownHostsFile=scripts/qnx_known_hosts`.
  - The `ControlPath` is `~/.ssh/aegis-cm-%C`.
  - Each command has a `timeout --kill-after=5 ${AEGIS_SSH_CMD_TIMEOUT:-60}` bound.
  - The wait loops run against a wall-clock `SECONDS` deadline.
- **Config parsing.** `aegis_ports.env` is parsed as data through an allowlist and is never sourced. The SDP `find`
  fallback is gone.
- **qnx_vm.sh.**
  - Uses a private tmux socket and exact `=session` targets.
  - The qemu pid is accepted only when `/proc/<pid>/exe` is qemu and its cmdline names the pidfile. A stale
    pidfile is removed.
  - Each boot gets its own console log plus a `.boot.json` record (start time, time ssh came up, uname).
- **bootstrap.**
  - `rm -rf` runs only on a VM dir that contains the `.aegis-qnx-vm` marker. Empty, `/`, `$HOME` and the repo are
    always refused.
  - A failed sshd-auth rebuild now fails the script.
  - The `-drive` option is comma-escaped and `%q`-quoted.
  - A dedicated `aegis_qnx_ed25519` key is used, with `PermitRootLogin prohibit-password`.
  - The host keys are re-pinned after the build.

### Keys, ESTOP and evidence

- **`aegis_keys.sh gen|fp|check|push`.**
  - `gen` writes 32-byte keys, files 0600 in a 0700 dir, atomically.
  - `gen` refuses to overwrite existing keys and refuses a key dir inside the repo.
  - `push` sends k1–k4 over ssh stdin, reads back their modes, and fails if `policy_u.key` or `obs.key` is on the
    guest.
- **`aegis_estop.py`.** Seals a v2 ESTOP_LATCH (k4, HMAC-SHA256/16). It reproduces the §3.10 golden frame
  byte-for-byte and rejects group- or world-readable keys.
- **`evidence_manifest.py`.**
  - Implements §7: run ids, `.tmp_<run_id>` dirs, `aegis.evidence.v2` manifests and `finalize`.
  - `finalize` keeps `_FAILED` runs, and `latest` moves only on PASS.
  - `check` verifies output hashes, that `git_sha` is an ancestor of HEAD, no `.tmp_` leftovers, and that `latest`
    points to a PASS.

### Verifier and deploy

- **`verify_e2e.sh` v2 front end.**
  - Arguments are strict. `--help` works. Unknown flags, a missing `--target` and bad values exit 2.
  - The v2 scenarios (`bedside_efast`, `efast_no_humans`, `legacy_pendulum`) go to `verify_world.py`. The shipped
    v1 path is `--scenario v1-full`.
  - v1-full writes temp then final evidence with `manifest.json` and a `verdict.json` (`aegis.verdict.v1`).
  - It refuses (exit 4) if ESTOP is already latched on QNX.
  - On QNX it requires the ESTOP latch to show up as the controller state, not just the node value. It windows
    slog2 to lines that are new since the run started.
  - It samples `pidin` during the storm and requires chaos_hog at `10r` on QNX. It records the running argv of the
    stack.
  - The mock run uses a per-run mock dir and an ephemeral port.
- **`verify_world.py`** (v2, written to the contract).
  - Preflight: it lists any missing peer modules or binaries and exits 3. It runs nothing in that case.
  - With all parts present, it starts the qnx-core mock (private shm, fresh keys, ephemeral port, own process
    group) or uses the guest. It then starts brain and plantd and dispatches the §1.5 fault schedule (plant.ctl,
    brain.ctl, target).
  - It sends `MARK <tok>` before the scenario and uses the slog2 lines after it. It saves audit, slog2, pidin from
    the storm, status before and after, and actions.json.
  - It judges with `plant_bridge.check_v2`, adds I21 and the NC-2 bypass negative control, and returns
    PASS/FAIL/INCONCLUSIVE (exit 0/1/5).
  - `mock-serve` is used by `world_demo.sh`.
- **`deploy_and_run.sh`.**
  - `--proto v2|v1`. v2 pushes the keys over stdin and starts `aegis_primary -R gen3 -k ... -b 10.0.2.15`.
  - It no longer runs `make clean`; only the x86_64 build dir is rebuilt.
  - Every guest command line is built from `%q`-quoted words.
  - After `slay` it polls, with a bound, until the old processes are gone. It checks that every process is running
    after start and shows the log tails if not.
  - `--print-commands` prints the commands without touching the guest.

### Make, CI and locks

- **Makefile.**
  - Has every §6.1 target, plus `verify-v1`, `ci-qnx`, `requirements-lock` and the v1 aliases `mock-demo` and
    `qnx-demo`.
  - The shell runs with `-eu -o pipefail`.
  - Anything that binds a port runs through `scripts/net_lock.py`. It takes the lock, or runs directly if an
    ancestor already holds it, so `flock /tmp/aegis-net.lock make check` does not deadlock.
  - CPU-heavy targets take `flock -s /tmp/aegis-evidence.lock`. `verify-qnx` and `demo-video` take it with `-x`.
  - Targets whose code belongs to another stream exit 3 and name the owner if that code is missing.
- **CI.**
  - Actions are pinned to full SHAs, resolved with `git ls-remote`: checkout v4.4.0, setup-python v5.6.0,
    setup-java v4.9.1 and upload-artifact v4.6.2.
  - `permissions: contents: read`, `persist-credentials: false`, concurrency with cancel-in-progress.
  - Every step runs under `bash -euo pipefail`.
  - Dependencies install with `pip --require-hashes` from `requirements.lock`.
  - `make test` relies on the conftest skip gate instead of grepping tee output.
  - `make verify-v1` runs, and the v2 verifier is allowed exit 3 only until `plantd.py` is tracked.
  - A comment explains that QNX builds need the SDP; `make ci-qnx` covers that locally.
- **conftest.py.** Adds the fixtures `keyring`, `free_udp_port`, `free_http_port`, `run_dir` and `net_lock`, and the
  markers gpu, qnx and slow. The skip gate fails the session on any skip that is not marked gpu or qnx
  (`AEGIS_ALLOW_SKIPS=1` overrides it).

### Lint

- **New rules.** 11 new rules, 19 in total plus shellcheck, each self-tested on a bad sample:
  - `no-unsafe-dom`, `no-inline-script`, `no-cdn`
  - `key-isolation`, `no-tracked-keys`
  - `no-overclaims` (comparative OS claims; "proves", "guarantees", "certified" in user-facing files)
  - `recv-msg-trunc`, `no-pkill-f`, `no-insecure-ssh`
  - `quoted-output` (a "full log:" excerpt must match the file it cites)
  - the cross-file `test-double-scope` (stream ownership is parsed from contract §8)
- **Coverage.** The lint now walks the v2 trees recursively.
- **Known debt.** Current violations in other streams' files are listed in `KNOWN_DEBT` with the owner and a
  request. They are reported but do not fail the lint. A stale entry does fail it.
- **Tests.**
  - `test_lint.py` covers the new rules and every harden tool: the golden ESTOP frame and its sha256, the
    fingerprints of the vector keys, key-gen refusals, the evidence lifecycle and tamper detection, `--help` and
    exit 2 on three scripts, `aegis_ports.env` parsed as data (an injected `$(touch)` does not run), quoted deploy
    commands, and net-lock reentrancy.
  - `test_feature_map.py` runs the v1 checks until `index.html` has `data-action=`. After that it checks the
    values against the closed lists in §5.13 and §1.5, the FEATURE_MAP rows and the DOM ids. It uses no skips.

## Commands run and real results

```
# baseline on mega-cook, before any change
flock /tmp/aegis-net.lock make test           -> C "60 checks passed" + "47 checks passed"; pytest 41 passed

# final tree
make lint test                                 -> aegis_lint self-test 19/19; "0 finding(s), 23 known debt in other
                                                  streams' files, 19 rules + shellcheck"; C 60 + 47 checks passed;
                                                  pytest "66 passed, 1 warning in 39.13s"; rc=0 (8m05 wall, mostly
                                                  waiting for the shared net lock)
make verify-v1 EVIDENCE_ROOT=<scratch>         -> "verdict: 14/14 exercised, 14/14 held PASS",
                                                  "E2E VERIFICATION PASSED (v1-full, mock)", run
                                                  20261215T122838Z_7c733d3_60f0 (PASS); evidence_manifest check: 0 errors
                                                  on an earlier identical run
./scripts/verify_e2e.sh --target mock          -> exit 3, lists plantd, brain.serve.supervisor, plant_bridge.check_v2
                                                  and the three qnx-core mock binaries as missing; nothing run
./scripts/verify_e2e.sh --bogus / no --target / --scenario nope -> exit 2 each
./scripts/deploy_and_run.sh --print-commands (v2, v1, QNX_BIN_DIR="/data/ae gis") -> correctly quoted lines; --proto v3 -> 2
make ci-qnx                                    -> qcc -Werror built aegis_resmgr, safety_supervisor, shadow_controller,
                                                  chaos_hog (ELF x86-64, interpreter ldqnx-64.so.2)
make requirements-lock                         -> 35 pinned packages; pip install --dry-run --require-hashes in a fresh
                                                  venv: 35 would install, hashes verified
scripts/aegis_estop.py --self-test             -> golden ESTOP_LATCH frame matches; live UDP frames received with valid MACs
qnx_ssh uname -a (strict options)              -> QNX 8.0.0 in 0.13 s; a wrong known_hosts entry -> "Host key
                                                  verification failed", rc 255
qnx_vm.sh in a scratch VM dir                  -> stale pidfile of an unrelated process: not killed; a similarly named
                                                  tmux session survives stop; boot record JSON written (fake QEMU, so
                                                  the 1 s figure is not a QNX boot time)
make fuzz FUZZ_JOBS=40 / make fuzz / make render -> exit 2 / 3 (fuzz/run.sh missing [fuzz]) / 2 (RUN= required)
```

During one `make lint test` run, `test_mock_target.py::test_mujoco_backend_failover_zero_violations` (owned by
scenarios) failed with "Clean respawn: PRIMARY back in control after holdover (handbacks=1, final role=SHADOW)".
Run alone right afterwards it passed (7 passed), and the next full run passed as well. This is a flaky test in the
v1 mock, not caused by these changes. The likely cause is the host-wide fixed `/tmp/aegis_mock` / `pkill -f` design
(L-30), which ui-back and scenarios own. It is filed in the requests.

## What does not work yet

- **The v2 world is not verified.** `make verify-mock` (bedside_efast), `make world-demo` and `make check` exit 3
  on this branch. The plantd, brain-serve, check_v2 and qnx-core v2 mock components do not exist on the base. The
  v2 orchestration in `verify_world.py` and `world_demo.sh` has therefore never run end to end. Only its
  preflight, argument handling and `mock-serve` refusal were exercised. Expect interface fixes at G1.
- **Nothing was run on QNX.** `verify-qnx`, `deploy`, `aegis_keys.sh push` and the v2 deploy path have not run
  against the guest, because only the integrator may deploy. The v1 QNX branch of `verify_e2e.sh` (ESTOP refusal,
  state-based latch check, windowed slog2, the 10r storm assertion) has not been run on QNX either.
- **Known debt in other streams' files** (lint reports it; see `docs/mega/requests/harden.md`):
  - `target.py`: `pkill -f` and `StrictHostKeyChecking=no`
  - `index.html`: inline script and styles
  - `director.html`: `innerHTML`
  - "guarantees" in NARRATION
  - "prove(s)" and the stale make-test excerpt in CODELAB
  - recv without `MSG_TRUNC` in `aegis_ctrl.h`
  - SCRIPTS1-09 (`formal/check.sh`) and SCRIPTS3-03 (`target.py` retries) are not in harden's files.
- **CI is checked only locally.** GitHub Actions was not run. Only the YAML was parsed, and the action SHAs were
  resolved with `git ls-remote`.
- **Integrator follow-up.** Before the next `FORCE_REBUILD`, `~/qnxvm-x86_64` needs the `.aegis-qnx-vm` marker.
  The running VM's tmux session is on the old default socket.
