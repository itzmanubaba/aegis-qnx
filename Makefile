# AEGIS-QNX top-level targets (contract §6.1). `make help` lists them.
#
# Locks (ground rules, contract §0.2):
#   NET_LOCK       /tmp/aegis-net.lock: anything that binds ports or runs the mock target. Taken through
#                  scripts/net_lock.py, which runs directly when an ancestor (e.g. `flock /tmp/aegis-net.lock make
#                  check`) already holds it, so wrapping make in flock does not deadlock.
#   EVIDENCE_LOCK  /tmp/aegis-evidence.lock: CPU-heavy jobs take it shared (-s); verify-qnx and demo-video take it
#                  exclusively, so no training/fuzz/campaign load perturbs a QNX evidence run.
# Integrator-only targets (touch the live QNX guest): deploy, verify-qnx, qnx-world-demo, qnx-demo, demo-video.
SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.DELETE_ON_ERROR:
PY          := host_sim/.venv/bin/python
PYGPU       := $(if $(wildcard host_sim/.venv-gpu/bin/python),host_sim/.venv-gpu/bin/python,$(PY))
NET_LOCK    := python3 $(CURDIR)/scripts/net_lock.py run --
EVIDENCE_LOCK_FILE := $(or $(AEGIS_EVIDENCE_LOCK),/tmp/aegis-evidence.lock)
EV_SHARED   := flock -s $(EVIDENCE_LOCK_FILE)
EV_EXCL     := flock -x $(EVIDENCE_LOCK_FILE)
# Run parameters (override on the command line: make world-demo MODEL=gen3_efast_v1 SEED=3)
SCENARIO    ?= bedside_efast
MODEL       ?= expert
ROBOT       ?=
SEED        ?= 0
RUN         ?=
PROTO       ?= v2
FUZZ_JOBS   ?= 32
EVIDENCE_ROOT ?=
ROBOT_ARG    = $(if $(ROBOT),--robot $(ROBOT),)
EVROOT_ARG   = $(if $(EVIDENCE_ROOT),--evidence-root $(EVIDENCE_ROOT),)

.PHONY: help setup setup-gpu keys test test-gpu lint formal qnx libcore deploy verify-mock verify-qnx \
        world-demo qnx-world-demo train serve-brain assets render render-video fuzz campaign blackbox \
        demo-video evidence-manifest third-party check ci-qnx clean mock-demo qnx-demo verify-v1 requirements-lock \
        _need-run

help:
	@sed -n 's/^## \{0,1\}//p' $(MAKEFILE_LIST)

