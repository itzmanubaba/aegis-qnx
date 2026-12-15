# proto-py requests

proto-py (branch `mega/proto-py`) owns `host_sim/aegis_proto.py`, `host_sim/aegis_params.py`,
`host_sim/aegis_core.py` and `host_sim/tests/test_protocol_sync.py`, `test_timing_profile.py`, `test_proto_v2*.py`.
Everything below is a change in a file proto-py does not own, or a decision proto-py needs from its owner.

C-side observations come from a **read-only snapshot** of the qnx-core worktree, taken 2026-12-15 and copied to
proto-py's scratch dir. sha256 values:
`shared/aegis_proto_v2.h` dfcc8f82…, `shared/aegis_params_v2.h` bf043ffa… (an earlier copy, 1f039c6b…, did not
compile; see Q-1), `shared/vectors/v2_vectors.json` 1d25bc12…, `qnx_target/src/v2/aegis_wire.h` dfdea188….
qnx-core may have changed these since.

## To the integrator

- **I-1 Ownership note.** The task assigned proto-py only `aegis_proto.py`, `aegis_params.py`,
  `test_protocol_sync.py` and `test_timing_profile.py`. Contract §8 also gives proto-py
  `host_sim/aegis_core.py` (new) and `host_sim/tests/test_proto_v2*.py`, so proto-py created those:
  `test_proto_v2.py`, `test_proto_v2_params.py` and `test_proto_v2_core.py`. No other file was touched.
- **I-2 After merging qnx-core, rerun `host_sim/tests/test_protocol_sync.py`.** On this branch, four tests only
  warn (they do not skip) because the C files are absent:
  - `..._c_header_matches_python_when_present`
  - `..._c_vectors_match_python_when_present`
  - `..._c_wire_check_agrees_with_python_when_present`
  - `..._params_header_matches_python_when_present`

  Once `shared/aegis_proto_v2.h`, `shared/aegis_params_v2.h`, `shared/vectors/v2_vectors.json` and
  `qnx_target/src/v2/aegis_wire.h` are in the tree, these four run for real. Against the snapshot they all pass
  (see the report). If one fails after the merge, C and Python have drifted. Do not silence it.
- **I-3 Build the host binaries before the full suite.** `test_mock_target.py` skips with "run: make -C
  qnx_target host" if the mock binaries are absent. The skip gate (§0.6) counts that. Run the build step before
  `pytest` in CI.

## To qnx-core

- **Q-1 (fixed in the later snapshot; listed so the history is clear)** The first copy of
  `shared/aegis_params_v2.h` (sha 1f039c6b…) asserted `sizeof(aegis_params_block_t) == 12 + 8*6 + 8*8*8 + 8*12`,
  which is 668. The struct is 664 bytes (4+1+1+1+1 = 8, not 12), so `gcc` stopped with "static assertion
  failed: params block size". The later copy (bf043ffa…) compiles. Python mirrors the 664-byte layout
  (`PARAMS_V2_SIZE`).
- **Q-2 Golden PLANT_STATE vector vs §3.4.** In Appendix A / §3.10 the PLANT_STATE carries a policy record while
  header `flags = 0`. But §3.4 says the record is "all-zero when HAS_POLICY_RECORD is clear". `aegis_proto.open_`
  therefore rejects the golden frame with `padding`, and `aegis_v2_padding_ok()` in the snapshot does the same.
  The tag and sha are still byte-exact in Python and in `v2_vectors.json`. Please either:
  - set `flags = 1` in Appendix A and regenerate (the integrator edits CONTRACT.md); or
  - state that this vector is layout-only.

  proto-py's test `test_golden_plant_state_violates_its_own_padding_rule` pins the current behaviour: the frame
  is rejected as-is and accepted with `flags = 1`.
