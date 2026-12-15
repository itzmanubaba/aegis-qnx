# Human stream report (`world.human`)

Branch `mega/human`. Every number here comes from the committed evidence in `codelab/evidence/human/`, produced
at git `392940b`, or from the pytest run quoted below. Everything in this stream is **SIMULATED**: the patient and
nurse are scripted kinematic bodies, and all timings, amplitudes and skin parameters are design values (DV), not
human data.

## What was built

`host_sim/world/human/`. It is a package; `host_sim/world/` itself has no `__init__.py`, per contract.

- **`attach_humans(spec, cast=("patient","nurse"))`** (§5.3) adds the people to the model.
  - One mocap body per segment:
    - patient: 16 segments, 1.85 m;
    - nurse: 16 segments, 1.68 m;
    - segment names `<patient|nurse>_<pelvis|abdomen|chest|head|{r,l}_{upper_arm,forearm,hand,thigh,shin,foot}>`.
  - Geometry: capsule, ellipsoid and box geoms, with materials `human_mat_*` (skin tones, checker gown and
    blanket, scrubs, gloves, cap).
  - Detail geoms are visual only (group 1, no contacts):
    - faces: eyes, brows, nose, ears, hair;
    - five fingers per hand;
    - patient extras: ECG electrodes, nasal cannula, ID band, IV dressing;
    - nurse extras: mask with straps, cap, badge, pen, watch, stethoscope.
  - Collision geoms are group 0. Patient skin geoms carry soft `solref/solimp` with priority 1.
  - Sites `patient_scan_{RUQ,LUQ,SUBX,SUPRA}` lie exactly on the abdominal or pelvic skin surface. Also added:
    site `nurse_r_hand_point` and camera `nurse_pov`.
- **`HumanAnimator(model, seed)`**:
  - Methods: `start`, `trigger`, `apply`, `spheres`, `events` (§5.3), plus `bake`, `poses`, `exact_poses`,
    `body_poses` (aegis.pose.v1 `humans` block), `sphere_segments` and `history`.
  - The pose is a pure function of (seed, t, history). Keyframes are spaced 10 ms apart. Positions are
    interpolated with a Catmull-Rom cubic through four keys; orientations with normalised quaternion lerp.
  - Scripts that overlap are queued after the running one, and `start` returns the actual start time.
  - A script's start blends from the previous pose. Idle is the first frame of the walk.
- **Patient**:
  - supine, breathing at 14/min (±6 mm abdomen, ±3 mm chest);
  - `cough`: 0.4 s, +15 mm, 80 ms rise, head nod;
  - `arm_lift`: 1.2 s; the right hand passes within 0.10 m of RUQ via two-bone IK and returns to rest.
- **Nurse**:
  - `iv_reach`:
    - walk-in: enters through the door. The walk follows an arc-length Catmull-Rom spline at 1.1 m/s with
      cosine speed ramps. The gait uses planted footsteps with heel-strike and toe-off foot pitch, and is
      phase-locked to distance travelled; it adds pelvis bob, sway and yaw, opposite arm swing and leg IK.
    - stop and reach: stops at (−0.10, −1.05) and turns. She then steps in beside the cart (right foot, then
      left, along a bowed path) and leans over the bed edge. The right hand follows an arc-length path up and
      over the robot's forearm to the IV-pump peak. The elbow swivels inward and up (an outward swing hit the robot in an earlier tuning run). The left hand braces toward
      the mattress edge.
    - finish: holds 2.5 s with small eased hand motions, retracts, turns and walks out.
  - `fast_lean`: the same reach at 2× speed.
  - `handover`: walks to the cart and lowers the hand to the cart top. There is no gel-bottle prop.
  - `idle_outside`.
- **Robustness of the IK**:
  - soft two-bone IK near full extension, so there is no knee or elbow snap;
  - the elbow pole is built from the arm axis (a swivel angle), so the analytic IK cannot flip;
  - FK-to-IK rotation blends;
  - footsteps cannot lift before the previous step on that foot has landed.
