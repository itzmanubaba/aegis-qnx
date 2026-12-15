/*
 * Host unit tests for /dev/aegis device semantics (aegis_dev.h), the audit
 * monitor, and the lock-free seqlock snapshot under a concurrent writer.
 * Build + run: make -C qnx_target test
 */
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "aegis_dev.h"
#include "protocol.h"

static int g_fail = 0;
static int g_pass = 0;

#define CHECK(cond, ...)                                                  \
    do {                                                                  \
        if (cond) {                                                       \
            g_pass++;                                                     \
        } else {                                                          \
            g_fail++;                                                     \
            printf("  FAIL %s:%d: ", __FILE__, __LINE__);                 \
            printf(__VA_ARGS__);                                          \
            printf("\n");                                                 \
        }                                                                 \
    } while (0)

static int count_char(const char *s, char c) {
    int n = 0;
    for (; *s; ++s) n += *s == c;
    return n;
}

static void test_parsing(void) {
    printf("[dev] estop / cmd parsing\n");
    CHECK(aegis_dev_parse_estop("1\n", 2) == 1, "'1\\n' latches");
    CHECK(aegis_dev_parse_estop("STOP", 4) == 1, "'STOP' latches");
    CHECK(aegis_dev_parse_estop("  stop \n", 8) == 1, "' stop ' latches (case/space-insensitive)");
    CHECK(aegis_dev_parse_estop("0\n", 2) == 0, "'0' releases");
    CHECK(aegis_dev_parse_estop("RESET\n", 6) == 0, "'RESET' releases");
    CHECK(aegis_dev_parse_estop("2", 1) == -1, "'2' invalid");
    CHECK(aegis_dev_parse_estop("", 0) == -1, "empty invalid");
    CHECK(aegis_dev_parse_estop("10", 2) == -1, "'10' invalid (no prefix match)");

    CHECK(aegis_dev_parse_cmd("RESPAWN\n", 8) == AEGIS_CMD_RESPAWN, "RESPAWN");
    CHECK(aegis_dev_parse_cmd("respawn", 7) == AEGIS_CMD_RESPAWN, "respawn lower-case");
    CHECK(aegis_dev_parse_cmd("RESET_COUNTERS\n", 15) == AEGIS_CMD_RESET_COUNTERS, "RESET_COUNTERS");
    CHECK(aegis_dev_parse_cmd("RESPAWNX", 8) == AEGIS_CMD_INVALID, "RESPAWNX invalid");
    CHECK(aegis_dev_parse_cmd("slay -9", 7) == AEGIS_CMD_INVALID, "arbitrary text invalid");

    aegis_shared_state_t shm;
    memset(&shm, 0, sizeof(shm));
    aegis_dev_apply_estop(&shm, 1);
    CHECK(shm.estop_latched == 1, "estop latched in shm");
    aegis_dev_apply_estop(&shm, 0);
    CHECK(shm.estop_latched == 0, "estop released in shm");
    aegis_dev_apply_cmd(&shm, AEGIS_CMD_RESPAWN);
    aegis_dev_apply_cmd(&shm, AEGIS_CMD_RESPAWN);
    aegis_dev_apply_cmd(&shm, AEGIS_CMD_RESET_COUNTERS);
    CHECK(shm.cmd_respawn_seq == 2 && shm.cmd_reset_seq == 1, "command sequence counters bumped");
}

