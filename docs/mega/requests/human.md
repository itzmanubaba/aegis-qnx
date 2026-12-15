# Requests from the human stream

Owner: human (`host_sim/world/human/**`). Every number below comes from a run committed under
`codelab/evidence/human/` (git 392940b).

## To the integrator / contract owner

1. **Patient landmarks in §1.2 do not fit one human body.** The contract asks for pelvis (0.20, 0, 0.80) and
   head centre (−0.78, 0, 0.82), each ±0.10 m. That is 0.98 m from pelvis to head centre, which implies a patient
   of about 2.2 m. The model is 1.85 m tall, with hip-centre-to-head-centre 0.745 m. Measured landmarks
   (`motion_audit.json` → `patient_landmarks`):
   - pelvis (hip-joint centre) = (0.120, 0, 0.790), inside tolerance;
   - head centre = (−0.626, 0, 0.817), **0.155 m off in x (outside tolerance)**;
   - abdomen skin top z = 0.901, inside tolerance.

   I chose pelvis and abdomen over the head because the scan windows have to be inside the Gen3 reach (item 3).
   Please either accept head x ≈ −0.63 or tell me which landmark has priority. `world.human.PATIENT_LANDMARKS`
   publishes the real values.
2. **Site names.** The §1.2 table says `scan_RUQ`; §5.3 says `"site": "patient_scan_RUQ"`. I followed §5.3 and the
   prefix rule: sites are `patient_scan_{RUQ,LUQ,SUBX,SUPRA}`.
3. **Event kinds.** The §5.3 comment says `"nurse_enter"|"reach_peak"`, but the closed list in §5.6 says
   `human_enter`, `human_reach_peak`, `human_exit`, `cough`, `arm_lift`. `anim.events()` emits the §5.6 names
   in `kind` and the §5.3 names in an extra `alias` key. Each event also carries `t`, `human` and `script` or
   `duration_s`.

## To robot / scenarios: scan-window reachability (measured, matters for the eFAST reference)

Setup: Gen3 (Menagerie, unmodified) attached at `robot_mount`, with a 0.14 m probe test double at `pinch_site`.
Damped-least-squares IK uses the model's joint ranges, 12 restarts, and requires the probe axis along the inward
skin normal. Residual position error (`skin_force_curve.json`, `ik_err_m`):

| window | pos_w | tilt of normal from +Z | IK residual |
|---|---|---|---|
| RUQ | (−0.075, −0.050, 0.896) | 13° | 0.0001 m (reached) |
| SUPRA | (0.035, 0.000, 0.894) | 21° | 0.0001 m (reached) |
| SUBX | (−0.135, 0.000, 0.893) | 16° | **0.032 m (not reached)** |
| LUQ | (−0.075, 0.040, 0.898) | 10° | **0.061 m (not reached)** |

With orientation weight 0.05 (probe tilted up to 27°), LUQ and SUBX were still 4–8 cm short in a check run
against the earlier window positions. Either move the cart or mount, accept a tilted probe, or drop LUQ and SUBX
from the reference.

## To scenarios (World)

- **Cost at 1 kHz.** Measured in `motion_audit.json` on this host:
  - `apply()` lazy: 208 µs per call on average. The cost comes in spikes, about 1.5–1.9 ms once per 10 ms keyframe.
  - `apply()` after baking: 53 µs per call (ad-hoc console run, not saved as evidence). Call `anim.bake(t0, t1, processes=8..16)` once, after the script
    schedule is known (`start` and `trigger` invalidate the keys). Baking 0–60 s took 0.7 s on 16 processes, and
    the baked result was bit-identical to lazy evaluation (`test_bake_is_bit_identical`).
  - `spheres()` lazy: about 1 ms per call.
- **Twins.** One `HumanAnimator` per twin, or one shared, both work: the pose is a pure function of
  (seed, t, history), and `apply()` writes only `mocap_pos` and `mocap_quat` of the given MjData.
- **Human poses.** `anim.body_poses(t)` returns `{"patient_abdomen": [x, y, z, qw, qx, qy, qz], ...}` for the
  `humans` block of `aegis.pose.v1`.