- **Q-3 Rules Python enforces that `aegis_v2_check()` does not.** The differential test lists these
  (`python_only_rule` in `test_protocol_sync.py`). Over 17,500 mutated frames, these are the only differences. In
  each case the frame violates the contract but C accepts it:
  1. `robot_id` unknown, or `n_joints != ROBOT_N[robot_id]`, when `expect_robot == 0`. Contract §3.9: "n_joints/
     robot_id match".
  2. `epoch != 0` on ESTOP_LATCH, OBS or POLICY_REPLY. Contract §3.3: "0 for other types".
  3. SAFE_CMD unknown `clamp` bits, `out_flags` bits or `reasons` bits, `state > 12`, `role` not in {1,2}, or
     `stop_cat > 3`. These matter on plantd's side, but plantd uses the same check.
  4. ESTOP_LATCH `reason` not in 1..4.
  5. POLICY_REPLY embedded record `n_joints` different from the header's.

  Please either add these to `aegis_v2_padding_ok()`/`aegis_v2_check()`, or say which ones you reject. proto-py
  will then relax Python and delete the matching line from `python_only_rule`, so the list only shrinks.
- **Q-4 libaegis_core ABI** (`host_sim/aegis_core.py` loads `qnx_target/build/{host,linux-mock,}/
  libaegis_core.so` or `$AEGIS_CORE_LIB`).
  - Export `aegis_v2_seal` and `aegis_v2_check` as plain, non-inline symbols, with the `aegis_wire.h`
    signatures and return codes: `AEGIS_REJ_OK = -1`, otherwise a 0-based index into the rejects order.
  - Export the filter entry points:
    ```c
    void *aegis_filter_new(int robot_id);
    int   aegis_filter_step(void *h, const aegis_v2_plant_state_t *, const aegis_v2_policy_record_t * /* or NULL */,
                            aegis_v2_safe_cmd_t *out);
    void  aegis_filter_free(void *h);
    ```
  - Please confirm or correct these. If yours differ, tell proto-py and `aegis_core.py` will follow.
    `test_real_libcore_matches_python` then compares C seal and check with Python on the golden vectors.
- **Q-5 Plausibility Δt.** The jump rule `|Δq| ≤ 3·dq_max·Δt + 0.01` needs a Δt. `PlantStateRx` uses
  the difference of `t_plant_ns` between the two accepted states (the plant clock), floored at 0. So a plant clock
  that does not advance leaves only the 0.01 rad slack. If QNX uses arrival
  time instead, say so and the reference model will follow.
- **Q-6 Record staleness window vs watchdog.** `POLICY_STALE_SEQ = 15` plant ticks is 30 ms, which is longer
  than the 25 ms watchdog. A record whose observation is 28 ms old is therefore accepted as "new". The watchdog
  bounds the time since the last *new* `policy_seq`, not the age of the observation behind `tau_ai`. This may be
  intended, since the policy period is 10 ms plus transport. `test_timing_profile.py` pins both numbers so that
  any change is deliberate. Consider `POLICY_STALE_SEQ ≤ 12`, or document the 30 ms bound.
- **Q-7 Hold gains for planar2.** `AEGIS_P2_KP_INIT/KD_INIT` have 8 entries (the 8th is 20/2). The contract gives
  7 values for gen3. `aegis_params.params_block()` uses the first `n` values for both robots and zeros the
  slots at index `n` and above, as your header comment says. Please confirm that planar2 also uses 60/60 and 8/8.
- **Q-8 Field name.** The contract tables leave the embedded record unnamed. C calls it `record`, Python calls
  it `policy_record`. The sync test maps the two explicitly (`C_FIELD_ALIAS`). Nothing to do unless you rename
  it again.
- **Q-9 `payload_declared_kg` in the hashed block.** Python sets it to the operator-declared payload
  (`PAYLOAD <kg>`), or 0.0 when none has been declared, never the robot's nominal payload. A declaration
  therefore changes `params_hash`. Please confirm this is what the C side hashes.

## To robot

- **R-1** `aegis_params.load_robot_params()` validates `aegis.robot.v1` as written in §2.4. It checks the digest,
  the robot/id/n values, that each per-joint array has exactly n finite numbers, that limits lie inside the hard
  stops, that the keep-out band is non-empty, and that `a_brake ≥ 2.0`. A hand-edited file without a
  regenerated digest is refused. `test_published_robot_params_validate` loads every
  `host_sim/world/robot/*/robot_params.json` that exists.
