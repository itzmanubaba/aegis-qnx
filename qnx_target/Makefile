# AEGIS-QNX build
#
#   make            QNX SDP 8.0 cross-build (qcc -Vgcc_ntox86_64) -> build/x86_64/
#                   (needs: source ~/qnx800/qnxsdp-env.sh)
#   make host       Linux mock-target build (gcc + test-only QNX API shim) -> build/linux-mock/
#   make test       host C unit tests (CBF law, CRC32, device semantics, closed-loop sim)
#
# v2 (contract docs/mega/CONTRACT.md, N-DOF, protocol v2):
#   make qnx        also cross-builds the 4 v2 binaries -> build/v2/x86_64/
#                   (aegis_primary, aegis_shadow, aegis_resmgr2, chaos_hog)
#   make v2-host    LINUX MOCK TARGET v2 binaries -> build/v2/linux-mock/
#   make libcore    host libaegis_core.so -> build/v2/lib/
#   make host-test  v2 C unit / closed-loop / process tests (run under flock /tmp/aegis-net.lock)
#
# Every flavour builds with -Wall -Wextra -Werror.

ARCH      ?= x86_64
QCC       := qcc -Vgcc_nto$(ARCH)
HOSTCC    ?= gcc
WARN      := -Wall -Wextra -Werror
INCLUDES  := -I../shared -Isrc -Icompat
CFLAGS    := -O2 $(WARN) -std=gnu11 $(INCLUDES)
QNX_LIBS  := -lslog2 -lsocket -lm
HOST_LIBS := -lm -lpthread
HOST_DEFS := -D_GNU_SOURCE

BIN_DIR   := build/$(ARCH)
MOCK_DIR  := build/linux-mock
TEST_DIR  := build/tests

COMMON_HDRS := ../shared/protocol.h src/cbf_filter.h src/aegis_ctrl.h src/aegis_rt.h \
               src/aegis_shm.h src/aegis_dev.h src/aegis_events.h compat/aegis_os.h \
               compat/linux_qnx_shim.h

QNX_TARGETS  := $(BIN_DIR)/aegis_resmgr $(BIN_DIR)/safety_supervisor \
                $(BIN_DIR)/shadow_controller $(BIN_DIR)/chaos_hog
MOCK_TARGETS := $(MOCK_DIR)/mock_resmgr $(MOCK_DIR)/safety_supervisor \
                $(MOCK_DIR)/shadow_controller $(MOCK_DIR)/chaos_hog
TESTS        := $(TEST_DIR)/test_cbf $(TEST_DIR)/test_dev

.PHONY: all qnx host test clean check-env v2-host v2-qnx libcore host-test host-test-unit

all: qnx

qnx: check-env $(QNX_TARGETS) v2-qnx

check-env:
	@if [ -z "$$QNX_TARGET" ] || ! command -v qcc >/dev/null 2>&1; then \
		echo "ERROR: QNX SDP 8.0 environment not found (QNX_TARGET unset or qcc missing)."; \
		echo "       Run: source ~/qnx800/qnxsdp-env.sh   (or use 'make host' / 'make test')"; \
		exit 1; \
	fi

$(BIN_DIR) $(MOCK_DIR) $(TEST_DIR):
	mkdir -p $@

# ---------------- QNX OS 8.0 (native APIs) ----------------
$(BIN_DIR)/%: src/%.c $(COMMON_HDRS) | $(BIN_DIR)
	$(QCC) $(CFLAGS) $< -o $@ $(QNX_LIBS)

# ---------------- Linux mock target (test only) ----------------
host: $(MOCK_TARGETS)

$(MOCK_DIR)/mock_resmgr: linux_mock/mock_resmgr.c $(COMMON_HDRS) | $(MOCK_DIR)
	$(HOSTCC) $(HOST_DEFS) $(CFLAGS) $< -o $@ $(HOST_LIBS)

$(MOCK_DIR)/%: src/%.c $(COMMON_HDRS) | $(MOCK_DIR)
	$(HOSTCC) $(HOST_DEFS) $(CFLAGS) $< -o $@ $(HOST_LIBS)

# ---------------- host unit tests ----------------
test: $(TESTS)
	@for t in $(TESTS); do echo "== $$t"; ./$$t || exit 1; done

$(TEST_DIR)/%: tests/%.c $(COMMON_HDRS) | $(TEST_DIR)
	$(HOSTCC) $(HOST_DEFS) $(CFLAGS) $< -o $@ $(HOST_LIBS)

clean:
	rm -rf build

