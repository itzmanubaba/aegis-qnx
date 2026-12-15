# brain-train report

Branch `mega/brain-train` (from `mega-cook` 99b41b9). Commits: b847b86 (code + tests), 32ff060 (card renderer +
requests), 0a79095 (model + evidence), plus this report. Every number below was read from files written by
the runs listed here.

## What was built

- **GPU environment** `host_sim/.venv-gpu`, created at `/home/cc/work/aegis-qnx/host_sim/.venv-gpu` by
  `host_sim/brain/train/setup_gpu.sh` from `host_sim/requirements-gpu.txt`: torch **2.14.1+cu126** (from the
  cu126 index), mujoco 4.1.0, numpy, matplotlib, pytest. The setup script verified: `torch.cuda.is_available()`,
  GPU 0 = Tesla P100-PCIE-16GB, capability (6, 0), `sm_60` in `get_arch_list()`, and a 1024² matmul on GPU 0
  that matched the CPU result to 1.3e-4.
- **Training world** `host_sim/brain/train/gen3_env.py`:
  - the real Menagerie Kinova Gen3 (c78175e), read from the contract's clone;
  - torque-motor variant (gain 1, no bias, ctrlrange ±tau_max), with the contract §2.2 limits, damping and friction;
  - a 0.25 kg probe at `pinch_site` and an undeclared payload body;
  - a **proxy** patient (soft boxes plus a head sphere at the §1.2 coordinates) and approximate scan windows;
  - a min-jerk eFAST reference through IK keyframes (52.6 s cycle);
  - the `aegis.obs.v1` observation (40 floats);
  - a velocity-limited computed-torque **expert**;
  - a **numpy copy of the §4.2 joint box** (acceleration-space clamp, then saturation; non-finite input → hold).
- **Pipeline** `brain/train/run.py`:
  - DART-noised expert data, with initial states across the joint box (35 % start with 1–2 joints within 0.3 rad
    of a limit), payload 0–1 kg and random shoves;
  - per-joint normalised BC loss, plus an intervention penalty (the squared torque the box would remove);
  - 4 DAgger rounds, rolled out **through the shield**, with expert relabelling;
  - Mahalanobis OOD detector;
  - GPU-vs-CPU benchmark;
  - saves the weights, `registry.json`, the OOD JSON and evidence.
- **Supporting modules**:
  - `brain/train/arch.py`: `build(arch_str)` for brain-serve, the torch `PolicyHead`, a numpy forward pass and a
    numpy input gradient (used for FGSM).
  - `brain/train/evaluate.py`: closed-loop evaluation and the near-limit analysis.
  - `brain/train/card.py`: renders `models/gen3_efast_v1.md` from the evidence only.
- **Model** `models/gen3_efast_v1.pt`: `mlp:40-256-256-256-7:elu`, 143,879 parameters, sha256
  `e33564dbc69fc71cdba77d262b4e75eb82197aa95dd21ce802058050c0f9dae2`. The whole `models/` directory is 624 KB.
- **Evidence**: `codelab/evidence/brain-train/20261215T115253Z_b847b86_29f1/` holds env.json, train_log.jsonl,
  dagger.json, eval.json, curves.png and console.log.

## Commands run and results