## setup              host_sim/.venv from host_sim/requirements.txt (+ requirements.d/*.txt)
setup:
	@if [[ ! -x $(PY) ]]; then python3 -m venv host_sim/.venv; fi
	$(PY) -m pip install -q -r host_sim/requirements.txt $(foreach f,$(wildcard requirements.d/*.txt),-r $(f))

## setup-gpu          host_sim/.venv-gpu from host_sim/requirements-gpu.txt (brain-train)
setup-gpu:
	@test -f host_sim/requirements-gpu.txt || { echo "host_sim/requirements-gpu.txt missing [brain-train]" >&2; exit 3; }
	@if [[ ! -x host_sim/.venv-gpu/bin/python ]]; then python3 -m venv host_sim/.venv-gpu; fi
	host_sim/.venv-gpu/bin/python -m pip install -q -r host_sim/requirements-gpu.txt

## keys               generate the six AEGIS keys into $AEGIS_KEY_DIR (default ~/.config/aegis-qnx/keys)
keys:
	./scripts/aegis_keys.sh gen

## test               C unit tests (gcc) + host pytest (skip gate) under the net lock
test:
	@if $(MAKE) -C qnx_target -n host-test >/dev/null 2>&1; then \
	  echo "[test] make -C qnx_target host-test"; $(MAKE) -C qnx_target host-test; \
	else \
	  echo "[test] qnx_target has no host-test target yet: make -C qnx_target host test"; $(MAKE) -C qnx_target host test; \
	fi
	cd host_sim && $(NET_LOCK) .venv/bin/python -m pytest -q -m "not gpu and not qnx" tests

## test-gpu           pytest -m gpu (GPU venv if present)
test-gpu:
	cd host_sim && $(NET_LOCK) $(abspath $(PYGPU)) -m pytest -q -m gpu tests

## lint               project lint rules (self-tested) + shellcheck
lint:
	python3 scripts/aegis_lint.py --self-test
	python3 scripts/aegis_lint.py

## formal             TLC model checks (formal/check.sh, positive + negative configs)
formal:
	./formal/check.sh

## qnx                cross-compile the QNX OS 8.0 binaries (qcc -Werror; needs ~/qnx800)
qnx:
	$(MAKE) -C qnx_target qnx

## ci-qnx             SCRIPTS1-05: the QNX flavour with qcc -Werror (needs the SDP, so not on GitHub runners)
ci-qnx:
	@bash -c 'source scripts/qnx_env.sh && aegis_find_sdp >/dev/null' || { echo "QNX SDP 8.0 not found (~/qnx800): ci-qnx cannot run here" >&2; exit 3; }
	rm -rf qnx_target/build/x86_64
	bash -c 'source scripts/qnx_env.sh && aegis_source_sdp && $(MAKE) -C qnx_target qnx'
	file qnx_target/build/x86_64/*

## libcore            host libaegis_core.so (qnx-core)
libcore:
	$(MAKE) -C qnx_target libcore

## deploy             INTEGRATOR: build + push keys + start the stack on the guest (PROTO=v2|v1, ROBOT=)
deploy:
	./scripts/deploy_and_run.sh --proto $(PROTO) $(if $(ROBOT),--robot $(ROBOT),)

## verify-mock        verify_e2e.sh --target mock --scenario $(SCENARIO) (net lock + shared evidence lock)
verify-mock:
	$(NET_LOCK) $(EV_SHARED) ./scripts/verify_e2e.sh --target mock --scenario $(SCENARIO) --model $(MODEL) --seed $(SEED) $(ROBOT_ARG) $(EVROOT_ARG)

## verify-v1          the shipped v1 path against the mock (verify_e2e.sh --scenario v1-full)
verify-v1:
	$(NET_LOCK) $(EV_SHARED) ./scripts/verify_e2e.sh --target mock --scenario v1-full $(EVROOT_ARG)

## verify-qnx         INTEGRATOR: the same against the live guest (exclusive evidence lock)
verify-qnx:
	$(NET_LOCK) $(EV_EXCL) ./scripts/verify_e2e.sh --target qnx --scenario $(SCENARIO) --model $(MODEL) --seed $(SEED) $(ROBOT_ARG) $(EVROOT_ARG)

## world-demo         mock target + plantd + brain (MODEL=expert) + dashboard on 127.0.0.1:8080
world-demo:
	$(NET_LOCK) ./scripts/world_demo.sh --target mock --scenario $(SCENARIO) --model $(MODEL) --seed $(SEED) $(ROBOT_ARG)

## qnx-world-demo     INTEGRATOR: the same against the deployed guest
qnx-world-demo:
	$(NET_LOCK) ./scripts/world_demo.sh --target qnx --scenario $(SCENARIO) --model $(MODEL) --seed $(SEED) $(ROBOT_ARG)

## train              python -m brain.train.run (GPU venv; shared evidence lock)
train:
	cd host_sim && $(EV_SHARED) $(abspath $(PYGPU)) -m brain.train.run

## serve-brain        brain supervisor alone (MODEL=, ports 5570/5571)
serve-brain:
	cd host_sim && $(NET_LOCK) $(abspath $(PYGPU)) -m brain.serve.supervisor --model $(MODEL) \
	  --device $(if $(filter expert,$(MODEL)),cpu,cuda:$(or $(AEGIS_GPU_POLICY),0)) \
	  --ports $(or $(AEGIS_POLICY_PORTS),5570$(,)5571) --key-dir $(or $(AEGIS_KEY_DIR),$(HOME)/.config/aegis-qnx/keys) \
	  --run-dir $(or $(AEGIS_RUN_DIR),$(abspath host_sim/runs/serve-brain))

## assets             regenerate glb meshes from third_party/menagerie (render-3d)
assets:
	$(PY) host_sim/static/assets/tools/build_assets.py

## render             native still of RUN= at T= (default 0) (render-native, GPU 1)
render: _need-run
	cd host_sim && MUJOCO_GL=egl MUJOCO_EGL_DEVICE_ID=$(or $(AEGIS_GPU_RENDER),1) $(EV_SHARED) $(abspath $(PYGPU)) \
	  -m render.native still --run-dir $(abspath $(RUN)) --t $(or $(T),0) --camera cam_hero --out $(abspath $(RUN))/still.png

## render-video       native replay MP4 of RUN= (0.25x, labelled REPLAY)
render-video: _need-run
	cd host_sim && MUJOCO_GL=egl MUJOCO_EGL_DEVICE_ID=$(or $(AEGIS_GPU_RENDER),1) $(EV_SHARED) $(abspath $(PYGPU)) \
	  -m render.native replay --run-dir $(abspath $(RUN)) --speed 0.25 --camera cam_hero --twins split \
	  --out $(abspath $(RUN))/replay.mp4 --label "REPLAY of run $(notdir $(RUN)) · 0.25x"

## fuzz               qnx_target/fuzz/run.sh (shared evidence lock, <= 32 workers)
fuzz:
	@test -x qnx_target/fuzz/run.sh || { echo "qnx_target/fuzz/run.sh missing [fuzz]" >&2; exit 3; }
	@[[ "$(FUZZ_JOBS)" =~ ^[0-9]+$$ && $(FUZZ_JOBS) -ge 1 && $(FUZZ_JOBS) -le 32 ]] || { echo "FUZZ_JOBS must be 1..32" >&2; exit 2; }
	$(EV_SHARED) env AEGIS_FUZZ_JOBS=$(FUZZ_JOBS) qnx_target/fuzz/run.sh

## campaign           python -m campaign.run (shared evidence lock)
campaign:
	cd host_sim && $(NET_LOCK) $(EV_SHARED) .venv/bin/python -m campaign.run

## blackbox           python -m campaign.blackbox --run-dir RUN=
blackbox: _need-run
	cd host_sim && .venv/bin/python -m campaign.blackbox --run-dir $(abspath $(RUN))

## demo-video         INTEGRATOR: record the storyboard against the live guest (exclusive evidence lock)
demo-video:
	$(NET_LOCK) $(EV_EXCL) bash -c 'source scripts/qnx_env.sh && exec $(PY) demo/record_demo.py'

## evidence-manifest  check every manifest under codelab/evidence (hashes, git ancestry, no .tmp_ leftovers)
evidence-manifest:
	python3 scripts/evidence_manifest.py check

## third-party        concatenate third_party/notices/*.md into THIRD_PARTY.md (robot)
third-party:
	@ls third_party/notices/*.md >/dev/null 2>&1 || { echo "third_party/notices/*.md missing [robot]" >&2; exit 3; }
	{ echo "# Third-party components"; echo; echo "Generated by \`make third-party\` from third_party/notices/*.md; do not edit."; \
	  for f in third_party/notices/*.md; do echo; cat "$$f"; done; } > THIRD_PARTY.md.tmp
	mv THIRD_PARTY.md.tmp THIRD_PARTY.md

## requirements-lock  pin host_sim/requirements.txt with hashes into requirements.lock (pip-tools in a scratch venv)
requirements-lock:
	./scripts/lock_requirements.sh

## check              lint test verify-mock formal (everything CI runs)
check: lint test verify-mock formal

## mock-demo          (v1 alias) dashboard on :8080 against the Linux mock target
mock-demo:
	$(MAKE) -C qnx_target host
	$(NET_LOCK) $(PY) host_sim/dashboard_server.py --target mock --start-mock

## qnx-demo           (v1 alias) dashboard against the live QNX guest
qnx-demo:
	$(NET_LOCK) bash -c 'source scripts/qnx_env.sh && exec $(PY) host_sim/dashboard_server.py --target qnx --plant-port "$$QNX_HOST_UDP_PORT" --drive-timeout-ms "$$AEGIS_DRIVE_TIMEOUT_MS"'

clean:
	$(MAKE) -C qnx_target clean

_need-run:
	@test -n "$(RUN)" -a -d "$(RUN)" || { echo "set RUN=<run dir> (e.g. host_sim/runs/<run_id>)" >&2; exit 2; }

, := ,
