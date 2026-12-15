# Fuzz stream report

Branch `mega/fuzz` (from `mega-cook` 99b41b9). Everything here ran on the Linux host through the
`qnx_target/compat/` shim. None of it is QNX evidence. No QNX guest access was used.

## What was built

- **`qnx_target/fuzz/`**: six libFuzzer harnesses, built with clang 18.1.3 and `-fsanitize=fuzzer,address,undefined`.
  - `fuzz_v1_rx`: the real `aegis_ctrl_step()` driven through an AF_UNIX datagram socketpair, so recvfrom truncation behaves as it really does.
  - `fuzz_v1_devparse`: the `/dev/aegis` estop/cmd parsers as the QNX resmgr and the Linux mock call them.
  - `fuzz_v1_status`: `aegis_audit_poll` plus the status JSON, checked by a strict RFC 8259 validator.
  - `fuzz_v1_cbf`: barrier filter, safe-stop and feasibility check.
  - `fuzz_v2_open`: CONTRACT §3 receive rules.
  - `fuzz_v2_devparse`: CONTRACT §4.9 grammar, plus conformance of the v1 estop node.

  Property oracles abort with `AEGIS-ORACLE <id>: ...`, and each one is tied to a review finding.
- **v2 reference** `v2/ref/aegis_v2_ref.h` (marked TEST DOUBLE, contract §10.3): SHA-256, HMAC-SHA256/128, the
  §3.9 stateless and stateful receive rules, and the §4.9 grammar. `make -C qnx_target/fuzz golden` checks it against FIPS 180-4
  (3 vectors), RFC 4231 (7 cases) and all five CONTRACT §3.10 golden frames (tag + sha256). The frames come from
  Appendix A, copied verbatim into `tools/gen_v2_vectors.py`; its output reproduced every §3.10 tag and sha256 exactly.
  `v2/real_adapter.h` turns on a differential against qnx-core's `aegis_v2_open()` once `shared/aegis_proto_v2.h` exists.
- **Campaign driver** `run.sh` → `tools/fuzz_campaign.py`. It works in rounds of libFuzzer fork mode, triages crash artifacts
  by replaying them standalone with gcc + ASan/UBSan (`common/replay_main.c`), and mutes oracles already found so later
  rounds look past them. It also does `-minimize_crash`, `-merge=1` corpus minimisation and an evidence manifest
  (`aegis.evidence.v2`). It takes `flock -s /tmp/aegis-evidence.lock`, pins to `taskset -c 8-47` and allows at most 32 workers.
- **Tests**:
  - `host_sim/tests/test_fuzz_replay.py`: golden check, clean replay of every corpus, and a strict-xfail test for
    every committed reproducer.
  - `host_sim/tests/test_fuzz_dashboard.py`: Hypothesis property tests of the dashboard API through the in-process
    TestClient, with no sockets bound. The v1 routes are tested now. The contract §5.12 v2 routes call `pytest.xfail`
    until they exist.
- `requirements.d/fuzz.txt` (hypothesis), `third_party/notices/fuzz.md`, `qnx_target/fuzz/README.md`,
  `qnx_target/fuzz/crashes/FINDINGS.json` (triage map: oracle → finding ids → owner).

## Commands run and real results

1. `sudo apt-get install clang llvm lld libclang-rt-18-dev` gave clang 18.1.3. `host_sim/.venv/bin/pip install hypothesis` gave 6.174.1.
2. `make -C qnx_target/fuzz golden` printed `ALL PASS (0 failure(s))`. The reference's verdict on the golden PLANT_STATE is
   `padding`; the other four are `ok`. This is contract inconsistency F-V2-01, filed in `docs/mega/requests/fuzz.md`.
3. Campaign 1 (`FUZZ_SECONDS=150 FUZZ_WORKERS=24`) was **aborted** by me during triage. The replay driver
   dumped core through apport at about 1 s per artifact. The run is kept as
   `codelab/evidence/fuzz/20261215T115921Z_1bf6fda-dirty_eeed_FAILED/` with `ABORTED.txt`.
4. Campaign 2 (`20261215T121418Z_2b05c57-dirty_69d0`) completed but is **superseded**, as explained in `SUPERSEDED.txt` (moved by the integrator to `codelab/evidence/fuzz/notes/20261215T121418Z_2b05c57-dirty_69d0_SUPERSEDED.txt`, because a file added after the run fails the manifest check):
   - It exposed a harness defect. `drain_all()` stopped at a zero-length datagram, so datagrams leaked into the next
     input and produced non-reproducible crashes (about 1900 in rounds 2-3 of `fuzz_v1_rx`). Triage already
     rejected them, because it replays each artifact in a fresh process.
   - CBF-OUTWARD fired only at an absurd state (q = -1.2e17 rad). The oracle was narrowed to plausible states.
