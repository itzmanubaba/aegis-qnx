/*
 * libFuzzer harness: /dev/aegis/{estop,cmd} write parsing (v1, aegis_dev.h).
 *
 * Models the QNX resmgr io_write handler (aegis_resmgr.c) byte for byte:
 *   total = write size; n = min(total, 63); parse buf[0..n); on success the reply
 *   acknowledges *total* bytes.
 * and the Linux mock's FIFO handler (mock_resmgr.c handle_fifo: read <= 127 bytes, split on '\n',
 * apply every line, silently drop invalid ones).
 *
 * Input: byte 0 bit0 selects the node (0 = estop, 1 = cmd); bytes 1.. are the write payload.
 *
 * Oracles (contract §4.9 "bounded length, NUL-safe, full-token match, never partially applied"):
 *   DEV-NUL       accepted although the written bytes contain a NUL      (RESMGR1-04)
 *   DEV-TRUNC     accepted although the write was longer than the 63-byte buffer, i.e. bytes the
 *                 handler never looked at were acknowledged as consumed   (RESMGR1-04 / L-28)
 *   DEV-MOCKDIFF  the Linux mock applies a different sequence of actions than QNX for the same
 *                 write (one write -> zero/one action on QNX, any number on the mock) (RESMGR1-07)
 *   DEV-REF       otherwise-clean write (no NUL, fits) where v1 and a strict reference disagree
 */
#include "aegis_dev.h"
#include "../common/fuzz_common.h"

#define QNX_WBUF 64   /* char buf[64] in aegis_resmgr.c io_write_handler */
#define MOCK_RBUF 128 /* char buf[128] in mock_resmgr.c handle_fifo */

static int ref_is_ws(unsigned char c) { return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\v' || c == '\f'; }

/* Strict reference for the v1 grammar: whole write, ASCII whitespace trimmed, printable only, no NUL. */
static int ref_parse(int is_cmd, const uint8_t *d, size_t n) {
    size_t a = 0, b = n;
    while (a < b && ref_is_ws(d[a])) a++;
    while (b > a && ref_is_ws(d[b - 1])) b--;
    char tok[32];
    if (b - a >= sizeof(tok)) return -1;
    for (size_t i = a; i < b; ++i) {
        if (d[i] < 0x21 || d[i] > 0x7e) return -1;
        tok[i - a] = (char)toupper(d[i]);
    }
    tok[b - a] = 0;
    if (is_cmd) {
        if (!strcmp(tok, "RESPAWN")) return AEGIS_CMD_RESPAWN;
        if (!strcmp(tok, "RESET_COUNTERS")) return AEGIS_CMD_RESET_COUNTERS;
        return AEGIS_CMD_INVALID;
    }
    if (!strcmp(tok, "1") || !strcmp(tok, "STOP")) return 1;
    if (!strcmp(tok, "0") || !strcmp(tok, "RESET")) return 0;
    return -1;
}

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size) {
    if (size < 1) return 0;
    const int is_cmd = data[0] & 1;
    const uint8_t *w = data + 1;
    const size_t total = size - 1;
    if (total > 4096) return 0;

    /* ---- QNX resmgr path (copied semantics of io_write_handler) ---- */
    char buf[QNX_WBUF];
    size_t n = total < sizeof(buf) - 1 ? total : sizeof(buf) - 1;
    memcpy(buf, w, n);
    buf[n] = '\0';
    int qnx = is_cmd ? aegis_dev_parse_cmd(buf, n) : aegis_dev_parse_estop(buf, n);
    int qnx_ok = is_cmd ? qnx != AEGIS_CMD_INVALID : qnx >= 0;

    /* ---- Linux mock path (copied semantics of handle_fifo) ---- */
    int mock_actions[MOCK_RBUF];
    int n_mock = 0;
    {
        char mb[MOCK_RBUF];
        size_t mn = total < sizeof(mb) - 1 ? total : sizeof(mb) - 1;
        if (mn > 0) {
            memcpy(mb, w, mn);
            mb[mn] = '\0';
            char *save = NULL;
            for (char *line = strtok_r(mb, "\n", &save); line; line = strtok_r(NULL, "\n", &save)) {
                size_t len = strlen(line);
                int v = is_cmd ? aegis_dev_parse_cmd(line, len) : aegis_dev_parse_estop(line, len);
                if (is_cmd ? v != AEGIS_CMD_INVALID : v >= 0) mock_actions[n_mock++] = v;
            }
        }
    }

    int ref = ref_parse(is_cmd, w, total);
    int ref_ok = is_cmd ? ref != AEGIS_CMD_INVALID : ref >= 0;

    if (qnx_ok && memchr(w, 0, total) != NULL) {
        AEGIS_ORACLE("DEV-NUL", "%s write of %zu bytes containing NUL accepted as %d", is_cmd ? "cmd" : "estop",
                     total, qnx);
    }
    if (qnx_ok && total > sizeof(buf) - 1) {
        AEGIS_ORACLE("DEV-TRUNC", "%s write of %zu bytes accepted as %d after parsing only %zu bytes",
                     is_cmd ? "cmd" : "estop", total, qnx, n);
    }
    if (n_mock != (qnx_ok ? 1 : 0) || (qnx_ok && mock_actions[0] != qnx)) {
        AEGIS_ORACLE("DEV-MOCKDIFF", "%s write: QNX applies %s%d, Linux mock applies %d action(s) (first %d)",
                     is_cmd ? "cmd" : "estop", qnx_ok ? "" : "nothing/EINVAL ", qnx, n_mock,
                     n_mock ? mock_actions[0] : 0);
    }
    if (total <= sizeof(buf) - 1 && !memchr(w, 0, total) && (qnx_ok != ref_ok || (qnx_ok && qnx != ref))) {
        AEGIS_ORACLE("DEV-REF", "%s: v1 parse %d vs strict reference %d", is_cmd ? "cmd" : "estop", qnx, ref);
    }
    return 0;
}
