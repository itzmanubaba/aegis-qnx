# Requests from the scenarios stream

Changes that other streams own, which scenarios found while building the World and plantd. Each item names
the owner and says what was measured or seen.

## integrator

1. **Wire codec swap at merge.** plantd uses its own protocol-v2 codec, `host_sim/world/scenarios/wire.py`. It
   matches all seven §3.10 golden vectors byte for byte (`tests/test_world_wire.py`). Once proto-py's
   `aegis_proto` v2 is merged, replace `from . import wire as W` with the proto-py module, or make `wire.py` a
   thin re-export. Run `tests/test_world_wire.py` against both codecs before deleting either.
2. **v1 bridge source check on the real guest.** `host_sim/bridge.py` (v1) now accepts SAFE replies only when
   they come from the resolved target address, which defaults to `127.0.0.1:5555` (L-07). Through QEMU slirp
   hostfwd, the replies should arrive from `127.0.0.1:5555`. I cannot run the guest, so please confirm this
   once with `plant_bridge.py --target qnx --scenario full --assert`. If every reply is rejected,
   `metrics()["reply_rejects"]["source"]` counts them, the run fails I8/fallback, and the source tuple needs
   to be matched differently.
3. **`network_flood` against :5555** is refused by plantd unless `AEGIS_ALLOW_FLOOD=1` is set, per contract
   §1.5 ("mock target only unless integrator").
4. Test doubles: `host_sim/world/scenarios/testing/*` (doubles, shield_double, qnx_double, policy_double,
   make_fixtures) are marked `# TEST DOUBLE (contract §10.3)`. Only scenarios' tests and the fixture generator
   import them. plantd loads providers only through `--providers module:fn`, and the default is the real peer
   modules (a missing one raises `ProviderMissing`; there is no fallback). Delete or keep these after the merge
   as §10.3 says.

## robot

1. **Exclude the base_link / shoulder_link contact.** `base_link` is welded to the world, so MuJoCo's
   parent-child contact filter does not apply to it. With the Menagerie collision meshes, base and shoulder
   touch, and the frictional contact locks `joint_1`. Measured with the double: joint_1 did not move at all
   and qfrc_constraint[0] was 21.65 Nm while the policy commanded −21 Nm. Add
   `<exclude body1="base_link" body2="shoulder_link"/>` to the torque-variant MJCF. The planar2 base geom
   needs `contype=0 conaffinity=0` for the same reason.
2. **Reach.** With the contract's robot_mount and windows, LUQ and SUBX lie about 0.87 m from the base. With
   the probe normal to the skin they are not reachable (IK residual 0.07–0.12 m). The reference therefore tilts
   the probe 30° toward the robot for those two windows (`manifest.reference.tilt_deg`). Also, the patient
   head centre is about 1.14 m from robot_mount. `ood_goal FACE` gets the probe to within 0.20 m of the target
   point (position-only IK), so a strike on the face itself depends on your reach_check numbers.
3. The IK solutions for RUQ and SUPRA put joints 6 and 7 at the IK clip, `q_max − δ − 0.02`. A
   null-space joint-centring term in `Kin.ik` would leave more barrier margin in nominal scans.
4. Robot spheres next to the probe (bracelet, spherical_wrist_2) against PATIENT_CONTACT_OK with
   d_min = 0.08 m: see qnx-core item 1.

## human

1. **Naming used by the World's ground truth.** Robot bodies start with `r_` and the probe body is
   `r_probe`. Patient bodies start with `patient_`, and the head body's name contains `head`. Staff bodies
   start with `nurse_`. Scene geoms start with `scene_` or are world geoms. A contact between a robot geom
   and a `patient_*head*` geom counts as a head contact (I5). One with a `nurse_*` geom counts as a staff
   contact (I6).
2. **Event names.** §5.3 gives the example `nurse_enter`/`reach_peak`, while §5.6 lists `human_enter`,
   `human_reach_peak` and `human_exit`. The World maps `nurse_enter`, `reach_peak` and `nurse_exit` to the §5.6
   kinds and passes through any kind it does not recognise. Please emit the §5.6 names directly.
3. **Soft contact on the nurse too.** Mocap bodies are infinitely stiff. When the scripted reach goes through
   the unprotected arm, contact forces with default solref reached 2.5e7 N in the double. With
   `solref=[0.02,1]` they look plausible. Please give nurse geoms tissue-like solref/solimp.
4. **Skin force curve.** With the double's skin (solref 0.02), the scripted expert produced only about 4–5 N
   quasi-static at 3 cm reference indentation, so the reference now commands 4.5 cm. Once
   `SKIN_FORCE_CURVE` exists, scenarios will retune `reference.INDENT_M` against the real skin.

