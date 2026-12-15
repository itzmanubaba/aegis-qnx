# brain-serve requests (for the integrator and peer streams)

brain-serve owns `host_sim/brain/serve/**` and `host_sim/tests/test_brain_serve*.py`. Nothing outside those paths was
edited. These are the changes or rulings brain-serve needs from others.

## Integrator

1. **Wire duplicate.** `host_sim/brain/serve/wire.py` is a contract-exact packer for OBS, the 112-byte policy record and
   POLICY_REPLY. It exists because records must be signed before proto-py's v2 mirror is merged. It reproduces the
   §3.10 golden vectors byte for byte (`tests/test_brain_serve_wire.py`). After merge, either keep it (it is
   self-contained and tested) or switch its callers to proto-py's mirror. Both must keep passing the vectors.
2. **CPU pinning ruling.** Workers default to CPUs **4 and 6**: NUMA node 0, the node GPU 0 sits on. That is inside
   the 0–7 range the ground rules keep free "for QEMU, plantd and the dashboard". The policy is part of the live
   control loop, so I put it with the other live-loop processes and away from the 8–47 range where training,
   campaign and fuzz run. Override with `--cpus`. Measured cost of the wrong node: see the bench evidence, row
   "node-1 CPUs 5,7".
3. **Do NOT set GPU 0 to EXCLUSIVE_PROCESS (AI3-07).** It allows only one CUDA context per GPU. The hot standby
   (2 workers on GPU 0) and the `gpu_contention` fault (hog processes on GPU 0) both need more than one, so it would
   break both. CUDA_VISIBLE_DEVICES is pinned to the GPU-0 UUID per worker. Keep training on GPU 1 or offline during
   takes.
4. **Persistence mode (AI1-09/AI3-02).** Both P100s report `Persistence Mode: Disabled` (recorded in the bench
   manifest env). I did not change it. Changing it needs sudo and affects every stream. Cold respawn time is
   measured either way (bench row "cold respawn"). Recovery does not depend on it, because the hot standby takes
   over within milliseconds.
5. **GPU swap ruling data (§12).** The bench row "headless Chromium WebGL2 1080p load" measures policy latency while
   a GPU-backed Chromium (ANGLE/Vulkan on the P100, renderer string recorded) renders on the same GPU. Decide from
   its p99 (see the report).
6. **Markers.** Tests use `@pytest.mark.gpu` and `@pytest.mark.slow`. Harden's conftest should register them. All
   process tests bind ephemeral loopback ports and must run under `flock /tmp/aegis-net.lock`.

## harden (Makefile / conftest)

- `serve-brain`: `cd host_sim && $(GPU_PY) -m brain.serve.supervisor --model $(MODEL) --device $(DEVICE) --ports 5570,5571 --key-dir $(AEGIS_KEY_DIR) --run-dir $(AEGIS_RUN_DIR)`.
  The supervisor adds `host_sim/` and the repo root to the workers' PYTHONPATH itself.
- `test-gpu` must run with the GPU venv's Python. That venv needs `numpy` and `pytest` as well as torch.
- Lint: `brain/serve/client.py` refuses `policy.key` at construction (raises if `"policy"` is in `keys`).

## scenarios (plantd)

- `from brain.serve.client import BrainClient`; `BrainClient(ports, {"obs": k5, "policy_u": k6}, plant_session,
  n_joints=n, robot_id=rid)`. **Never pass `policy` (k2).**
- Send both twins' OBS with the **same `seq`** (the PLANT_STATE seq they were built from). The P twin plain, the
  U twin with `twin="U"`. `send_obs` goes to both ports. Only the active worker answers.
- `poll()` is non-blocking and bounded (≤ 64 datagrams). It returns new records only (newest-by-obs_seq per twin,
  replays dropped). Embed `rec.raw` (112 B) verbatim in PLANT_STATE for P. For U, `rec.tau_ai` is already
  k6-verified and is applied saturated.
- Deadline: `fresh(twin, deadline_s)` returns the newest record whose OBS was sent within the deadline, or `None`
  and counts a miss. There is deliberately no fallback torque in the client (contract §3.9: QNX watchdogs on
  staleness; the U twin keeps the drive's own behaviour).
- `stats()` gives kernel-timestamped round-trip p50/p99/max per twin for `telem.brain`.

## ui-back

- `brain.ctl` ops per §5.5: `stats` (fields of §5.8 plus `e2e`, `switches`, `workers`, `label`, `method`,
  `brain_label`), `inject` (`name`, `params`) and `set_active`. An error string starting with `"422: "` means
  parameter validation failed: map it to HTTP 422. In-worker faults are acknowledged only after the worker applied
  them.
- `$RUN/brain_stats.json` (1 Hz, atomic) and `$RUN/brain_events.jsonl` (aegis.event.v1, source "brain"). Kinds used:
  `fault_start`, `fault_end` (with `latency_during` p50/p99/max), `policy_crash`, `brain_switch`,
  `policy_session_new`, `note`. Please merge them into the event stream.
- `rogue_torque` accepts an optional `head_w` [3] (world frame) for `toward_face`. The default is the contract §1.2
  head centre (−0.78, 0, 0.82). This is the only parameter beyond §1.5. If a contract amendment is not wanted, drop
  it from the UI and the default stays.

## brain-train

- brain-serve loads `models/registry.json` entries exactly as in §5.9. `file` may be relative to `models/` or to the
  repo root. sha256 is checked before `torch.load(..., weights_only=True)`. The net is built with
  `brain.train.arch.build(arch)`, and normalisation, tanh and act_scale are applied in brain-serve (inside the CUDA
  graph). If your exported module already contains normalisation or the tanh head, tell me, or the registry must say
  so.
- `expert` in brain-serve is a joint-space computed-torque law on `Kin` (Kp 100, Kd 20, design values), with no
  force feed-forward. If your expert differs, the integrator should pick one (or expose yours as
  `brain.train.expert.Expert` and brain-serve will call it).