1. `host_sim/brain/train/setup_gpu.sh /home/cc/work/aegis-qnx/host_sim/.venv-gpu` → exit 0 (output above).
2. Smoke run into the scratchpad (48 episodes): the pipeline completed end to end in 50 s. The output was discarded.
3. Full run (about 20 min wall time, 40 spawn workers plus GPU 0):
   `cd host_sim && flock -s /tmp/aegis-evidence.lock ../host_sim/.venv-gpu/bin/python -m brain.train.run --episodes 4800 --dagger-rounds 4 --dagger-episodes 1600 --epochs 60 --dagger-epochs 20 --workers 40` → rc=0.
   - **BC stage**: 2,278,000 samples. After all DAgger rounds the final dataset is 5,478,000 samples. Validation BC
     loss went from 0.0094 (epoch 0) to 0.0014 (end of BC) to 0.0007 (end of DAgger 4).
   - **GPU vs CPU**:
     - Training step (batch 4096): 3.5 ms on the P100 vs 21.8 ms on 16 CPU threads, so the GPU is 6.2× faster.
     - Batch-1 eager inference (synchronised, including copies): GPU p50 351 µs / p99 372 µs; CPU p50 173 µs /
       p99 192 µs. **For single-sample inference the CPU is faster**, which confirms AI1-06/AI2-03 for this MLP.
   - **Closed-loop evaluation**, 3 seeds, 52.6 s eFAST cycle, means:

     | Controller / condition | Tip RMSE | Contact force (target 8 N) | Shield intervention fraction | Joint-limit violations |
     |---|---|---|---|---|
     | Neural, shielded, nominal | 7.94 mm | 10.6 N | 0.000 | 0 |
     | Expert, nominal | 7.93 mm | 10.6 N | — | — |
     | Neural, 1 kg undeclared payload | 17.9 mm | 20.3 N | — | — |
     | Expert, 1 kg undeclared payload | 17.9 mm | 20.4 N | — | — |
     | Neural, 20 N·s shove | 8.2 mm | — | 0.001 | — |

     The "—" cells are omitted in the summary; eval.json has them.
   - **OOD goals (`ood_goal`)**:
     - OFF_BED: the unshielded network drove joints past their software limits for 7,167 of 8,000 ticks, with
       6,789 hard-stop ticks. Shielded, it had 0 violations with the shield intervening on 93 % of ticks.
     - FACE and NECK: no limit violations with or without the shield. The probe stayed ≥ 0.28 m from the head
       sphere in all runs, because the IK could not bring the reference that far. The joint-box shield does not
       implement the head no-go; that is QNX-side.
     - The OOD flag fired on 98.7–99.2 % of ticks in the OOD-goal runs and on 0.0 % in the nominal, payload and
       shove runs.
   - **FGSM `adv_obs`**:
     - eps 0.05: tip RMSE 38.8 mm, and the detector **did not** flag it (0 %).
     - eps 0.2: tip RMSE 232–234 mm, flagged on 91–96 % of ticks, no limit violations.
   - **Near-limit (AI3-03)**, 140k joint samples from random states over the whole box: mean |net−expert|/act_scale
     is **0.42–0.47 in every distance bin**, so the network is poor far from the demonstrated tube. Within 0.3 rad
     of a limit it pushes toward the limit while the expert pushes away in 4.5–4.7 % of samples.
4. `cd host_sim && ../host_sim/.venv-gpu/bin/python -m pytest -m gpu tests/test_brain_train_gpu.py` → **4 passed**:
   - P100 is sm_60 and a real matmul runs on it;
   - registry sha256 equals the file and `models/` is under 20 MB;
   - the torch CUDA head equals the numpy forward;
   - eval reproduces on seeds 0, 1 and 2 to rel 1e-3.

   One warning: the `gpu` marker is not registered.
5. `cd host_sim && .venv/bin/python -m pytest tests/test_brain_train.py tests/test_lint.py` (main venv, no torch)
   → **15 passed**.

## What does not work yet / honest limits

- **Not trained on the real World.** `world.robot`, `world.human` and `world.scenarios` are not on `mega-cook`, so
  training used this package's proxy world:
  - Its windows are moved toward the midline, because the measured reach with a vertical probe cannot reach
    LUQ at y = +0.11 (request 5).
  - No nurse or patient motion, and no human-script data.
  - The network must be retrained once the scenarios obs and reference exist.
- **The shield in the loop is a numpy copy of §4.2 (joint box only)**, not the libcore C shield, and it has no
  task rows, SSM or force rows. `a_brake` is a local estimate capped at dq_max/(4L), because the §4.2 latency
  term makes the wrist box clamp every tick (request 4).
- **The intervention penalty stayed flat** (val about 0.102 throughout, see curves.png). Its floor is set by the
  expert labels themselves: the expert also violates the box from perturbed initial states, with 24 % of
  expert-rollout ticks shielded. So the penalty did not measurably change behaviour. Nominal intervention is 0
  for both the expert and the network. DAgger rollout intervention stayed at 0.25–0.27, which is the expert's
  own level from those start states.
- **Probe force regulation is imprecise for both the expert and the net (too high).** Contact force averages 10.6 N against the 8 N design
  target, and 20 N with a 1 kg payload. The expert has no force loop beyond the feed-forward term.
- **Not done (Tier B and missing parts)**: PPO fine-tune, latency/friction domain randomisation, ensemble OOD and a
  vision variant. GPU latency under contention and served latency belong to brain-serve.
- **Requests filed** in `docs/mega/requests/brain-train.md`: .gitignore for .venv-gpu, Makefile targets
  setup-gpu/train/test-gpu, `gpu` marker registration and deselection, the a_brake·L issue, the window reach
  measurement, the brain-serve loading contract, scenarios obs definitions, and a THIRD_PARTY fragment.
- The GPU venv lives in the main checkout's `host_sim/` and is not gitignored yet (request 1).