## qnx-core

1. **CONTACT_OK d_min for the spheres next to the probe.** With d_min = 0.08 m for every non-probe sphere
   against PATIENT_CONTACT_OK, the bracelet and wrist spheres sit at about 0.08 m from the abdomen spheres
   when the probe is on the skin. In the shield double, PATIENT_BODY rows held the probe off the skin for most
   of every scan. Measured on a 30 s bedside_efast run with test-double geometry and sphere radii capped at
   0.065 m: PATIENT_BODY was active on 1644/3385 descend ticks and on 2788/2788 sweep, 1500/1500 hold and
   531/1794 lift ticks. The protected probe peaked at 2.4 N, while the unprotected twin under the same
   scripted policy reached 9.2 N. Consider d_min ≈ 0.02 m for the last two robot bodies against CONTACT_OK,
   or exempt them like the probe.
2. **Golden PLANT_STATE vector vs. §3.4.** §3.4 says the record slot is "all-zero when HAS_POLICY_RECORD is
   clear". The §3.10 PLANT_STATE golden vector, however, carries a record in the slot while its header `flags`
   is 0. Under the §3.9 padding rule, a QNX receiver that checks the slot would reject the golden frame as
   `padding`. plantd always sets the flag when it embeds a record (`pack_plant_state` leaves the caller to set
   it so that it can reproduce the golden bytes). Please confirm which of the two is meant.

3. **Invalid traffic alone gets a healthy primary fenced (found against your v2 LINUX MOCK, not QNX).**
   `run_mock_v2` drove mega/qnx-core f342d32 mock binaries (`make v2-host`, built from `git archive
   mega/qnx-core`) with plantd. At sim 4.05 s plantd sent the contract's default `corrupt_packets` burst (20
   consecutive PLANT_STATE frames with bits flipped after sealing, i.e. 40 ms without a valid state). The
   primary went `NOMINAL -> SENSOR_FAULT` and 8 ms later the shadow logged `fenced active pid ... with SIGKILL:
   active receiving but not driving` and `PROMOTED ... epoch 2`. The shadow's "receiving" uses the last datagram
   from anyone (`aegis_rx.h`, "last datagram from anyone (liveness ...)"), so MAC-invalid frames count as
   receiving while the primary (correctly) does not reply to them. Any sender that can reach :5555 can therefore
   force failovers and burn the respawn budget (we saw `REDUNDANCY_LOST: standby respawn budget (5/60s)
   exhausted`, partly from our harness bug below). Suggest: count only authenticated PLANT_STATE as "receiving"
   for the driving check. Logs: `codelab/evidence/scenarios/mock_v2/logs/`.
4. **Zombie pids look alive.** After the fence, the respawned standby refused to start: `another aegis_primary
   (pid N) is running` while N was a zombie (our harness was its parent and had not reaped it yet; fixed on our
   side with a reaper thread). `kill(pid, 0)` succeeds on zombies; on QNX the same holds until the parent
   waits. If the pid check is the only guard, consider the per-incarnation nonce from L-06 or a
   `/proc/<pid>/status` state check.

## ui-back

1. **Margins.** The v1 `snapshot()` keeps `margin_pct` numeric, because the v1 index.html calls
   `.toFixed`. It now adds `margin_valid` (false when there is no fresh reply) and `reply_age_pkts` (UI2-02).
   Please grey the margins when `margin_valid` is false.
2. **Fault API.** plantd ctl answers bad params with `{"ok": false, "error": "...", "http_status": 422}`. Pass
   that through as HTTP 422. Successful responses carry `applied`, `event_id`, `sim_t` and `wall_ns`. Faults
   with route `brain` or `target` are refused by plantd with an error that names the route.
3. **ESTOP.** Send the 64-byte ESTOP_LATCH frame (k4) to `run_dir/plant.ctl` (unix datagram). plantd verifies
   it, latches a host-side STO + brake hard stop, and clears it only on `{"op":"estop_release"}`.

## harden

1. `plant_bridge.check_v2(run_dir, status_before, status_after)` returns `aegis.verdict.v1`. Each row has
   expected, observed, negative control and result: PASS / FAIL / INCONCLUSIVE / NOT_EXERCISED. Target-only
   rows (I14–I18, I21, I23) are NOT_EXERCISED here and are left to verify_e2e v2. `format_verdict()` prints the
   table and the line "N/M exercised, K/K held".

## integrator (repo hygiene)

- Please add `host_sim/runs/` to `.gitignore`. It is plantd's default run directory (contract §5.5 says it is
  gitignored). Scenarios does not own `.gitignore`.
