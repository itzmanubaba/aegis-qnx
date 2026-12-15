# Requests from the fuzz stream

Every item below comes from a run that was actually executed. Reproducers replay with
`qnx_target/fuzz/build/replay/<harness> <file>` (`make -C qnx_target/fuzz replay`, gcc + ASan/UBSan) or
with the libFuzzer binary. Each one is a strict-xfail test in `host_sim/tests/test_fuzz_replay.py`, so the
fix makes that test XPASS, which fails the run: then delete the reproducer's `.bin`/`.json` pair, or keep it
and remove it from FINDINGS. Campaign: `codelab/evidence/fuzz/20261215T123313Z_9cdac98_f4a1/`.

## To integrator / harden

- **R-1 Root `make fuzz`** (contract §6.1): `fuzz: ; FUZZ_SECONDS=$(or $(FUZZ_SECONDS),60) qnx_target/fuzz/run.sh`.
  `run.sh` builds, takes `flock -s /tmp/aegis-evidence.lock`, pins to CPUs 8-47 and caps workers at 32.
- **R-2 Toolchain**: libFuzzer needs `clang` and **`libclang-rt-18-dev`** (Ubuntu 24.04). Without it, the link
  fails with a missing `libclang_rt.fuzzer-x86_64.a`. Both are installed on this host now. The replay tests need only gcc.
- **R-3 Python dep**: `requirements.d/fuzz.txt` (hypothesis, MPL-2.0, test-only, not vendored) must go into
  `make setup`. hypothesis 6.174.1 was installed into `host_sim/.venv` for these runs.
- **R-4 `.gitignore`**: `qnx_target/fuzz/.gitignore` ignores `build/` and `work/`. Nothing is needed at the root.

## To integrator + qnx-core + proto-py: contract inconsistency

- **F-V2-01 (CONTRACT §3.10 vs §3.4/§3.9)**: the golden PLANT_STATE frame (Appendix A, tag
  `2c4e7ac198c9380adfa75e4ef1b74478`) has header `flags = 0`, i.e. HAS_POLICY_RECORD is clear. But bytes 704..815 hold a
  non-zero policy record (62 non-zero bytes). §3.4 says the record is "all-zero when HAS_POLICY_RECORD is
  clear", and §3.9 rejects non-zero padding/reserved bytes (`padding`). A receiver that follows §3.9 therefore
  **rejects the golden frame** with `padding` (measured with the fuzz reference: `make -C qnx_target/fuzz golden`
  prints `reference receive verdict: padding`). The same frame with flags bit0 set and re-sealed is accepted.
  Fix one of the two: set `flags=1` in Appendix A and regenerate the tag/sha256, or drop the "all-zero" rule.
  Until then the fuzz reference treats the §3.4 rule as normative.

## To qnx-core (owner of `qnx_target/src/**`, `shared/protocol.h`): real findings in shipped v1 code

| # | Oracle | Finding(s) | Reproducer | Observed (verbatim from the replay) |
|---|---|---|---|---|
| FZ-1 | RX-LEN | NET1-04 | `qnx_target/fuzz/crashes/fuzz_v1_rx/ORACLE_RX-LEN.bin` | `58-byte datagram passes the v1 validator after truncation to 56 bytes` |
| FZ-2 | RX-REPLAY | L-11 | `.../fuzz_v1_rx/ORACLE_RX-REPLAY.bin` | `packet seq=0 accepted after seq=1` |
| FZ-3 | RX-NONFINITE | L-02 | `.../fuzz_v1_rx/ORACLE_RX-NONFINITE.bin` | `non-finite plant state q=(-nan,-nan) dq=(3.00922,8.44425e+14) accepted; state=NOMINAL tau_safe=(0,0)` |
| FZ-4 | CBF-NONFINITE | L-02 | `.../fuzz_v1_cbf/ORACLE_CBF-NONFINITE.bin` (5 B) | `non-finite state q=(-nan,-3.2) dq=(-12,-12): AI torque (-100,-100) passed as (-18,-14) mask=0x44` |
| FZ-5 | CBF-STOPDRIVE | CBF3-02, L-10 | `.../fuzz_v1_cbf/ORACLE_CBF-STOPDRIVE.bin` | `safe-stop at rest q=(2.2463,0.0000) commands j0 -18.000 Nm (gravity 1.951)` (full saturation torque during a "safe stop" at rest, just past q_max) |
| FZ-6 | CBF-FEASIBLE | CBF3-01, CBF1-05, L-16 | `.../fuzz_v1_cbf/ORACLE_CBF-FEASIBLE.bin` | `aegis_cbf_feasible accepted param #1 = 0` (inertia[0] = 0 accepted as feasible) |
| FZ-7 | DEV-NUL | RESMGR1-04 | `.../fuzz_v1_devparse/ORACLE_DEV-NUL.bin` | `estop write of 2 bytes containing NUL accepted as 1` |
| FZ-8 | DEV-TRUNC | RESMGR1-04 | `.../fuzz_v1_devparse/ORACLE_DEV-TRUNC.bin` | `cmd write of 64 bytes accepted as 2 after parsing only 63 bytes` (the resmgr handler copies 63 bytes, acks `total`, and acts on the prefix) |
| FZ-9 | DEV-MOCKDIFF | RESMGR1-07 | `.../fuzz_v1_devparse/ORACLE_DEV-MOCKDIFF.bin` | `estop write: QNX applies nothing/EINVAL -1, Linux mock applies 1 action(s) (first 0)` (the mock splits on `\n` and applies a line that the QNX resmgr rejects, so mock-based tests do not represent QNX) |
| FZ-10 | STATUS-JSON | L-28 | `.../fuzz_v1_status/ORACLE_STATUS-JSON.bin` | `invalid JSON (not a number ...) at byte 180 near "estop":0,"q":[-nan,-3.0000],...` (printf `%.4f` writes `-nan`; contract §4.10 requires `null` + `data_invalid`) |
| FZ-11 | V1-ESTOP-RELEASE | L-09, RESMGR1-02 | `.../fuzz_v2_devparse/ORACLE_V1-ESTOP-RELEASE.bin` (2 B: node 0, `"0"`) | `v1 /dev/aegis/estop releases ESTOP on a 1-byte write` (contract §4.9: the estop node is latch-only; release is a two-step RESET/ENABLE on `estop_reset`) |