static void test_status_and_audit(void) {
    printf("[dev] status JSON + audit monitor transitions\n");
    static aegis_shared_state_t shm;
    static aegis_event_ring_t ring;
    aegis_audit_prev_t prev;
    memset(&shm, 0, sizeof(shm));
    memset(&ring, 0, sizeof(ring));
    memset(&prev, 0, sizeof(prev));
    shm.primary_pid = (int32_t)getpid();
    shm.primary_hb_ns = 1000;

    aegis_snapshot_t s;
    memset(&s, 0, sizeof(s));
    s.state = AEGIS_STATE_NOMINAL;
    s.active_role = AEGIS_ROLE_PRIMARY;
    s.has_peer = 1;
    s.cbf_margin[0] = 1.0f;
    s.cbf_margin[1] = 0.5f;
    aegis_snapshot_publish(&shm, &s);

    const aegis_event_t *fresh[AEGIS_AUDIT_MAX_NEW];
    CHECK(aegis_audit_poll(&shm, &prev, &ring, 2000, fresh) == 0, "first poll only primes state");

    s.failover_count = 1;
    s.active_role = AEGIS_ROLE_SHADOW;
    s.state = AEGIS_STATE_FAILOVER;
    s.clamp_events = 3;
    aegis_snapshot_publish(&shm, &s);
    int n = aegis_audit_poll(&shm, &prev, &ring, 3000, fresh);
    int saw_failover = 0, saw_clamp = 0;
    for (int i = 0; i < n; ++i) {
        saw_failover |= fresh[i]->code == AEGIS_EV_FAILOVER && fresh[i]->severity == SLOG2_CRITICAL;
        saw_clamp |= fresh[i]->code == AEGIS_EV_CBF_CLAMP;
    }
    CHECK(saw_failover, "failover audited as SLOG2_CRITICAL");
    CHECK(saw_clamp, "CBF clamp episode audited");

    shm.estop_latched = 1;
    n = aegis_audit_poll(&shm, &prev, &ring, 4000, fresh);
    CHECK(n == 1 && fresh[0]->code == AEGIS_EV_ESTOP, "estop latch audited (n=%d)", n);
    CHECK(aegis_audit_poll(&shm, &prev, &ring, 5000, fresh) == 0, "no duplicate events without change");

    s.active_role = AEGIS_ROLE_PRIMARY;
    s.state = AEGIS_STATE_NOMINAL;
    aegis_snapshot_publish(&shm, &s);
    n = aegis_audit_poll(&shm, &prev, &ring, 6000, fresh);
    CHECK(n >= 1 && fresh[0]->code == AEGIS_EV_HANDOVER, "handover back to PRIMARY audited");

    aegis_ring_push(&ring, 7000, 1, SLOG2_INFO, "quote \" and backslash \\ survive");
    static char json[AEGIS_STATUS_MAX];
    size_t len = aegis_dev_status_json(&shm, &ring, "unit-test", 8000, json, sizeof(json));
    CHECK(len > 100 && len < sizeof(json), "status length %zu", len);
    CHECK(strstr(json, "\"state\":\"NOMINAL\"") != NULL, "state name in JSON");
    CHECK(strstr(json, "\"active_role\":\"PRIMARY\"") != NULL, "role name in JSON");
    CHECK(strstr(json, "\"failover_count\":1") != NULL, "failover count in JSON");
    CHECK(strstr(json, "\"estop\":1") != NULL, "estop in JSON");
    CHECK(strstr(json, "\"margin_pct\":[") != NULL, "margin_pct in JSON");
    CHECK(strstr(json, "\\\" and backslash \\\\") != NULL, "event text JSON-escaped");
    CHECK(count_char(json, '{') == count_char(json, '}'), "balanced braces");
    CHECK(count_char(json, '[') == count_char(json, ']'), "balanced brackets");
    CHECK(json[len - 1] == '\n', "newline terminated for cat");

    char tiny[64];
    aegis_dev_status_json(&shm, &ring, "unit-test", 8000, tiny, sizeof(tiny));
    CHECK(strstr(tiny, "status_truncated") != NULL, "truncation yields valid error JSON, not garbage");
}

/* ---------------- seqlock stress: concurrent writer never produces torn reads ---------------- */
/* Count NO ACTIVE CONTROLLER events in one audit poll. */
static int no_ctrl_events(aegis_shared_state_t *shm, aegis_audit_prev_t *prev, aegis_event_ring_t *ring,
                          uint64_t now) {
    const aegis_event_t *fresh[AEGIS_AUDIT_MAX_NEW];
    int n = aegis_audit_poll(shm, prev, ring, now, fresh), c = 0;
    for (int i = 0; i < n; ++i) {
        c += fresh[i]->code == AEGIS_EV_NO_CONTROLLER && fresh[i]->severity == SLOG2_CRITICAL;
    }
    return c;
}

/* One primary heartbeat gap of gap_ms, shadow in standby; returns NO ACTIVE CONTROLLER events. */
static int gap_alarms(unsigned hang_ms, int configure, uint64_t gap_ms) {
    static aegis_shared_state_t shm;
    static aegis_event_ring_t ring;
    aegis_audit_prev_t prev;
    memset(&shm, 0, sizeof(shm));
    memset(&ring, 0, sizeof(ring));
    memset(&prev, 0, sizeof(prev));
    if (configure) {
        aegis_audit_set_hang_ms(&prev, hang_ms);
    }
    const uint64_t ms = 1000000ULL, hb = 1000 * ms;
    shm.primary_pid = (int32_t)getpid();
    shm.primary_hb_ns = hb;
    aegis_snapshot_t s;
    memset(&s, 0, sizeof(s));
    s.state = AEGIS_STATE_NOMINAL;
    s.active_role = AEGIS_ROLE_PRIMARY;
    aegis_snapshot_publish(&shm, &s);
    (void)no_ctrl_events(&shm, &prev, &ring, hb + 1 * ms);     /* prime */
    return no_ctrl_events(&shm, &prev, &ring, hb + gap_ms * ms);
}

