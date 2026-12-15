/*
 * libFuzzer harness: /dev/aegis/status renderer (v1, aegis_dev_status_json) fed by the real
 * audit monitor (aegis_audit_poll), so event texts come from the real format strings.
 *
 * Input: two snapshots' worth of fuzzer bytes (floats are raw bit patterns or plausible values,
 * counters are raw), plus pids/heartbeat/estop words. Poll #1 primes the monitor, poll #2 emits
 * events, then the status JSON is rendered into the production 4096-byte buffer.
 *
 * Oracles:
 *   STATUS-JSON   output is not one strict RFC 8259 JSON object (e.g. "nan"/"inf" tokens)   (L-28)
 *   STATUS-TRUNC  a readable snapshot rendered as {"error":"status_truncated"} (all data lost) (WEB3-03)
 *   STATUS-NOLF   output not '\n'-terminated or longer than the buffer
 */
#include "aegis_dev.h"
#include "../common/fuzz_common.h"
#include "../common/json_strict.h"

static void fill_snap(fz_reader_t *r, aegis_snapshot_t *s) {
    s->tick_count = fz_u64(r);
    s->last_seq = fz_u64(r);
    s->t_ns = fz_u64(r);
    for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i) {
        s->q[i] = fz_float_mix(r, 3.0f);
        s->dq[i] = fz_float_mix(r, 10.0f);
        s->tau_ai[i] = fz_float_mix(r, 100.0f);
        s->tau_in[i] = fz_float_mix(r, 100.0f);
        s->tau_safe[i] = fz_float_mix(r, 20.0f);
        s->cbf_margin[i] = fz_float_mix(r, 3.0f);
    }
    s->state = fz_u8(r) % 8u;
    s->active_role = fz_u8(r) % 4u;
    s->clamp_mask = fz_u32(r);
    s->clamp_events = fz_u32(r);
    s->clamp_ticks = fz_u32(r);
    s->watchdog_events = fz_u32(r);
    s->estop_events = fz_u32(r);
    s->failover_count = fz_u32(r);
    s->crc_rejects = fz_u32(r);
    s->limit_violations = fz_u32(r);
    s->peer_ip = fz_u32(r);
    s->peer_port = fz_u16(r);
    s->has_peer = fz_u16(r);
}

/* Never let the fuzzer drive kill(2) at arbitrary pids (pid -1 = every process). */
static int32_t safe_pid(uint8_t sel) {
    switch (sel % 4u) {
    case 0: return 0;
    case 1: return (int32_t)getpid();
    case 2: return 999999999;   /* certainly not alive */
    default: return -5;
    }
}

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size) {
    fz_reader_t r = { data, size, 0 };
    static aegis_shared_state_t shm;
    static aegis_event_ring_t ring;
    memset(&shm, 0, sizeof(shm));
    memset(&ring, 0, sizeof(ring));
    aegis_audit_prev_t prev;
    memset(&prev, 0, sizeof(prev));
    const aegis_event_t *out[AEGIS_AUDIT_MAX_NEW];
    const uint64_t now = 10ULL * 1000000000ULL;

    for (int round = 0; round < 2; ++round) {
        aegis_snapshot_t s;
        memset(&s, 0, sizeof(s));
        fill_snap(&r, &s);
        aegis_snapshot_publish(&shm, &s);
        shm.primary_pid = safe_pid(fz_u8(&r));
        shm.shadow_pid = safe_pid(fz_u8(&r));
        shm.primary_hb_ns = now - (fz_u32(&r) % 1000000000u);
        shm.shadow_hb_ns = now - (fz_u32(&r) % 1000000000u);
        shm.shadow_active = fz_u8(&r) & 1u;
        shm.estop_latched = fz_u8(&r) & 1u;
        shm.lockstep_checks = fz_u64(&r);
        shm.lockstep_mismatch = fz_u64(&r);
        shm.respawn_count = fz_u32(&r);
        (void)aegis_audit_poll(&shm, &prev, &ring, now, out);
    }

    char buf[AEGIS_STATUS_MAX];
    memset(buf, 0xA5, sizeof(buf));
    size_t n = aegis_dev_status_json(&shm, &ring, AEGIS_PLATFORM_NAME, now, buf, sizeof(buf));
    if (n == 0 || n >= sizeof(buf) || buf[n - 1] != '\n') {
        AEGIS_ORACLE("STATUS-NOLF", "status length %zu (buffer %zu) not newline-terminated", n, sizeof(buf));
    }
    const char *err = NULL;
    size_t at = 0;
    if (!json_strict_object(buf, n, &err, &at)) {
        char ctx[48] = {0};
        size_t s0 = at > 16 ? at - 16 : 0;
        size_t k = n - s0 < sizeof(ctx) - 1 ? n - s0 : sizeof(ctx) - 1;
        memcpy(ctx, buf + s0, k);
        for (size_t i = 0; i < k; ++i) if ((unsigned char)ctx[i] < 0x20) ctx[i] = '.';
        AEGIS_ORACLE("STATUS-JSON", "invalid JSON (%s) at byte %zu near \"%s\"", err ? err : "?", at, ctx);
    }
    if (n >= 26 && strstr(buf, "\"status_truncated\"") != NULL) {
        AEGIS_ORACLE("STATUS-TRUNC", "readable snapshot rendered as status_truncated (all fields lost)");
    }
    return 0;
}
