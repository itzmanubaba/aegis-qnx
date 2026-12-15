# brain-train → requests for other owners

Each item names the owner, what to change, and the evidence behind it. brain-train edited none of these files.

## harden (root Makefile, .gitignore, conftest, lint)

1. **`.gitignore`**: add `host_sim/.venv-gpu/`. The GPU venv (≈ 5 GB, torch 2.14.1+cu126) lives at
   `/home/cc/work/aegis-qnx/host_sim/.venv-gpu` and is currently untracked-but-not-ignored in the main checkout.
2. **Makefile targets** (contract §6.1):
   - `setup-gpu`: `host_sim/brain/train/setup_gpu.sh` (creates `host_sim/.venv-gpu`, installs
     `host_sim/requirements-gpu.txt`, asserts `sm_60` in the arch list and a real matmul on GPU 0).
   - `train`: `cd host_sim && flock -s /tmp/aegis-evidence.lock .venv-gpu/bin/python -m brain.train.run`
     (then `.venv-gpu/bin/python -m brain.train.card --run <evidence dir>` renders `models/<name>.md`).
   - `test-gpu`: `cd host_sim && .venv-gpu/bin/python -m pytest -m gpu tests/test_brain_train_gpu.py` (plus brain-serve's).
3. **pytest marker `gpu`**: register it, and make `make test` (main venv, no torch) run with `-m "not gpu"`.
   `tests/test_brain_train_gpu.py` imports torch only inside test bodies, so deselection never imports it and
   nothing is skipped. `tests/test_brain_train.py` is CPU-only (numpy + MuJoCo) and belongs in `make test`.

## robot / qnx-core (contract §2.4 `a_brake`, §4.2 box)

4. **`a_brake·L` can exceed `dq_max`.** §4.2 uses `v_up = min(s·dq_max, sqrt(2·a_brake·d)) − a_brake·L`. Using the
   §2.4 recipe (without e_tau) on the Menagerie Gen3 gives a_brake ≈ 18, 12, 56, 55, 107, 107, 257 rad/s² (measured
   by `gen3_env.estimate_a_brake`, 512 random poses, 1 kg payload). With L = 8 ms, `a_brake·L` = 0.44–2.05 rad/s on
   joints 3–7, i.e. larger than dq_max (1.22–1.39) for the wrist: `v_up < 0` everywhere and the box clamps every
   tick (observed: 100 % clamp fraction on the expert's nominal cycle before the cap). brain-train caps
   `a_brake ≤ dq_max/(4L)` locally. Please either cap a_brake in `robot_params.json`, or change the latency term
   (e.g. `min(a_brake·L, dq_max/4)`), and say which one so the training copy can match it exactly.

## robot / human / scenarios (reach of the eFAST windows)

5. **Measured reach with the probe vertical** (IK in `brain/train/gen3_env.py`, Menagerie Gen3 at `robot_mount`
   (0.15, −0.66, 0.74) yaw +90°, 0.14 m probe on `pinch_site`, joints kept 0.10 rad inside the software limits):
   residual tip error at z = 0.894 m was 7.3 cm at (−0.08, +0.11), 4.5 cm at (−0.08, +0.08), 1.5 cm at
   (−0.08, +0.04), < 1 mm at (−0.08, ≤ +0.02) and at (−0.20, −0.04). So an LUQ window at y ≈ +0.11 (patient's
   left, far side of the bed) is **not reachable** with a vertical probe from this mount. Either move the mount /
   cart, allow probe tilt in the LUQ target, or put LUQ nearer the midline. brain-train trained on its own proxy
   windows (RUQ (−0.06,−0.12), LUQ (0,+0.03), SUBX (−0.17,−0.05), SUPRA (0.28,−0.02), z = 0.90) and will
   retrain once `world.human.SCAN_WINDOWS` and the scenarios reference exist.

## brain-serve (consumer of `models/`)

6. Load contract: `registry.json` entry `gen3_efast_v1`; `brain.train.arch.build(entry["arch"])`;
   `torch.load(file, weights_only=True)`; `tau_ai = Kin.gravity(q) + act_scale * tanh(net((obs − obs_mean)/obs_std))`.
   Extra keys: `ood` → `models/gen3_efast_v1.ood.json` (`mu`, `prec`, `threshold`: Mahalanobis of the normalised
   obs, for `brain.ood_score`), `label` (the §1.6 string). `brain.train.arch.PolicyHead` implements the head in torch.
7. Training used gravity from MuJoCo on the nominal Gen3 model (probe 0.25 kg, payload 0). `Kin.gravity` from the
   robot stream should agree within the robot's verification tolerance; if it does not, the head is biased.

## scenarios (obs producer)

8. brain-train's obs `probe_pos_err_b` is `FK(q_ref) − FK(q)` in the base frame and `probe_axis_err_b` is
   `cross(z_probe, axis_target)` with axis_target = −normal (probe +Z into the skin). If the World computes these
   differently, tell brain-train; the network must be retrained on the World's obs (the current model is trained
   on the proxy world in `brain/train/gen3_env.py`).

## integrator / docs

9. THIRD_PARTY notice fragment for brain-train: PyTorch (BSD-3-Clause, pip wheel from download.pytorch.org cu126,
   not redistributed), NVIDIA CUDA runtime wheels pulled in by torch (NVIDIA EULA, not redistributed),
   matplotlib (PSF-based Matplotlib licence, used for curves only), MuJoCo (Apache-2.0), Kinova Gen3 model from
   MuJoCo Menagerie c78175e (BSD-3-Clause, Copyright (c) 2018, Kinova inc.; read from the clone, not vendored by
   brain-train). The trained weights in `models/` are project-produced.
