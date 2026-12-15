# Requests from the robot stream

Branch `mega/robot`. Every number below comes from a run on this host; files are cited.

## R-1 (harden, Makefile): add the `third-party` target and a staleness check

Contract §6.1 assigns the `third-party` target to robot, but `Makefile` belongs to harden. Please add:

```make
third-party:
	python3 third_party/gen_third_party.py
```

Also add `python3 third_party/gen_third_party.py --check` to `make lint` or `make check`. It exits 1 when
`THIRD_PARTY.md` no longer matches `third_party/notices/*.md`. Each stream adds its own `third_party/notices/<stream>.md`
and then reruns the target. The generator orders the files as `base.md`, then `robot.md`, then all others
alphabetically.

## R-2 (harden/integrator): collect `host_sim/world/robot/tests` in `make test`

`make test` currently runs `pytest -q tests` from `host_sim/` (Makefile line 26). Please add
`world/robot/tests`. Run on its own, the suite gives **39 passed, 1 xfailed in 134 s** on CPUs 8-15
(`codelab/evidence/robot/pytest_robot.txt`). Nearly all of that time is `test_scan_windows.py`. The tests need
`gcc` on PATH for the C header test, and `trimesh` (already in the venv) for the GLB test. No test binds a port.

## R-3 (qnx-core, SAFETY): `e_tau` does not cover the inertial effect of an undeclared payload

Contract §4.1 says `e_tau` "covers undeclared payload up to `payload_max_kg`". The §2.4 formula I implemented
exactly is 1.1 × (max |b_model(no payload) − b_mujoco(payload)| + friction). It covers the **bias** (gravity +
Coriolis) mismatch. It does not cover the **mass-matrix** mismatch. Because the box works in acceleration space
(`tau = M·ddq + b`), commanding `ddq ≈ a_brake` with the payload-free M while 1 kg is really attached leaves a torque
error of ΔM·ddq. The figures below come from 4096 samples × payloads {0, 0.5, 1.0} kg
(`codelab/evidence/robot/gen3_build_report.json`):

| joint | 1 | 2 | 3 | 4 | 5 | 6 | 7 |
|---|---|---|---|---|---|---|---|
| e_tau (Nm), contract formula | 3.21 | 12.90 | 7.72 | 7.40 | 3.32 | 3.52 | 0.88 |
| max row-sum |ΔM| at 1 kg (kg·m²) | 1.69 | 1.79 | 0.98 | 1.18 | 0.43 | 0.49 | 0.045 |
| ΔM·a_brake (Nm), not in e_tau | 31.2 | 18.4 | 56.1 | 67.8 | 53.8 | 60.9 | 11.2 |

Options, in order of preference:

1. **(a)** Compute the stopping profile with the M of the declared payload **and** with M at `payload_max_kg`, and
   take the more conservative bound.
2. **(b)** Add `e_tau_inertial[j]` = row-sum |ΔM|·|ddq| to the margin at run time.
3. **(c)** Ask the orchestrator to change the §2.4 formula.

I left the JSON field exactly as the contract specifies, so the digests stay contract-consistent. The extra numbers
are in `build_report.json` under `dM_row_abs_sum_max_payload` and
`dM_times_a_brake_nm (inertial payload term, NOT in e_tau per contract formula)`.

## R-4 (orchestrator + human + scene): reach acceptance fails at the contract mount (measured), and moving the mount costs a scan window

Contract §1.2 says the head centre and the nurse IV-reach hand point must both be within reach of the
`robot_mount`. Measured with the real Gen3 + probe:

- **Build `reach_check`** (`host_sim/world/robot/gen3/robot_params.json`), which uses 20000 random q within the hard
  stops plus probe-tip IK refinement:
  - base → head centre 1.143 m, base → nurse hand 1.257 m.
  - The closest any robot sphere surface comes is **0.114 m from the head centre** (head radius 0.10 m, a DV), so
    the head is **not reachable** by 1.4 cm.
  - The nurse hand point is at **0.128 m** (radius 0.05 m, a DV), so it is **not reachable** by 7.8 cm.
  - `head_reachable=false`, `nurse_reachable=false`.
  - The test `test_contract_acceptance_head_and_nurse_reachable` is a **strict xfail** that records this.
- **Mount study** (`codelab/evidence/robot/reach_study_output.txt`, random q only, so an upper bound on clearance;
  a negative value means some robot sphere surface enters the target sphere, i.e. the point is reachable):

  | mount x (y = −0.66, z = 0.74) | head clearance | nurse (−0.55, 0.30, 1.15) | alt nurse A (−0.35, 0.10, 1.10) | alt nurse B (−0.25, 0, 1.12) |
  |---|---|---|---|---|
  | 0.15 (contract) | +0.046 | +0.087 | −0.068 | −0.083 |
  | 0.00 | −0.095 | +0.009 | −0.106 | −0.109 |
  | −0.10 | −0.094 | −0.031 | −0.098 | −0.103 |

