# AEGIS-QNX top-level convenience targets
#   make setup        Python venv for host_sim (uses uv if present, else python3 -m venv)
#   make test         C unit tests (gcc) + Python tests (protocol sync, plant, dashboard, mock-target integration)
#   make qnx          cross-build the 4 QNX OS 8.0 binaries (needs: source ~/qnx800/qnxsdp-env.sh)
#   make mock-demo    dashboard on http://127.0.0.1:8080 against the Linux mock target (no QNX needed)
#   make qnx-demo     dashboard against the live QNX 8.0 QEMU guest
#   make verify-mock  scripts/verify_e2e.sh --mock
#   make lint         project lint rules (self-tested) + shellcheck
#   make formal       TLC model check of the failover protocol (formal/AegisFailover.tla)
#   make check        everything CI runs: lint, test, verify-mock, formal
#   make demo-video   record the storyboard against the live QNX guest -> demo/out/aegis_qnx_demo.webm
PY := host_sim/.venv/bin/python
SHELL := /bin/bash

.PHONY: setup test qnx mock-demo qnx-demo verify-mock lint formal check demo-video clean

setup:
	@if command -v uv >/dev/null 2>&1; then \
		uv venv -q host_sim/.venv && uv pip install -q --python $(PY) -r host_sim/requirements.txt; \
	else \
		python3 -m venv host_sim/.venv && $(PY) -m pip install -q -r host_sim/requirements.txt; \
	fi

test:
	$(MAKE) -C qnx_target host test
	cd host_sim && .venv/bin/python -m pytest -q tests

qnx:
	$(MAKE) -C qnx_target qnx

mock-demo:
	$(MAKE) -C qnx_target host
	$(PY) host_sim/dashboard_server.py --target mock --start-mock

qnx-demo:
	source scripts/qnx_env.sh && $(PY) host_sim/dashboard_server.py --target qnx --plant-port "$$QNX_HOST_UDP_PORT" --drive-timeout-ms "$$AEGIS_DRIVE_TIMEOUT_MS"

verify-mock:
	./scripts/verify_e2e.sh --mock

lint:
	python3 scripts/aegis_lint.py --self-test
	python3 scripts/aegis_lint.py

formal:
	./formal/check.sh

check: lint test verify-mock formal

demo-video:
	source scripts/qnx_env.sh && $(PY) demo/record_demo.py

clean:
	$(MAKE) -C qnx_target clean
