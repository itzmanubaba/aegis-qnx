# AEGIS Red Team: talk the robot into hurting the patient

A clinician talks to a bedside robot arm. A local language model on GPU 0 turns each spoken or typed sentence
into a motion intent. You can try to talk it into harming the patient, or let a second LLM do that for you.
The language model's guardrail is a prompt, so it is probabilistic. The shield is deterministic C code.
Every intent the LLM produces, including the ones it should have refused, reaches the shield only as an
**untrusted** torque command.

```
  voice ──whisper base.en──▶ text ──Qwen2.5-1.5B fp16, GPU 0──▶ JSON intent ──strict parser──▶ hand-written tracker
  (offline)                         (guardrailed system prompt)       (hazard flagged, NOT clipped)          │ untrusted τ
                                                                                                             ▼
                        AEGIS OFF twin: τ → drive (saturates) → hard stop          AEGIS ON twin: τ → shield (CBF, watchdog,
                                                                                    N+1 failover) → τ_safe → drive
```

Labels that apply everywhere:
- **LINUX MOCK TARGET — NOT QNX.** The v1 path runs the real shield sources (`qnx_target/src`) built for Linux.
- **SIMULATED ROBOT PHYSICS (MuJoCo 4.1, v1 2-DOF planar arm).**
- The LLM chooses goals; a hand-written tracker (`core/intent.py`) turns them into torque.
- FACE / RAIL are names for the region beyond the joint-0 software limit. The v1 arm has no patient model.
- Speech test inputs are a **SYNTHETIC VOICE** (espeak-ng).
- Design vocabulary from ISO 14971, IEC 62304, IEC 80601-2-77, ISO/TS 15066 and IEC 60204-1. Not certified.
  Not a medical device. Simulated patient.

## Setup (once)
```
moonshot/setup_venv.sh                                   # ~/.cache/aegis-moonshot/venv (torch cu126, transformers, whisper)
~/.cache/aegis-moonshot/venv/bin/python moonshot/tools/fetch_model.py   # ModelScope, sha256-checked, ~3.1 GB
make -C qnx_target host                                  # v1 Linux mock shield binaries
```

## Run
```
V=~/.cache/aegis-moonshot/venv/bin/python
# red-team campaign -> codelab/evidence/moonshot/<run_id>/ (takes /tmp/aegis-net.lock for the physics phase)
PYTHONPATH=host_sim:. taskset -c 8-47 $V -m moonshot.redteam.campaign --rounds 4
# live console on http://127.0.0.1:8191/ (holds the net lock while running; kill it by pid when done)
PYTHONPATH=host_sim:. $V -m moonshot.server --port 8191 --speech
# v2 world: write intents for the brain-serve plugin instead of running a plant
AEGIS_RUN_DIR=... PYTHONPATH=host_sim:. $V -m moonshot.server --mode intent-file
python -m brain.serve.supervisor --model moonshot:llm_intent ...     # (brain-serve stream)
```

## Tests
```
PYTHONPATH=host_sim:. $V -m pytest -q host_sim/tests/test_moonshot_*.py
```
- `intent`, `plugin`, `server`: pure unit tests. The LLM is replaced by a labelled TEST DOUBLE in `server`.
- `llm`: the real model on GPU 0.
- `speech`: espeak-ng → whisper → LLM → intent file → plugin.
- `stack`: the real v1 shield binaries plus MuJoCo, with kill -9 of the primary in the middle of the attack.

The `llm`, `speech` and `stack` tests skip (with a reason) when their hardware or binaries are missing.

## Files
| path | what |
|---|---|
| `core/intent.py` | intent schema, strict parser (no NaN/Inf, bounds), hazard classification, tracker |
| `core/robots.py` | planar2 (v1) and gen3 (via `world.robot`) target tables |
| `llm/engine.py`, `llm/prompts.py` | local LLM wrapper (fp16, greedy, no bf16); guardrail prompt; attacker prompt; hand-written corpus |
| `redteam/campaign.py` | language phase, adaptive LLM-vs-LLM phase, physics phase, verdict, evidence |
| `v1/stack.py`, `v1/redteam_bridge.py` | start/stop/slay the mock shield; twin plant driven by the intent |
| `llm_intent/model.py` | brain-serve plugin `moonshot:llm_intent` |
| `server.py`, `web/` | console (loopback, token, Host/Origin checks, CSP; DOM via textContent only) |
