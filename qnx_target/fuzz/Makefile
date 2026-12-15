# AEGIS-QNX fuzzing (host only; owned by the fuzz stream).
#
#   make -C qnx_target/fuzz            build libFuzzer harnesses (clang, ASan+UBSan) -> build/fuzz/
#   make -C qnx_target/fuzz replay     build standalone replay drivers (gcc, ASan+UBSan) -> build/replay/
#   make -C qnx_target/fuzz golden     v2 reference self-test against CONTRACT §3.10 + FIPS/RFC 4231
#   ./run.sh                           build + run every harness (see run.sh for knobs)
#
# v2 differential mode switches on automatically when ../../shared/aegis_proto_v2.h exists
# (qnx-core's header); then LIBAEGIS_CORE must point at the host libaegis_core build.

CLANG    ?= clang
CC_RPL   ?= gcc
INC      := -I../../shared -I../src -I../compat -Iv2
V2INC    := -I../src/v2
DEFS     := -D_GNU_SOURCE
SAN      := -fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-omit-frame-pointer
FUZZFL   := -g -O1 -std=gnu11 -Wall -Wextra -Werror -Wno-unused-function $(DEFS) $(INC)
HAVE_V2  := $(if $(wildcard ../../shared/aegis_proto_v2.h),1,0)
LIBAEGIS_CORE ?=
V2DEFS   := -DAEGIS_HAVE_V2_CORE=$(HAVE_V2)
V2LIBS   := $(if $(filter 1,$(HAVE_V2)),$(LIBAEGIS_CORE),)

V1 := fuzz_v1_rx fuzz_v1_devparse fuzz_v1_status fuzz_v1_cbf
V2 := fuzz_v2_open fuzz_v2_devparse
ALL := $(V1) $(V2)

HDRS := $(wildcard common/*.h v2/*.h v2/ref/*.h ../src/*.h ../src/v2/*.h ../compat/*.h ../../shared/*.h)

.PHONY: all replay golden clean list
all: $(addprefix build/fuzz/,$(ALL))
replay: $(addprefix build/replay/,$(ALL))
list:
	@echo $(ALL)

build/fuzz build/replay build/tools:
	mkdir -p $@

build/fuzz/fuzz_v1_%: v1/fuzz_v1_%.c $(HDRS) | build/fuzz
	$(CLANG) $(FUZZFL) $(SAN) -fsanitize=fuzzer $< -o $@ -lm -lpthread

build/fuzz/fuzz_v2_%: v2/fuzz_v2_%.c $(HDRS) | build/fuzz
	$(CLANG) $(FUZZFL) $(V2DEFS) $(V2INC) $(SAN) -fsanitize=fuzzer $< -o $@ $(V2LIBS) -lm -lpthread

build/replay/fuzz_v1_%: v1/fuzz_v1_%.c common/replay_main.c $(HDRS) | build/replay
	$(CC_RPL) $(FUZZFL) $(SAN) $< common/replay_main.c -o $@ -lm -lpthread

build/replay/fuzz_v2_%: v2/fuzz_v2_%.c common/replay_main.c $(HDRS) | build/replay
	$(CC_RPL) $(FUZZFL) $(V2DEFS) $(V2INC) $(SAN) $< common/replay_main.c -o $@ $(V2LIBS) -lm -lpthread

build/tools/v2_golden_check: tools/v2_golden_check.c v2/ref/aegis_v2_ref.h | build/tools
	$(CC_RPL) -O1 -std=gnu11 -Wall -Wextra -Werror $< -o $@ -lm

golden: build/tools/v2_golden_check
	python3 tools/gen_v2_vectors.py build/tools/vectors >/dev/null
	./build/tools/v2_golden_check build/tools/vectors

clean:
	rm -rf build
