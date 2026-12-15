# AEGIS fuzzing (`qnx_target/fuzz/`)

Host-only (Linux) coverage-guided fuzzing of the safety core's input surfaces, built with
clang 18 libFuzzer + AddressSanitizer + UndefinedBehaviorSanitizer through the existing
`qnx_target/compat/` shim. Nothing here runs on, or is evidence about, the QNX guest.

| Harness | Code under test | Input model | Property oracles (`AEGIS-ORACLE <id>`) |
|---|---|---|---|
| `fuzz_v1_rx` | real `aegis_ctrl_step()` (`src/aegis_ctrl.h`) fed via an AF_UNIX datagram socketpair | records `ctl:u8 len:u16 payload`; ctl can fix magic/version/CRC, toggle ESTOP, advance the clock | RX-LEN, RX-REPLAY, RX-NONFINITE, RX-TAU, RX-ESTOP, RX-WATCHDOG |
| `fuzz_v1_devparse` | `aegis_dev_parse_estop/cmd` (`src/aegis_dev.h`) as the QNX handler calls them (63-byte buffer) and as the Linux mock FIFO does (strtok on newlines) | node bit + raw write | DEV-NUL, DEV-TRUNC, DEV-MOCKDIFF, DEV-REF |
| `fuzz_v1_status` | `aegis_audit_poll()` + `aegis_dev_status_json()` | two snapshots from fuzz bytes | STATUS-NOLF, STATUS-JSON (strict RFC 8259 validator, `common/json_strict.h`), STATUS-TRUNC |
| `fuzz_v1_cbf` | `aegis_cbf_filter`, `aegis_cbf_safe_stop`, `aegis_cbf_feasible` (`src/cbf_filter.h`) | raw-bit or plausible floats per field, `-L` latency | CBF-OUT, CBF-NONFINITE, CBF-OUTWARD, CBF-STOPDRIVE, CBF-FEASIBLE |
| `fuzz_v2_open` | CONTRACT §3 receive rules: reference implementation `v2/ref/aegis_v2_ref.h` (**TEST DOUBLE**, §10.3); differential against qnx-core's `aegis_v2_open()` when `shared/aegis_proto_v2.h` exists | sel byte (expected type, fix header, re-seal with key) + frame | V2REF-SEAL, V2REF-MACBIT, V2-DIFF |
| `fuzz_v2_devparse` | CONTRACT §4.9 grammar (reference) + the shipped v1 estop node | node byte + write | V2REF-*, V1-ESTOP-RELEASE |

Every sanitizer report (heap/stack overflow, UB such as signed overflow or invalid float->int
conversion) is a finding too.

## Commands

```sh
make -C qnx_target/fuzz              # libFuzzer binaries -> build/fuzz/   (needs clang + libclang-rt-18-dev)
make -C qnx_target/fuzz replay       # gcc + ASan/UBSan standalone replay drivers -> build/replay/
make -C qnx_target/fuzz golden       # reference vs FIPS 180-4, RFC 4231, CONTRACT §3.10 golden vectors
FUZZ_SECONDS=60 qnx_target/fuzz/run.sh                     # all harnesses, 8 workers each
FUZZ_SECONDS=150 FUZZ_WORKERS=24 qnx_target/fuzz/run.sh    # what the committed campaign used
host_sim/.venv/bin/python -m pytest host_sim/tests/test_fuzz_replay.py host_sim/tests/test_fuzz_dashboard.py
```

`run.sh` takes `flock -s /tmp/aegis-evidence.lock`, pins workers to CPUs 8-47 (`FUZZ_CPUS`) and
refuses more than 32 workers. Per harness it fuzzes in rounds (`-fork=N -ignore_crashes=1`),
replays every crash artifact through the standalone driver to get its signature, mutes an oracle
once it has been seen (env `AEGIS_FUZZ_MUTE`) so later rounds look past it, keeps the smallest
input per signature, minimises it (`-minimize_crash`), and merges the corpus (`-merge=1`).
Output: `corpus/<harness>/`, `crashes/<harness>/<signature>.{bin,json}` and an evidence run
directory `codelab/evidence/fuzz/<run_id>/` (manifest.json, summary.json, raw libFuzzer logs).

## Layout

- `common/` oracle macro and bounded reader, strict JSON validator, standalone replay `main`.
- `v1/` harnesses for the code shipped today. `v2/` contract-v2 harnesses and the reference.
- `tools/gen_v2_vectors.py` CONTRACT Appendix A verbatim (golden frames as seeds); `tools/make_seeds.py` seeds;
  `tools/v2_golden_check.c`; `tools/fuzz_campaign.py` campaign driver.
- `crashes/FINDINGS.json` hand-written triage map: oracle id -> review finding ids + owner stream.

## Limits (honest)

- The v2 harnesses fuzz a reference written by the fuzz stream from the contract, not qnx-core's
  code, which did not exist on `mega-cook` when this was written. `v2/real_adapter.h` assumes the
  §9 prototype `aegis_v2_open(type, key, buf, len, out*)`; it is unverified until the header lands.
- The v1 rx harness drives `aegis_ctrl_step()` over an AF_UNIX socket on Linux; io-sock/UDP
  behaviour on QNX (e.g. truncation flags) is not exercised.
- Oracles encode properties from the review findings and the contract; a hit means "this property
  is violated", and the triage map says which finding it supports.