Suggested fixes follow the review findings cited. For FZ-1, use `recvfrom(..., MSG_TRUNC)` into a buffer one byte larger,
with `n == sizeof` exactly. For FZ-2, reject `seq <= last`. For FZ-3/4, reject non-finite state at drain and make
the filter fail safe. For FZ-6, bounds in `aegis_cbf_feasible`. For FZ-7/8, reject on NUL and on writes longer than the buffer
(EMSGSIZE). For FZ-9, make the mock parse the whole write exactly like the resmgr. For FZ-10, emit `null`.

**Not found** in 72 CPU-min per harness (property held for every input executed; this does not show the property holds in general):
RX-TAU, RX-ESTOP, RX-WATCHDOG, DEV-REF, STATUS-NOLF, STATUS-TRUNC, CBF-OUT, and **CBF-OUTWARD restricted to
plausible states** (within 0.5 rad of the box, |dq| <= 3 dq_max). Campaign 2 hit CBF-OUTWARD only at q = -1.2e17 rad.
That is an absurd state, which falls under L-02's missing plausibility window rather than CBF2-02, so the oracle was narrowed.
No sanitizer (ASan/UBSan) signature appeared among the triaged crash artifacts. Triage replays the 400 smallest new artifacts per round; the rest, mostly duplicates of the same oracle, were not replayed. The retained libFuzzer logs, which keep the last 20 kB per round, contain no `Sanitizer` line.

## To qnx-core (v2): differential hook

`qnx_target/fuzz/v2/real_adapter.h` assumes `int aegis_v2_open(uint8_t type, const uint8_t *key, const uint8_t
*buf, size_t len, void *out)` returning 0 on accept (contract §9 wording). When `shared/aegis_proto_v2.h` lands,
the Makefile switches on `-DAEGIS_HAVE_V2_CORE=1`, and `LIBAEGIS_CORE=<path to host lib>` must be passed. If the
real prototype differs, tell fuzz or adjust only that adapter file. Please also export the §4.9 parser and
`aegis_status_render` so that `fuzz_v2_devparse` and a v2 status harness can diff against them.

## To ui-back / scenarios (owner of `host_sim/dashboard_server.py`, `host_sim/bridge.py`)

Hypothesis reproducers (strict xfail in `host_sim/tests/test_fuzz_dashboard.py`), measured through the in-process TestClient:

- **FZ-12 (WEB2-05)**: `POST /api/fault/rogue?duration=nan` returns HTTP 200 with `"duration":null`; the fault is
  applied for 0.1 s (`max(0.1, min(nan, 10))`). `-inf` gives 0.1 s; `freeze?duration=inf` gives 5.0 s. Contract §1.5 requires 422.
- **FZ-13 (WEB1-08)**: `rogue?duration=1e9` returns 200, applies 10.0 s and echoes `1e9`. Contract: 422, never clamp silently.
- **FZ-14 (WEB2-02)**: two `POST /api/fault/corrupt?count=100` leave `corrupt_pending == 200`. Contract: `max(pending, count)`.
- The v2 routes (`/api/fault/{name}`, `/api/target/mark`, `/api/scenario/select`, token check) are xfail-pending.
  They run automatically once the routes exist. They expect the token from `<meta name="aegis-token">` and the header
  `X-Aegis-Token`. Tell fuzz if those names differ.

## Integrator resolution (merge into mega-cook, 2026-12-15)

- `real_adapter.h` now binds the real libcore entry point `aegis_v2_check(type, key, buf, len, n, robot)` from
  `qnx_target/src/v2/aegis_wire.h` (the `aegis_v2_open(...) == 0` declaration did not link).
- The V2-DIFF oracle is split. `V2-DIFF-ACCEPT` (real accepts, reference rejects) is the hazard direction and stays
  armed. `V2-DIFF-STRICT` (real rejects, reference accepts) fired only because the fuzz reference TEST DOUBLE lacks the
  SAFE_CMD/OBS padding, sphere-kind and record-reserved rules; mute it with `AEGIS_FUZZ_MUTE=V2-DIFF-STRICT`.
- Real finding from the first 90 s differential run: the real parser accepted ESTOP_LATCH with any `reason`.
  Fixed in `aegis_wire.h` (reason must be 1..4, contract §3.7). After the fix a 120 s `-fork=32` run with STRICT muted
  ended `crash: 0/0/0`, log in `codelab/evidence/integrator/fuzz_v2_open_diff_120s.txt`.
- FZ-12/13/14 XPASSed against ui-back's dashboard; the strict xfails were retired. The v2 route tests run for real
  against `dashboard_server.create_app` with unix-dgram echo stand-ins (labelled TEST DOUBLE) for plantd/brain.
- Still open: no root `make fuzz` target (R-1), no v2 status-serializer harness.
