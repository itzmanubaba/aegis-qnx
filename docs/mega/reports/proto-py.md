# proto-py report

The proto-py stream is on branch `mega/proto-py`, based on `mega-cook` 99b41b9. The work is a Python mirror of
wire protocol v2 and the shield parameters for the real robot. Sync tests run the C headers through the real C
preprocessor, compile them and run them, so C and Python cannot drift without a test failing.

## Built

### `host_sim/aegis_proto.py` (v2 added, v1 kept)

- **v1 is kept unchanged and still importable**: `pack_plant`, `unpack_cmd`, `PLANT_FMT`, etc. These are used by
  bridge.py, plant.py, policy.py and the dashboard.
- **One layout table per message.** There is a field table each for the header, hsphere, policy record,
  PLANT_STATE, SAFE_CMD, ESTOP_LATCH, OBS and POLICY_REPLY. Offsets, sizes and struct formats are derived from
  the table. Sizes are asserted: 32, 32, 112, 832, 216, 64, 260 and 160 bytes.
- **Dataclasses**: `Header`, `HSphere`, `PolicyRecord`, `PlantState`, `SafeCmd`, `EstopLatch`, `Obs`,
  `PolicyReply`.
- **Constants and enums**: message types, robots, sphere kinds, roles, stop categories, the 13 states with
  their priority order, the 24 reason bits, the clamp/out/rflags/sensor bits, and the 20 status `rejects` keys.
- **Packing and sealing**: `pack_*`/`unpack_*`, `seal`, `pack_sealed`, `seal_record`.
  - MAC = HMAC-SHA256 truncated to 16 bytes, compared in constant time.
  - The packer refuses non-zero values in joint slots ≥ n.
- **`open_(msg_type, key, frame, *, expect_n, expect_robot, check_finite)`** checks in the §3.9 order: len,
  magic, version, type, njoints, robot, flags, MAC, padding, then optionally nonfinite.
  - It raises `ProtoError(reason)`, and each reason is a status `rejects` key.
  - On ESTOP_LATCH a MAC failure is reported as `estop_mac`.
  - Padding rules cover:
    - unused joint slots (`-0.0` is not zero);
    - reserved fields;
    - unused spheres all zero, and the kind of used spheres;
    - unknown sensor, clamp, out and reason bits;
    - state, role and stop ranges;
    - ESTOP action and reason;
    - OBS `obs_dim` ≤ 48 and its padding;
    - epoch = 0 where required;
    - the embedded record's structure.
- **`open_record(key, rec, twin=)`** checks a policy record. Its reasons are `policy_wrong_twin`, `policy_mac`,
  `flags` and `padding`.
- **Stateful reference receivers**:
  - `PlantStateRx` (QNX §3.9): pins session and peer, allows a switch only after 500 ms of quiet, and commits
    the switch only when the frame is accepted. It also checks replay, seq_jump, nonfinite and implausible,
    raises SENSOR_FAULT after 3 bad frames in a row, and enforces the record rules (stale > 15, session, MAC,
    twin, new/no_news/new_session).
  - `SafeCmdRx` (plantd): ack window, epoch fencing with takeover counting, strict seq, `|tau|` ≤ tau_max, and
    20 ms freshness.
  - `ReplayGuard`: a bounded ESTOP (session, seq) guard.
- **Keys**:
  - `load_keys(dir, names)` refuses: a missing directory, a directory or key file with group or world bits,
    symlinks (`O_NOFOLLOW`), non-regular files, a wrong size, and unknown or path-like names.
  - `write_key` uses `O_EXCL` and mode 0600. `key_fp` = sha256[:8].
  - Key bytes are never printed.
- **`golden_vectors()`** rebuilds the seven §3.10 vectors through the dataclass API.

### `host_sim/aegis_params.py`

- **v1 is unchanged except one fix**: `margin_pct()` now returns 0 instead of 100 for a non-finite h (WEB2-01).
- **`load_robot_params()` / `validate_robot_params()`** read `aegis.robot.v1`. A missing file is a loud error,
  never a fallback. They check:
  - schema, robot, id and n;
  - per-joint arrays: length n, finite, numeric;
  - limits inside the hard stops, and a non-empty keep-out band;
  - `a_brake` ≥ 2;
  - the sha256 digest.
- **Constants**: the §3.9/§4 constants live once in `V2_FLOATS`/`V2_COUNTS`, with `DESIGN_VALUES` and the SS2
  hold gains. Helpers: `t_eff`, `ecbf_gains`, `ssm_scale` (NaN gives 0), `box_velocity_bounds`, `h_joint`.
