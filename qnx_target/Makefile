# AEGIS-QNX build
#
#   make            QNX SDP 8.0 cross-build (qcc -Vgcc_ntox86_64) -> build/x86_64/
#                   (needs: source ~/qnx800/qnxsdp-env.sh)
#   make host       Linux mock-target build (gcc + test-only QNX API shim) -> build/linux-mock/
#   make test       host C unit tests (CBF law, CRC32, device semantics, closed-loop sim)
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

.PHONY: all qnx host test clean check-env

all: qnx

qnx: check-env $(QNX_TARGETS)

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