5. **Campaign 3** (the committed result): `cd qnx_target/fuzz && FUZZ_SECONDS=180 FUZZ_WORKERS=24 ./run.sh`.
   - Run `codelab/evidence/fuzz/20261215T123313Z_9cdac98_f4a1/`, at git 9cdac98, clean tree.
   - Ran 12:33:13 to 12:52:03 UTC.
   - 24 workers × 180 s = **72 CPU-min per harness**, 432 CPU-min in total.

   | Harness | Execs (last fork-stat line) | cov / ft | Corpus (files / bytes) | Signatures |
   |---|---|---|---|---|
   | fuzz_v1_rx | 5,144,813 | 1234 / 1154 | 185 / 100,990 | RX-LEN, RX-NONFINITE, RX-REPLAY |
   | fuzz_v1_devparse | 88,667,084 | 408 / 379 | 164 / 6,279 | DEV-NUL, DEV-TRUNC, DEV-MOCKDIFF |
   | fuzz_v1_status | 6,286,615 | 532 / 430 | 71 / 18,850 | STATUS-JSON |
   | fuzz_v1_cbf | 96,333,601 | 307 / 256 | 56 / 1,821 | CBF-NONFINITE, CBF-STOPDRIVE, CBF-FEASIBLE |
   | fuzz_v2_open | 18,465,705 | 216 / 190 | 43 / 21,001 | none (the reference stayed self-consistent) |
   | fuzz_v2_devparse | 188,488,528 | 226 / 226 | 100 / 1,723 | V1-ESTOP-RELEASE |

   Total committed corpus is 148 KB (apparent size; `du` shows 2.5 MB of disk blocks), well under the 5 MB limit. The **11 minimised reproducers** are in
   `qnx_target/fuzz/crashes/<harness>/ORACLE_<id>.{bin,json}`. They are filed as FZ-1..FZ-11 in `docs/mega/requests/fuzz.md`
   and backed by findings NET1-04, L-11, L-02 (×2), CBF3-02/L-10, CBF3-01/CBF1-05/L-16, RESMGR1-04 (×2), RESMGR1-07, L-28, L-09/RESMGR1-02.
   No sanitizer signature appeared among the triaged artifacts. Triage covers the 400 smallest per round; the rest,
   mostly duplicates, were not replayed.
6. `flock /tmp/aegis-net.lock host_sim/.venv/bin/python -m pytest -q -rxX tests/test_fuzz_replay.py tests/test_fuzz_dashboard.py`
   (in `host_sim/`) gave **10 passed, 19 xfailed**. The xfails are:
   - 11 strict reproducers (fuzz);
   - 3 strict dashboard reproducers (WEB2-05, WEB1-08, WEB2-02);
   - 5 v2 routes not yet implemented.

   With `--runxfail`, the three dashboard reproducers fail with:
   - `rogue?duration=nan -> HTTP 200`;
   - `duration=1000000000.0 -> HTTP 200, applied 10.0`;
   - `counts [100, 100]: pending 200, contract wants 100`.

## What does not work yet / limits

- **No real v2 code was fuzzed.** qnx-core's `aegis_v2_open`, the §4.9 parser and `aegis_status_render` did not exist on any
  branch I could see. `fuzz_v2_*` exercise my contract reference (a test double), plus the shipped v1 estop node.
  The adapter prototype in `v2/real_adapter.h` is unverified. Assignment L-31(fuzz) is therefore only partly met:
  the harness and differential hook are ready, but no differential run has happened.
- No v2 status-serializer harness: there is nothing to call yet. The v1 status harness covers the shipped serializer.
- The dashboard v2 property tests (fault bounds and non-finite → 422, applied-value echo, MARK grammar, scenario
  select, token check) are written but xfail-pending until ui-back's routes merge. Their header and meta-tag names
  follow my reading of §5.12.
- The oracles RX-TAU, RX-ESTOP, RX-WATCHDOG, DEV-REF, STATUS-NOLF, STATUS-TRUNC, CBF-OUT and plausible-state
  CBF-OUTWARD (CBF2-02) did not fire in 72 CPU-min each. That is a negative result, not evidence that those properties hold.
- The v1 rx harness uses AF_UNIX datagrams on Linux, so QNX io-sock/UDP specifics are not exercised.
- Root `make fuzz` is requested from harden (R-1). Until then, use `qnx_target/fuzz/run.sh`.