- **`params_block()` / `params_hash()` / `params_json()`** mirror qnx-core's 664-byte `aegis_params_block_t`.
  - Runtime -L, the watchdog and the declared payload are part of the hash.
  - -L is refused outside [1, 80] ms and the watchdog outside [5, 200] ms.

### `host_sim/aegis_core.py` (new)

- This is a ctypes wrapper for `libaegis_core.so`: `seal`, `open_` and `Filter`. It has no Python fallback.
- If the library is missing, `CoreLibMissing` is raised with the build command. If symbols are missing,
  `CoreError` is raised.
- seal and check use the ABI of qnx-core's `aegis_wire.h`: `AEGIS_REJ_OK = -1`, otherwise the 0-based index
  into the rejects keys.

### Tests

| file | what it checks | count |
|---|---|---|
| `tests/test_protocol_sync.py` | contract vs Python vs C | 36 |
| `tests/test_proto_v2.py` | the protocol itself | 69 |
| `tests/test_proto_v2_params.py` | robot params, constants, params block | 25 |
| `tests/test_proto_v2_core.py` | `aegis_core` wrapper | 5 |
| `tests/test_timing_profile.py` | v1 and v2 timing | 25 |

**`tests/test_protocol_sync.py`** keeps the v1 tests and adds:
- **Contract vs Python:**
  - It parses CONTRACT.md: the §3.3–3.6 tables, the inline §3.7/§3.8/hsphere layouts, the flags, enums and
    magics, §4.7 states, §4.8 reasons, the §4.10 `rejects` order, the §3.10 golden table (tags, sha256, key
    fingerprints) and the full ESTOP hex.
  - It compares all of these with `aegis_proto`.
- **C vs Python, for `shared/aegis_proto_v2.h`, `shared/aegis_params_v2.h`, `v2_vectors.json` and
  `aegis_wire.h`:**
  - The headers go through `gcc -E -dD`, which expands the X-macros.
  - Structs, constants, the `AEGIS_V2_OFF_*` defines and every `AEGIS_P2_*` param (with unit factors) are
    parsed and compared.
  - Every field is compiled with `offsetof`/`sizeof` `_Static_assert`s.
  - A compiled probe reads state names and priorities, reason and reject names, and frame lengths back from the
    header's own functions.
  - The test fails on any `AEGIS_P2_*` define that has no Python mirror.
  - **Differential test:** `aegis_v2_check()` is built into a shim `.so` and compared with `open_` on 17,500
    mutated frames. Only five listed Python-stricter rules may differ.
- **Self-test:** the same checks run on a reference header rendered from Python (marked TEST DOUBLE §10.3).
  Thirteen negative controls each fail for the intended reason:
  - in the protocol header: type change, shifted field, state code, state priority, reason bit, reject order,
    offset define, flags mask, frame length;
  - in the params header: a value, a field order, a ms-unit value, an unmapped define.

**`tests/test_proto_v2.py`**:
- RFC 4231 HMAC-SHA256 cases 1–7, including truncated case 5, and FIPS 180-4 SHA-256 vectors.
- The §3.10 golden vectors byte-exact.
- Seeded round-trip properties: 400 frames per message type and 1,000 records. Each frame packs, opens and
  repacks to identical bytes.
- Every single-bit flip of four golden frames is rejected.
- A wrong key is accepted by nothing (NC-3).
- Type domain separation (NET1-05).
- Each field rule (NET1-06), oversize and short datagrams (NET1-04), nonfinite, ESTOP, OBS, PLANT_STATE padding
  and record rules.
- The stateful receivers: pinning, the 500 ms switch, replay, seq_jump, peer, sensor fault, record stale (15),
  session, MAC, twin, ack window, epoch fencing and takeover, tau limit, freshness, replay guard.
- `load_keys` refusals (8 cases), plus the v1/v2 distinction.

**`tests/test_proto_v2_params.py`**:
- Validation, using a planar2 fixture built from the v1 constants (TEST DOUBLE).
- The digest rule, and refusal of a hand-edited file.
- SSM, box bounds and h_joint.
- The block layout, hash sensitivity (limits, latency, watchdog, payload), and JSON safety.

**`tests/test_proto_v2_core.py`**:
- The missing-library and missing-symbol errors.
- ctypes plumbing against a gcc-built C test double (not HMAC, not the shield).
- `test_real_libcore_matches_python` checks the real library when it exists; otherwise it warns.