# ======================================================================
# v2
# ======================================================================
V2_INC    := -I../shared -Isrc/v2 -Isrc/gen -Isrc -Icompat
GIT_SHA   := $(shell git rev-parse --short=7 HEAD 2>/dev/null || echo unknown)
V2_CFLAGS := -O2 $(WARN) -std=gnu11 $(V2_INC) -DAEGIS_BUILD=\"$(GIT_SHA)\"
V2_HDRS   := $(wildcard ../shared/aegis_proto_v2.h ../shared/aegis_params_v2.h src/v2/*.h src/gen/*.h) \
             compat/aegis_os.h compat/linux_qnx_shim.h src/aegis_rt.h
V2_QNX    := build/v2/x86_64
V2_MOCK   := build/v2/linux-mock
V2_TEST   := build/v2/tests
V2_LIB    := build/v2/lib

V2_QNX_BINS  := $(V2_QNX)/aegis_primary $(V2_QNX)/aegis_shadow $(V2_QNX)/aegis_resmgr2 $(V2_QNX)/chaos_hog
V2_MOCK_BINS := $(V2_MOCK)/aegis_primary $(V2_MOCK)/aegis_shadow $(V2_MOCK)/mock_resmgr2
V2_TESTS     := $(V2_TEST)/test_crypto $(V2_TEST)/test_dyn $(V2_TEST)/test_rx $(V2_TEST)/test_shm2 \
                $(V2_TEST)/test_status $(V2_TEST)/test_shield

$(V2_QNX) $(V2_MOCK) $(V2_TEST) $(V2_LIB):
	mkdir -p $@

v2-qnx: check-env $(V2_QNX_BINS)

$(V2_QNX)/aegis_primary: src/v2/aegis_ctrl_main.c $(V2_HDRS) | $(V2_QNX)
	$(QCC) $(V2_CFLAGS) $< -o $@ $(QNX_LIBS)
$(V2_QNX)/aegis_shadow: src/v2/aegis_ctrl_main.c $(V2_HDRS) | $(V2_QNX)
	$(QCC) $(V2_CFLAGS) -DAEGIS_BIN_SHADOW $< -o $@ $(QNX_LIBS)
$(V2_QNX)/aegis_resmgr2: src/v2/aegis_resmgr2.c $(V2_HDRS) | $(V2_QNX)
	$(QCC) $(V2_CFLAGS) $< -o $@ $(QNX_LIBS)
$(V2_QNX)/chaos_hog: src/chaos_hog.c $(COMMON_HDRS) | $(V2_QNX)
	$(QCC) $(CFLAGS) $< -o $@ $(QNX_LIBS)

v2-host: $(V2_MOCK_BINS)

$(V2_MOCK)/aegis_primary: src/v2/aegis_ctrl_main.c $(V2_HDRS) | $(V2_MOCK)
	$(HOSTCC) $(HOST_DEFS) $(V2_CFLAGS) $< -o $@ $(HOST_LIBS) -lrt
$(V2_MOCK)/aegis_shadow: src/v2/aegis_ctrl_main.c $(V2_HDRS) | $(V2_MOCK)
	$(HOSTCC) $(HOST_DEFS) $(V2_CFLAGS) -DAEGIS_BIN_SHADOW $< -o $@ $(HOST_LIBS) -lrt
$(V2_MOCK)/mock_resmgr2: linux_mock/mock_resmgr2.c $(V2_HDRS) | $(V2_MOCK)
	$(HOSTCC) $(HOST_DEFS) $(V2_CFLAGS) $< -o $@ $(HOST_LIBS) -lrt

libcore: $(V2_LIB)/libaegis_core.so

$(V2_LIB)/libaegis_core.so: src/v2/libcore.c $(V2_HDRS) | $(V2_LIB)
	$(HOSTCC) $(HOST_DEFS) $(V2_CFLAGS) -fPIC -shared -fvisibility=hidden $< -o $@ -lm -lrt

$(V2_TEST)/%: tests/v2/%.c $(V2_HDRS) tests/v2/tcheck.h | $(V2_TEST)
	$(HOSTCC) $(HOST_DEFS) $(V2_CFLAGS) -Itests/v2 $< -o $@ $(HOST_LIBS) -lrt

PY ?= $(shell for p in ../host_sim/.venv/bin/python /home/cc/work/aegis-qnx/host_sim/.venv/bin/python; do test -x $$p && { echo $$p; exit; }; done; echo python3)

# Process tests bind loopback UDP ports and start mock processes: the caller holds /tmp/aegis-net.lock
# (e.g. flock /tmp/aegis-net.lock make -C qnx_target host-test).
# host-test binds UDP ports (test_mock_procs): run it as  flock /tmp/aegis-net.lock make -C qnx_target host-test
host-test: host-test-unit
	$(PY) tests/v2/test_mock_procs.py

# unit + closed-loop tests that bind no ports
host-test-unit: $(V2_TESTS) v2-host libcore
	./$(V2_TEST)/test_crypto
	./$(V2_TEST)/test_dyn gen3 tests/v2/data/dyn_gen3.csv
	./$(V2_TEST)/test_dyn planar2 tests/v2/data/dyn_planar2.csv
	./$(V2_TEST)/test_rx
	./$(V2_TEST)/test_shm2
	./$(V2_TEST)/test_status
	./$(V2_TEST)/test_shield
	$(PY) tests/v2/closed_loop_mujoco.py --quick