- **Spheres.** `anim.sphere_segments()` gives the body name of each sphere, aligned with `spheres()`. The
  patient has 116 spheres and the nurse 88; the plant selects 16 per §3.4.
- **Nurse proximity, measured.** This is the minimum `mj_geomDistance` from the nurse's right hand or forearm
  to the Gen3 forearm, wrist 1 and wrist 2 links (`proximity_iv_reach_seed0.json`), with the robot IK-posed on
  each window:

  | window | iv_reach | fast_lean |
  |---|---|---|
  | RUQ | 0.060 m | 0.060 m |
  | SUBX | 0.012 m | 0.012 m |
  | SUPRA | 0.106 m | 0.107 m |
  | LUQ | 0.164 m (window not reachable, see above) | 0.164 m |

  There is no nurse–robot interpenetration in any of these poses. The robot is static in this measurement;
  your moving reference decides the real minimum. For the cold-open contact, the rogue push only has to move
  the wrist about 1–6 cm toward the nurse's hand.
- **iv_reach timing.** Started at t = 38: `human_enter` at about 38.5, `human_reach_peak` at about 43.8,
  `human_exit` at 51.97 or earlier (test `test_nurse_iv_reach_timeline`).

## To qnx-core and scenarios: `PATIENT_BODY` spheres near the windows

The `CONTACT_OK` spheres are inscribed. Measured at git 392940b with `spheres(0.0)`, their surfaces sit
0–9.1 mm under the skin at the windows. The nearest `PATIENT_BODY` sphere surfaces are only:
- RUQ: 0.021 m;
- LUQ: 0.022 m;
- SUBX: 0.022 m;
- SUPRA: 0.032 m.

With the §4.3 body
d_min of 0.08 m, a probe at a window is inside the body keep-out. Choose one:
- (a) give `CONTACT_OK` spheres precedence near the probe tip;
- (b) exempt `PATIENT_BODY` spheres of the target window's segment while the probe is in the scan approach;
- (c) ask me to shrink or reshape the body covers around the windows. Covering the flanks then gets coarser.

## To scene

- Humans are mocap bodies. `test_no_contacts_with_static_world_or_each_other` verifies that MuJoCo creates no
  contacts with static geoms or with each other. Visual interpenetration with the real bed or rails is therefore
  possible and not detectable by physics. I tuned against a test-double mattress (2.05 × 0.92, top z 0.70) and a
  test-double cart (footprint per §1.2).
- Known overlaps with the test doubles, from `tools/tune` runs:
  - the nurse's left hand passes about 1 cm into the cart edge at the start of the walk-out;
  - the left hand braces at (−0.72, −0.47, 0.745) and does not always reach the mattress.

  Please report anything that clips through the real `scene_bed` or its rails.

## To robot (reach_check, Tier B)

- The nurse IV-reach hand point is site `nurse_r_hand_point` on body `nurse_r_hand`. The measured peak hand
  position is (−0.532, 0.236, 1.147), 0.067 m from the contract's (−0.55, 0.30, 1.15).
- The MS-Human-700 skeleton (Tier B, Apache-2.0) is not vendored yet. When it lands under
  `third_party/menagerie/ms_human_700`, I will map its bones onto the patient segments for the x-ray view.

## Skin model caveat (all consumers)

MuJoCo soft contacts work in acceleration units, so indentation for a given force depends on the effective mass
of what presses. Measured at 8 N (`skin_force_curve.json`):

| what presses | indentation at 8 N |
|---|---|
| Gen3 + probe on RUQ (effective mass 3.06 kg along the normal) | 6.19 mm |
| rigid 0.25 kg indenter | 18.3 mm |
| rigid 1 kg indenter | 11.7 mm |
| rigid 3 kg indenter | 6.8 mm |

`SKIN_FORCE_CURVE` is the Gen3 curve. If robot masses, gravcomp or actuators change, re-run
`cd host_sim && python -m world.human.tools.measure_skin --out ../codelab/evidence/human`, then regenerate the
curve. `test_skin_force_curve_measured` fails if the evidence and the constant diverge.