- **Scan windows.** With my approximated windows (RUQ, LUQ, SUBX, SUPRA) and a proxy bed/patient:
  - At the **contract mount**, all four are reachable along collision-free paths, cross-checked in MuJoCo
    (`test_scan_windows.py`, 4 passed).
  - With the mount at **x = −0.10**, **LUQ fails**: 3 passed, 1 failed. This was run from a scratch copy of the
    test with the mount, cart and Kin base all moved.

So no mount I tested satisfies the windows and both reach targets at once. **Proposal:**

- Keep the contract mount. The clinical windows are the task.
- **human**: move the nurse IV-reach hand peak, or add a second "leans across the arm" hand target, to a point
  inside reach, e.g. (−0.35, 0.10, 1.10), measured clearance −0.068 m.
- **Orchestrator**: restate the head criterion as "a rogue policy can bring the arm within 2.5 cm of the head
  surface". The measured closest approach is 1.4 cm outside the 0.10 m DV radius. Alternatively, human/scene could
  shift the patient 5 cm toward the foot of the bed (+X), if that keeps the windows. That case is not measured.

Either way, flip the xfail when it lands.

## R-5 (human): authoritative `world.human.SCAN_WINDOWS`

`host_sim/world/robot/tests/test_scan_windows.py` uses **my approximations**:

- RUQ (−0.10, −0.12, 0.91)
- LUQ (−0.14, 0.11, 0.91)
- SUBX (−0.28, 0, 0.92)
- SUPRA (0.18, 0, 0.88)

All have an inward normal of −Z and allow 30° of tilt. The bed and patient are a coarse proxy. When
`world.human.SCAN_WINDOWS` and the real scene exist, please point the test at them: replace `WINDOWS` and
`proxy_world()`.

## R-6 (render-3d): decimated robot GLBs are ready (3D2-06)

`python -m world.robot.web_meshes --robot gen3` writes `host_sim/world/robot/gen3/web/<body>.glb` (9 bodies, 652 KB
total, ≤ 4000 faces each) plus `manifest.json`:

- **Frame:** vertices are in the MuJoCo body frame, Z-up. Apply the streamed body pose directly.
- **Decimation:** quadric decimation with `fast_simplification` 0.2.0 (MIT). It is not in the venv; I installed it
  into a scratch `--target` dir.
- **Deviation** (`manifest.json`): max deviation from the original vertices is 4.8 mm, on the bracelet. It is
  ≤ 2.6 mm on every other link.

Copy them to `/static/assets/meshes/gen3/` or regenerate them in `build_assets.py`. Licence:
BSD-3-Clause, Kinova inc. (in `THIRD_PARTY.md`). `fast_simplification==0.2.0` is listed in
`requirements.d/robot.txt` (optional, mesh build only); please install it in the venv if the asset build should
regenerate these.

## R-7 (scene/integrator): attach notes

- `RobotSpec.attach(parent)` attaches `base_link` at site `robot_mount` with prefix `r_`.
- MuJoCo 4.1 prints an "Attach conflict" warning for `timestep` and `integrator` when the parent leaves them at
  their defaults. The parent's values are kept. Set `option timestep=0.001 integrator=implicitfast` in the scene
  (the contract value) to silence it.
- The robot MJCF contains `<contact><exclude body1="base_link" body2="shoulder_link"/>`. The upstream collision
  meshes interpenetrate by 12 mm at every q, measured. `base_link` is welded to the world, so the parent filter does
  not apply.
- The cart (`scene_cart`) must not collide with `r_base_link`. Exclude the pair, or keep the cart top below z = 0.74.

## R-8 (qnx-core): C robot table

`python -m world.robot.codegen --robot gen3 --out qnx_target/src/gen` writes `robot_gen3.h` and `robot_gen3.json`.
It has been verified to compile:

- with `gcc -std=c11 -Wall -Wextra -Werror -pedantic`;
- with `qcc -Vgcc_ntox86_64` (12.2.0) under the same flags (object only; nothing deployed).

The test `test_codegen.py` runs a C FK over the table alone and reproduces Kin's probe tip at `home_q` to 2e-6 m.
Quaternions are [w,x,y,z] and the joint axes are in the child frame. Composition order per link is:
`T = T_parent · Trans(pos) · Rot(quat) · Rot(axis, q)`.