- **Proximity spheres** (`Sphere(c_w, r, v_w, human_id, kind)`, §3.4 kinds):
  - Capsule chains and nearest-centre ellipsoid covers, padded.
  - `PATIENT_HEAD` is one sphere around the skull.
  - `PATIENT_CONTACT_OK`: spheres inscribed under the scanned abdomen and the suprapubic front.
  - `PATIENT_BODY` elsewhere. Abdomen and pelvis body covers use posterior centres so that they stay off the
    windows.
  - Nurse spheres are all `STAFF`.
  - Velocities are central differences over one keyframe interval.
- **Skin**:
  - `SKIN_PARAMS`: abdomen `solref (−600, −40)`, `solimp (0.18, 0.95, 0.05, 0.5, 2)`, friction 0.4. There
    are also "soft" and "firm" rows (DV; only the abdomen and soft rows were measured).
  - `SKIN_FORCE_CURVE` holds 8 points generated from the measurement (below).
- **Tools** (`host_sim/world/human/tools/`):
  - `testbed.py`: Menagerie Gen3 plus test doubles, marked as such (§10.3); damped-least-squares IK for the
    probe; effective mass along a direction.
  - `measure_skin.py`, `measure_proximity.py`, `audit_motion.py`, `render_preview.py`.
- **Tests**: `host_sim/world/human/tests/test_human.py`, 18 tests.

## Commands run and real results

All Python ran from `/home/cc/work/aegis-qnx/host_sim/.venv/bin/python`. Measurements ran under
`flock -s /tmp/aegis-evidence.lock`, pinned to CPUs 8–15. No ports were bound.

1. Tests:
   ```
   taskset -c 8-23 python -m pytest -q -p no:cacheprovider host_sim/world/human/tests
   ```
   Result: `18 passed in 24.44s`. This includes two tests that use the Menagerie Gen3 clone: the staged probe
   contact (8 N applied, force > 7 N measured) and iv_reach proximity ≤ 0.15 m on RUQ.
2. Skin:
   ```
   cd host_sim && python -m world.human.tools.measure_skin --out ../codelab/evidence/human
   ```
   Result: `skin_force_curve.json`. The Gen3 and probe were pressed on RUQ (effective mass 3.06 kg); all 8
   points settled:

   | applied (N) | indentation (mm) |
   |---|---|
   | 1 | 1.00 |
   | 2 | 1.97 |
   | 4 | 3.68 |
   | 6 | 5.06 |
   | 8 | **6.19** |
   | 12 | 7.91 |
   | 16 | 9.20 |
   | 20 | 10.24 |

   Other windows and indenters:
   - SUPRA: 4.23 mm at 8 N.
   - SUBX and LUQ: the probe did not reach the window (IK residual 0.035 m and 0.065 m), so the probe pressed
     nearby skin. SUBX: all 8 points settled, 6.29 mm at 8 N. LUQ: 6.34 mm at 8 N; flagged `UNSETTLED` at 16
     and 20 N.
   - Rigid indenters at 8 N: 0.25 kg gives 18.3 mm, 1 kg gives 11.7 mm, 3 kg gives 6.8 mm. This shows the
     mass dependence of MuJoCo soft contacts; see requests.
3. Proximity:
   ```
   cd host_sim && python -m world.human.tools.measure_proximity --script {iv_reach,fast_lean,handover} --out ../codelab/evidence/human
   ```
   - `iv_reach`, minimum distance from the nurse's right hand or forearm to the Gen3 forearm and wrist links,
     with the robot IK-posed on each window:

     | window | distance |
     |---|---|
     | RUQ | 0.060 m |
     | SUBX | 0.012 m |
     | SUPRA | 0.106 m |
     | LUQ | 0.164 m (LUQ is not reachable by the robot) |

   - `fast_lean`: the same values.
   - `handover`: ≥ 0.48 m from the forearm; the closest nurse geom to the robot base is 0.178 m.
   - No negative distances: no nurse–robot interpenetration in the static IK poses.