**`tests/test_timing_profile.py`** (v1 kept):
- Each v2 timing value is checked against the contract sentence that defines it.
- Ordering relations are checked:
  - watchdog = 2.5 policy periods (AI3-04);
  - the plant's stale-command fallback comes no later than the QNX watchdog;
  - hang < bind-fail exit < session-switch;
  - the ack window covers the freshness window;
  - T_eff covers L.

### Findings addressed (Python side)

- **L-24 (py):** the N-joint v2 mirror (up to 8 joints) with robot_params for planar2 and gen3.
- **REALISM1-05(d):** no more fixed 2-tuples. The schema is mirrored, with sync tests.
- **NET1-05:** a type byte under the MAC, a key per type and distinct sizes are tested.
- **NET1-06:** unknown flags and padding are rejected, reject counters are split by cause, and little-endian is
  explicit.
- **NET1-04:** exact length is enforced.
- **WEB2-01:** NaN in `margin_pct` is fixed.
- **FAILOVER2-05 / CBF2-04:** -L, the watchdog and the declared payload change `params_hash`.

## Commands run and real results

All Python runs used `/home/cc/work/aegis-qnx/host_sim/.venv` (Python 3.12.3). The suite ran from the
worktree's `host_sim/`.

- **Full host suite:** `timeout 580 flock /tmp/aegis-net.lock .venv/bin/python -m pytest -q -rs -p
  no:cacheprovider tests/` gave **187 passed, 6 warnings in 47.84s**.
  - The warnings are the four "not in tree yet (qnx-core merge pending)" sync warnings plus two from
    other code.
  - Before that I built the mock binaries with `make -C qnx_target host` (a build, not under flock, since it
    binds no ports).
  - An earlier run without `host_sim/.venv` in the worktree had one failure: `test_mock_target.py::
    test_mujoco_backend_failover_zero_violations` tried to spawn `host_sim/.venv/bin/python`. After I added an
    untracked symlink, which `.git/info/exclude` already ignores, `tests/test_mock_target.py` gave 7 passed.
    This is an environment issue, not a code change.
- **proto-py files alone:** 160 passed. By file: sync 36, v2 69, params 25, core 5, timing 25.
- **Golden vectors:** Appendix A (python3) and `aegis_proto.golden_vectors()` both reproduce all 7 tags and
  sha256 values of §3.10.
- **Against qnx-core's C:** I ran the sync functions on a read-only copy of qnx-core's unmerged headers. The
  output and the sha256 of each input are in `codelab/evidence/proto-py/c_sync_snapshot.txt`; the script is
  `c_sync_check.py`.
  - Proto header: OK. 8 structs, 77 offset defines and the runtime probe agree.
  - `v2_vectors.json`: OK, byte-identical to Python.
  - Params header: compiles, and the block and all `AEGIS_P2_*` values agree.
  - Differential: 17,500 frames, **0 unexplained differences**. 709 frames differ only where Python is
    stricter; these are filed as Q-3.
  - An earlier copy of `aegis_params_v2.h` failed to compile (`static assertion failed: params block size`, 668
    vs 664). The later copy compiles (Q-1).

## What does not work yet / limits

- **The C-side sync is not exercised in this branch's own test run.** The C headers are not on this branch, so
  those four tests only warn. They were run against a snapshot, and the integrator must see them pass after the
  qnx-core merge (request I-2).
- **`libaegis_core.so` does not exist yet**, so `aegis_core` was tested only against a C test double. The filter
  ABI is my reading of the contract (Q-4).
- **The golden PLANT_STATE vector is rejected** by both Python and C with `padding`, because of the §3.4 flags
  rule. The contract needs a fix (Q-2).
- **Python is stricter than `aegis_v2_check()` in five listed places** (Q-3). These are not bugs on either side
  until qnx-core decides.
- **`PlantStateRx`, `SafeCmdRx` and `ReplayGuard` are reference models for tests.** They are not the QNX or
  plantd implementation. Plausibility Δt uses the plant clock (Q-5).
- **The record staleness window (30 ms) is longer than the watchdog (25 ms)** (Q-6). It is pinned and filed, not
  changed.
- **No real `robot_params.json` exists on this branch.** The robot stream owns them. The loader was tested on a
  planar2 TEST DOUBLE fixture.
- **No QNX guest was touched.** proto-py is not the integrator.

Requests: `docs/mega/requests/proto-py.md`.