static void test_no_controller_threshold(void) {
    printf("[dev] NO ACTIVE CONTROLLER threshold tracks the hang fence (-T)\n");
    /* kvm profile (and the unconfigured default) = the shadow's default hang fence, 50 ms. */
    CHECK(gap_alarms(0, 0, 50) == 0, "default: 50 ms gap is still alive (shadow tolerates <= 50 ms)");
    CHECK(gap_alarms(0, 0, 51) == 1, "default: 51 ms gap is NO ACTIVE CONTROLLER");
    CHECK(gap_alarms(50, 1, 51) == 1, "kvm -T 50: 51 ms gap alarms");
    /* tcg profile: the shadow tolerates up to 250 ms, so the auditor must too. */
    CHECK(gap_alarms(250, 1, 100) == 0, "tcg -T 250: 100 ms emulator stall is not an alarm");
    CHECK(gap_alarms(250, 1, 250) == 0, "tcg -T 250: 250 ms gap is not an alarm");
    CHECK(gap_alarms(250, 1, 251) == 1, "tcg -T 250: 251 ms gap alarms");
    /* Same clamp as shadow_controller -T. */
    aegis_audit_prev_t p;
    memset(&p, 0, sizeof(p));
    aegis_audit_set_hang_ms(&p, 3);
    CHECK(aegis_audit_no_ctrl_ns(&p) == (uint64_t)AEGIS_HANG_MS_MIN * 1000000ULL, "-T below minimum clamps to %u ms",
          AEGIS_HANG_MS_MIN);
    CHECK(gap_alarms(3, 1, 11) == 1 && gap_alarms(3, 1, 10) == 0, "clamped threshold applies");
}

static aegis_shared_state_t g_shm;
static volatile int g_stop;
static uint64_t g_pace_ns; /* 0 = free-running writer (worst case); else publish period */
static uint64_t g_k;       /* writer sequence; continues across runs so ticks stay monotonic */

static uint64_t mono_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
}

static void *writer(void *arg) {
    (void)arg;
    aegis_snapshot_t s;
    memset(&s, 0, sizeof(s));
    uint64_t next = mono_ns();
    while (!g_stop) {
        uint64_t k = ++g_k;
        if (g_pace_ns) {
            next += g_pace_ns;
            while (!g_stop && mono_ns() < next) {
            }
        }
        s.tick_count = k;
        s.last_seq = k;
        s.q[0] = s.q[1] = (float)(k & 0xffff);
        s.tau_safe[0] = s.tau_safe[1] = (float)(k & 0xffff);
        s.clamp_events = (uint32_t)k;
        aegis_snapshot_publish(&g_shm, &s);
    }
    return NULL;
}

static void seqlock_run(uint64_t pace_ns, long *ok_out, long *torn_out, long *busy_out, long *back_out) {
    pthread_t th;
    g_stop = 0;
    g_pace_ns = pace_ns;
    pthread_create(&th, NULL, writer, NULL);
    long torn = 0, ok = 0, busy = 0;
    uint64_t last = 0;
    long backwards = 0;
    for (int i = 0; i < 2000000; ++i) {
        aegis_snapshot_t r;
        if (!aegis_snapshot_read(&g_shm, &r)) {
            busy++;
            continue;
        }
        float expect = (float)(r.tick_count & 0xffff);
        if (r.last_seq != r.tick_count || r.q[0] != expect || r.q[1] != expect ||
            r.tau_safe[1] != expect || r.clamp_events != (uint32_t)r.tick_count) {
            torn++;
        } else {
            ok++;
        }
        if (r.tick_count < last) {
            backwards++;
        }
        last = r.tick_count;
    }
    g_stop = 1;
    pthread_join(th, NULL);
    *ok_out = ok;
    *torn_out = torn;
    *busy_out = busy;
    *back_out = backwards;
}

static void test_seqlock(void) {
    long ok, torn, busy, backwards;
    printf("[seqlock] 2M concurrent reads vs. a free-running (worst-case) writer\n");
    seqlock_run(0, &ok, &torn, &busy, &backwards);
    printf("  consistent=%ld torn=%ld busy(retry-limit)=%ld\n", ok, torn, busy);
    CHECK(torn == 0, "no torn snapshots (%ld)", torn);
    CHECK(backwards == 0, "snapshots never go back in time (%ld)", backwards);
    /* A free-running writer starves readers by an amount that depends on the host scheduler and
     * core placement (measured 46k..1.1M of 2M on the same host), so here we only require progress;
     * the quantitative liveness bound is checked below against a paced writer. */
    CHECK(ok > 0, "reader made progress vs free-running writer (%ld)", ok);

    /* Paced writer at 100 kHz: 100x the 1 kHz control loop, i.e. still far beyond the real publish
     * rate. Readers must almost always get a consistent snapshot within the retry limit. */
    printf("[seqlock] 2M concurrent reads vs. a 100 kHz writer (100x the control rate)\n");
    seqlock_run(10000, &ok, &torn, &busy, &backwards);
    printf("  consistent=%ld torn=%ld busy(retry-limit)=%ld\n", ok, torn, busy);
    CHECK(torn == 0, "no torn snapshots at 100 kHz (%ld)", torn);
    CHECK(backwards == 0, "snapshots never go back in time at 100 kHz (%ld)", backwards);
    CHECK(ok > 1990000, "reader progress >= 99.5%% at 100 kHz (%ld)", ok);
}

int main(void) {
    test_parsing();
    test_status_and_audit();
    test_no_controller_threshold();
    test_seqlock();
    printf("\n%d checks passed, %d failed\n", g_pass, g_fail);
    return g_fail ? 1 : 0;
}