4. Motion audit:
   ```
   cd host_sim && python -m world.human.tools.audit_motion --out ../codelab/evidence/human
   ```
   Result: `motion_audit.json`.
   - Maximum segment speed:
     - iv_reach: 5.42 m/s (the swing shin during walking);
     - handover: 5.44 m/s;
     - fast_lean: 7.58 m/s (forearm);
     - patient events: 3.68 m/s.
   - Before the IK and blend fixes, single-step jumps of up to 450 mm per 1 ms were measured. Those are gone;
     test `test_no_pose_pops` guards against them.
   - `apply()` costs 208 µs per call on average, lazily at 1 kHz.
   - After `bake()` it cost 53 µs, and 6004 keys were baked in 0.7 s on 16 processes. This figure comes from an
     ad-hoc console run in this session (seed 3, iv_reach at 38 s) and is not saved as an evidence file;
     re-measure it with `bake()` plus a timing loop.
   - `spheres()` costs about 1.06 ms lazily.
   - Sphere counts: 116 patient, 88 nurse. Maximum sphere speed during iv_reach: 5.79 m/s.
   - Patient landmarks: pelvis (0.120, 0, 0.790), head centre (−0.626, 0, 0.817), abdomen top z 0.901.
5. Renders:
   ```
   MUJOCO_GL=egl MUJOCO_EGL_DEVICE_ID=1 python -m world.human.tools.render_preview --out ../codelab/evidence/human/renders
   ```
   Result: 6 PNGs, 1280×720: walk-in, step-in, reach peak from two cameras, handover, and the patient arm lift.
   The bed, cart and room in them are test doubles.

## Acceptance (§9 human)

- **Deterministic poses per seed: met.** Tests show bit-identical results for different evaluation orders and
  for baked versus lazy evaluation, and different seeds give different gaits.
- **iv_reach within 0.15 m of the robot forearm: met** for RUQ (0.060 m), SUBX (0.012 m) and SUPRA (0.106 m),
  with the robot static and IK-posed on each window. Not met for LUQ (0.164 m), which the robot cannot reach.
  The real unshielded reference is the scenarios stream's and is not available yet.
- **Spheres cover all segments: met.** For every collidable geom, sampled surface points are within 2 cm of the
  union of spheres, at four times.
- **Staged contact gives non-zero force: met.** 7.84 N measured for 8 N applied.
- **Force-indentation curve at 3 or more indentations, documented: met.** 8 points, plus 3 rigid-mass curves.

## What does not work yet, or is a known limitation

- **Tier B not done**:
  - mesh humans (decimated MS-Human-700);
  - x-ray skeleton;
  - a licensed mocap gait (the gait is procedural);
  - the gel-bottle prop in `handover` (the hand goes to the cart, but nothing is carried).
- **Patient head x is −0.626**, outside the ±0.10 tolerance of the contract's −0.78. The contract's landmarks
  are mutually inconsistent; see requests.
- **LUQ and SUBX are out of the Gen3 reach** with the probe normal to the skin, from the contract mount
  (residual 6.1 cm and 3.2 cm). This is a finding for robot and scenarios.
- **The `PATIENT_BODY` d_min (0.08) would block the probe at every window**: the body spheres are 2.1–3.2 cm
  from the window points. qnx-core and scenarios need to decide the rule.
- **Visual-only overlaps with test-double furniture**: the nurse's left hand clips about 1 cm into the cart edge
  at the start of the walk-out, and the left-hand brace does not always reach the mattress. The real scene was
  not available for checking.
- **`apply()` without `bake()` costs about 1.5–1.9 ms once every 10 ms.** Use `bake()` for a hard 1 kHz loop.
- **Walking foot speeds peak at about 5.3 m/s**, higher than typical (about 4 m/s) because of the smoothstep
  swing profile.
- **The Menagerie Gen3 is read from the local clone** at `/tmp/claude-1000/r3d/dl/mujoco_menagerie`; override
  with `AEGIS_MENAGERIE`. The two Gen3 tests skip if it is missing. I could not confirm the clone's commit,
  because git outside the worktree is blocked here; the contract pins `c78175e`.
- **Nothing in this stream touched the QNX guest, ports, the dashboard or other streams' files.**

## Findings addressed

- **L-23 (people)**: articulated patient and nurse with the contract's scripted behaviours.
- **REALISM2-02 (human model)**: segmented anatomy with skin and clothing materials, face and hand detail, and a
  measured skin model.
- **3D2-08**: preview renders.
- **REALISM1-07 (humans)**: natural motion — planted-foot gait, step-in, eased reach — with measured continuity.
