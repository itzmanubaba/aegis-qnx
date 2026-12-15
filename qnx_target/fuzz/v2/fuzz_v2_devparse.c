/*
 * libFuzzer harness: /dev/aegis write grammar of CONTRACT §4.9 (estop latch-only, estop_reset
 * RESET/ENABLE, cmd RESPAWN|RESET_COUNTERS|HANDBACK|MARK <tok>|PAYLOAD <kg>|LOG_LEVEL <0..3>),
 * conformance of the shipped v1 parser to it, and self-consistency of the reference.
 *
 * Input: node:u8 (0 estop, 1 estop_reset, 2 cmd) then the write payload.
 *
 * Oracles:
 *   V1-ESTOP-RELEASE  the shipped v1 /dev/aegis/estop node releases ESTOP on a write; contract v2
 *                     makes that node latch-only and puts release behind a two-step reset (RESMGR1-02)
 *   V2REF-*           reference self-checks (accepted MARK token charset/length, PAYLOAD in [0,2])
 */
#include "aegis_dev.h"
#include "../common/fuzz_common.h"
#include "ref/aegis_v2_ref.h"

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size) {
    if (size < 1) return 0;
    const int node = data[0] % 3;
    const uint8_t *w = data + 1;
    const size_t n = size - 1;
    char mark[33] = {0};
    double kg = -1;
    int r = ref_dev_parse(node, w, n, mark, &kg);
    if (r > 0 && memchr(w, 0, n)) AEGIS_ORACLE("V2REF-NUL", "reference accepted a NUL");
    if (r == REF_W_MARK) {
        size_t k = strlen(mark);
        if (k < 1 || k > 32) AEGIS_ORACLE("V2REF-MARK", "token length %zu", k);
    }
    if (r == REF_W_PAYLOAD && !(kg >= 0.0 && kg <= 2.0)) AEGIS_ORACLE("V2REF-PAYLOAD", "kg=%g", kg);

    if (node == REF_NODE_ESTOP) {
        /* same bytes into the shipped v1 handler (63-byte buffer as aegis_resmgr.c) */
        char buf[64];
        size_t m = n < 63 ? n : 63;
        memcpy(buf, w, m);
        buf[m] = 0;
        if (aegis_dev_parse_estop(buf, m) == 0)
            AEGIS_ORACLE("V1-ESTOP-RELEASE", "v1 /dev/aegis/estop releases ESTOP on a %zu-byte write", n);
    }
    return 0;
}
