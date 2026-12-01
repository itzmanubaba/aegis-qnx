/*
 * AEGIS-QNX /dev/aegis/{status,estop,cmd} device semantics, shared by the native QNX resource
 * manager (aegis_resmgr.c) and the Linux mock (linux_mock/mock_resmgr.c).
 *
 *   /dev/aegis/status  (r)  JSON safety snapshot + last audit events
 *   /dev/aegis/estop   (rw) "1"/"STOP" latch, "0"/"RESET" release; read -> 0|1
 *   /dev/aegis/cmd     (rw) "RESPAWN" | "RESET_COUNTERS"; read -> last result
 *
 * Pure functions + a fixed-size event ring: no heap anywhere.
 */
#ifndef AEGIS_DEV_H
#define AEGIS_DEV_H

#include <ctype.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "aegis_events.h"
#include "aegis_os.h"
#include "aegis_shm.h"
#include "cbf_filter.h"
#include "protocol.h"

#define AEGIS_EVENT_RING     32u
#define AEGIS_EVENT_TEXT     104u
#define AEGIS_STATUS_EVENTS  8u
#define AEGIS_STATUS_MAX     4096u

/* slog2 severities are identical on QNX and in the Linux shim (0..7). */
static inline const char *aegis_sev_name(uint8_t sev) {
    static const char *const names[] = { "SHUTDOWN", "CRITICAL", "ERROR", "WARNING",
                                         "NOTICE", "INFO", "DEBUG1", "DEBUG2" };
    return names[sev & 7u];
}

typedef struct {
    uint64_t t_ns;
    uint16_t code;
    uint8_t  severity;
    char     text[AEGIS_EVENT_TEXT];
} aegis_event_t;

typedef struct {
    aegis_event_t ev[AEGIS_EVENT_RING];
    uint32_t      total;                 /* monotonically increasing event count */
} aegis_event_ring_t;

__attribute__((format(printf, 5, 6)))
static inline const aegis_event_t *aegis_ring_push(aegis_event_ring_t *r, uint64_t t_ns, uint16_t code,
                                                   uint8_t sev, const char *fmt, ...) {
    aegis_event_t *e = &r->ev[r->total % AEGIS_EVENT_RING];
    e->t_ns = t_ns;
    e->code = code;
    e->severity = sev;
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(e->text, sizeof(e->text), fmt, ap);
    va_end(ap);
    r->total++;
    return e;
}

/* ---------------- command parsing ---------------- */
enum { AEGIS_CMD_INVALID = -1, AEGIS_CMD_RESPAWN = 1, AEGIS_CMD_RESET_COUNTERS = 2 };

/* Copies, trims whitespace/newlines and upper-cases into out (NUL-terminated). */
static inline size_t aegis_dev_normalize(const char *in, size_t n, char *out, size_t out_len) {
    size_t a = 0, b = n;
    while (a < b && isspace((unsigned char)in[a])) a++;
    while (b > a && (isspace((unsigned char)in[b - 1]) || in[b - 1] == '\0')) b--;
    size_t len = b - a;
    if (len >= out_len) {
        len = out_len - 1;
    }
    for (size_t i = 0; i < len; ++i) {
        out[i] = (char)toupper((unsigned char)in[a + i]);
    }
    out[len] = '\0';
    return len;
}

static inline int aegis_dev_parse_cmd(const char *in, size_t n) {
    char buf[32];
    aegis_dev_normalize(in, n, buf, sizeof(buf));
    if (strcmp(buf, "RESPAWN") == 0) {
        return AEGIS_CMD_RESPAWN;
    }
    if (strcmp(buf, "RESET_COUNTERS") == 0) {
        return AEGIS_CMD_RESET_COUNTERS;
    }
    return AEGIS_CMD_INVALID;
}

/* Returns 1 = latch, 0 = release, -1 = invalid. */
static inline int aegis_dev_parse_estop(const char *in, size_t n) {
    char buf[16];
    aegis_dev_normalize(in, n, buf, sizeof(buf));
    if (strcmp(buf, "1") == 0 || strcmp(buf, "STOP") == 0) {
        return 1;
    }
    if (strcmp(buf, "0") == 0 || strcmp(buf, "RESET") == 0) {
        return 0;
    }
    return -1;
}

static inline void aegis_dev_apply_estop(aegis_shared_state_t *shm, int latch) {
    AEGIS_STORE(shm->estop_latched, latch ? 1u : 0u);
}

static inline void aegis_dev_apply_cmd(aegis_shared_state_t *shm, int cmd) {
    if (cmd == AEGIS_CMD_RESPAWN) {
        AEGIS_INC(shm->cmd_respawn_seq);
    } else if (cmd == AEGIS_CMD_RESET_COUNTERS) {
        AEGIS_INC(shm->cmd_reset_seq);
    }
}

/* ---------------- audit monitor ---------------- */
typedef struct {
    int      init;
    uint32_t role;
    uint32_t state;
    uint32_t estop;
    uint32_t failovers;
    uint32_t clamp_events;
    uint32_t watchdog_events;
    uint32_t violations;
    uint32_t crc_rejects;
    int32_t  primary_pid;
    int      no_controller;
    uint64_t no_ctrl_ns;      /* heartbeat age that counts as lost; 0 = AEGIS_HANG_MS_DEFAULT */
} aegis_audit_prev_t;

#define AEGIS_AUDIT_MAX_NEW 8

/* Use the shadow's hang-fence threshold (same -T value) for NO ACTIVE CONTROLLER. */
static inline void aegis_audit_set_hang_ms(aegis_audit_prev_t *prev, unsigned hang_ms) {
    prev->no_ctrl_ns = (uint64_t)aegis_hang_ms_sane(hang_ms) * 1000000ULL;
}

static inline uint64_t aegis_audit_no_ctrl_ns(const aegis_audit_prev_t *prev) {
    return prev->no_ctrl_ns ? prev->no_ctrl_ns : (uint64_t)AEGIS_HANG_MS_DEFAULT * 1000000ULL;
}

/*
 * Compare the current snapshot with the previous one and push audit events.
 * Pointers to new events are returned in out[] so the caller can mirror them
 * to slog2. Returns the number of new events.
 */
static inline int aegis_audit_poll(const aegis_shared_state_t *shm, aegis_audit_prev_t *prev,
                                   aegis_event_ring_t *ring, uint64_t now,
                                   const aegis_event_t *out[AEGIS_AUDIT_MAX_NEW]) {
    aegis_snapshot_t s;
    int n = 0;
    if (!aegis_snapshot_read(shm, &s)) {
        return 0;
    }
    int32_t ppid = AEGIS_LOAD(shm->primary_pid);
    uint32_t estop = AEGIS_LOAD(shm->estop_latched);
    uint64_t hb = AEGIS_LOAD(shm->primary_hb_ns);
    uint64_t shb = AEGIS_LOAD(shm->shadow_hb_ns);
    /* Same rule as the shadow's fence: a heartbeat up to the hang threshold old is still alive. */
    const uint64_t lost_ns = aegis_audit_no_ctrl_ns(prev);
    int primary_ok = hb != 0 && (now <= hb || now - hb <= lost_ns);
    int shadow_ok = AEGIS_LOAD(shm->shadow_active) && shb != 0 && (now <= shb || now - shb <= lost_ns);
    int no_ctrl = (hb != 0) && !primary_ok && !shadow_ok;

    if (!prev->init) {
        prev->init = 1;
        prev->role = s.active_role;
        prev->state = s.state;
        prev->estop = estop;
        prev->failovers = s.failover_count;
        prev->clamp_events = s.clamp_events;
        prev->watchdog_events = s.watchdog_events;
        prev->violations = s.limit_violations;
        prev->crc_rejects = s.crc_rejects;
        prev->primary_pid = ppid;
        prev->no_controller = no_ctrl;
        return 0;
    }

#define AEGIS_AUDIT(code, sev, ...)                                                   \
    do {                                                                            \
        const aegis_event_t *e_ = aegis_ring_push(ring, now, (code), (sev), __VA_ARGS__); \
        if (n < AEGIS_AUDIT_MAX_NEW) out[n++] = e_;                                  \
    } while (0)

    if (s.failover_count > prev->failovers) {
        AEGIS_AUDIT(AEGIS_EV_FAILOVER, SLOG2_CRITICAL, "N+1 FAILOVER #%u: shadow pid %d took control, primary pid %d lost",
                    s.failover_count, (int)AEGIS_LOAD(shm->shadow_pid), (int)prev->primary_pid);
    }
    if (s.active_role != prev->role && s.active_role == AEGIS_ROLE_PRIMARY &&
        prev->role == AEGIS_ROLE_SHADOW) {
        AEGIS_AUDIT(AEGIS_EV_HANDOVER, SLOG2_NOTICE, "HANDOVER: clean safety_supervisor pid %d is PRIMARY again", (int)ppid);
    }
    if (ppid != prev->primary_pid && ppid > 0 && prev->primary_pid > 0) {
        AEGIS_AUDIT(AEGIS_EV_RESPAWN, SLOG2_NOTICE, "safety_supervisor respawned (pid %d -> %d)",
                    (int)prev->primary_pid, (int)ppid);
    }
    if (estop != prev->estop) {
        AEGIS_AUDIT(estop ? AEGIS_EV_ESTOP : AEGIS_EV_ESTOP_CLEAR, estop ? SLOG2_CRITICAL : SLOG2_NOTICE,
                    estop ? "ESTOP latched via /dev/aegis/estop" : "ESTOP released via /dev/aegis/estop");
    }
    if (s.watchdog_events > prev->watchdog_events) {
        AEGIS_AUDIT(AEGIS_EV_WATCHDOG, SLOG2_WARNING, "WATCHDOG #%u: AI policy stale > %u ms -> safe-stop damping",
                    s.watchdog_events, (unsigned)(AEGIS_WATCHDOG_NS / 1000000ULL));
    }
    if (s.clamp_events > prev->clamp_events) {
        AEGIS_AUDIT(AEGIS_EV_CBF_CLAMP, SLOG2_NOTICE, "CBF_CLAMPED episode #%u (%s): tau_ai=(%.1f,%.1f) -> tau_safe=(%.1f,%.1f) Nm",
                    s.clamp_events, aegis_role_name(s.active_role),
                    (double)s.tau_in[0], (double)s.tau_in[1],
                    (double)s.tau_safe[0], (double)s.tau_safe[1]);
    }
    if (s.limit_violations > prev->violations) {
        AEGIS_AUDIT(AEGIS_EV_LIMIT_VIOLATE, SLOG2_ERROR, "JOINT LIMIT VIOLATION count=%u", s.limit_violations);
    }
    if (s.crc_rejects > prev->crc_rejects && (prev->crc_rejects == 0 || s.crc_rejects / 100 != prev->crc_rejects / 100)) {
        AEGIS_AUDIT(AEGIS_EV_CRC_REJECT, SLOG2_WARNING, "CRC32/format rejects total=%u", s.crc_rejects);
    }
    if (no_ctrl && !prev->no_controller) {
        AEGIS_AUDIT(AEGIS_EV_NO_CONTROLLER, SLOG2_CRITICAL, "NO ACTIVE CONTROLLER: primary heartbeat lost and shadow not active");
    }
#undef AEGIS_AUDIT

    prev->role = s.active_role;
    prev->state = s.state;
    prev->estop = estop;
    prev->failovers = s.failover_count;
    prev->clamp_events = s.clamp_events;
    prev->watchdog_events = s.watchdog_events;
    prev->violations = s.limit_violations;
    prev->crc_rejects = s.crc_rejects;
    prev->primary_pid = ppid;
    prev->no_controller = no_ctrl;
    return n;
}

/* ---------------- status rendering ---------------- */
static inline float aegis_margin_pct(const aegis_cbf_params_t *p, float h, unsigned i) {
    float half = 0.5f * (p->q_max[i] - p->q_min[i]) - p->delta;
    float pct = 100.0f * h / half;
    return aegis_clampf(pct, 0.0f, 100.0f);
}

/* JSON-escape src into dst (bounded). */
static inline void aegis_json_escape(const char *src, char *dst, size_t len) {
    size_t o = 0;
    for (size_t i = 0; src[i] && o + 2 < len; ++i) {
        char ch = src[i];
        if (ch == '"' || ch == '\\') {
            dst[o++] = '\\';
            dst[o++] = ch;
        } else if ((unsigned char)ch < 0x20) {
            dst[o++] = ' ';
        } else {
            dst[o++] = ch;
        }
    }
    dst[o] = '\0';
}

#define AEGIS_APPEND(buf, len, off, ...)                                                \
    do {                                                                               \
        if ((off) < (len)) {                                                           \
            int w_ = snprintf((buf) + (off), (len) - (off), __VA_ARGS__);              \
            if (w_ > 0) (off) += (size_t)w_;                                           \
        }                                                                              \
    } while (0)

static inline size_t aegis_dev_status_json(const aegis_shared_state_t *shm, const aegis_event_ring_t *ring,
                                           const char *platform, uint64_t now, char *buf, size_t len) {
    const aegis_cbf_params_t *p = &AEGIS_CBF_DEFAULT;
    aegis_snapshot_t s;
    size_t off = 0;
    if (!aegis_snapshot_read(shm, &s)) {
        AEGIS_APPEND(buf, len, off, "{\"error\":\"snapshot_busy\"}\n");
        return off < len ? off : len - 1;
    }
    int32_t ppid = AEGIS_LOAD(shm->primary_pid);
    int32_t spid = AEGIS_LOAD(shm->shadow_pid);
    uint64_t hb = AEGIS_LOAD(shm->primary_hb_ns);
    /* Functional fact only (fresh within the 5 ms failover threshold), not a timing figure. */
    int hb_fresh = hb != 0 && (now <= hb || now - hb <= 5000000ULL);

    AEGIS_APPEND(buf, len, off,
                 "{\"platform\":\"%s\",\"state\":\"%s\",\"state_code\":%u,\"active_role\":\"%s\","
                 "\"ticks\":%llu,\"last_seq\":%llu,\"estop\":%u,",
                 platform, aegis_state_name(s.state), s.state, aegis_role_name(s.active_role),
                 (unsigned long long)s.tick_count, (unsigned long long)s.last_seq,
                 (unsigned)AEGIS_LOAD(shm->estop_latched));
    AEGIS_APPEND(buf, len, off,
                 "\"q\":[%.4f,%.4f],\"dq\":[%.4f,%.4f],\"tau_ai\":[%.3f,%.3f],\"tau_safe\":[%.3f,%.3f],"
                 "\"cbf_margin\":[%.4f,%.4f],\"margin_pct\":[%.1f,%.1f],\"clamp_mask\":%u,",
                 (double)s.q[0], (double)s.q[1], (double)s.dq[0], (double)s.dq[1],
                 (double)s.tau_ai[0], (double)s.tau_ai[1], (double)s.tau_safe[0], (double)s.tau_safe[1],
                 (double)s.cbf_margin[0], (double)s.cbf_margin[1],
                 (double)aegis_margin_pct(p, s.cbf_margin[0], 0), (double)aegis_margin_pct(p, s.cbf_margin[1], 1),
                 s.clamp_mask);
    AEGIS_APPEND(buf, len, off,
                 "\"clamp_events\":%u,\"clamp_ticks\":%u,\"watchdog_events\":%u,\"estop_events\":%u,"
                 "\"failover_count\":%u,\"crc_rejects\":%u,\"limit_violations\":%u,",
                 s.clamp_events, s.clamp_ticks, s.watchdog_events, s.estop_events,
                 s.failover_count, s.crc_rejects, s.limit_violations);
    AEGIS_APPEND(buf, len, off,
                 "\"primary_pid\":%d,\"primary_alive\":%s,\"primary_heartbeat_fresh\":%s,"
                 "\"shadow_pid\":%d,\"shadow_alive\":%s,\"shadow_active\":%s,"
                 "\"lockstep_checks\":%llu,\"lockstep_mismatch\":%llu,\"respawn_count\":%u,",
                 (int)ppid, aegis_pid_alive(ppid) ? "true" : "false", hb_fresh ? "true" : "false",
                 (int)spid, aegis_pid_alive(spid) ? "true" : "false",
                 AEGIS_LOAD(shm->shadow_active) ? "true" : "false",
                 (unsigned long long)AEGIS_LOAD(shm->lockstep_checks),
                 (unsigned long long)AEGIS_LOAD(shm->lockstep_mismatch),
                 (unsigned)AEGIS_LOAD(shm->respawn_count));

    AEGIS_APPEND(buf, len, off, "\"events\":[");
    uint32_t total = ring ? ring->total : 0;
    uint32_t count = total < AEGIS_STATUS_EVENTS ? total : AEGIS_STATUS_EVENTS;
    for (uint32_t k = 0; k < count; ++k) {
        const aegis_event_t *e = &ring->ev[(total - count + k) % AEGIS_EVENT_RING];
        char esc[AEGIS_EVENT_TEXT * 2];
        aegis_json_escape(e->text, esc, sizeof(esc));
        AEGIS_APPEND(buf, len, off, "%s{\"id\":%u,\"t_ms\":%llu,\"code\":%u,\"sev\":\"%s\",\"msg\":\"%s\"}",
                     k ? "," : "", (unsigned)(total - count + k + 1),
                     (unsigned long long)(e->t_ns / 1000000ULL), (unsigned)e->code,
                     aegis_sev_name(e->severity), esc);
    }
    AEGIS_APPEND(buf, len, off, "]}\n");
    if (off >= len) {
        /* Truncated: never emit broken JSON. */
        off = 0;
        AEGIS_APPEND(buf, len, off, "{\"error\":\"status_truncated\"}\n");
    }
    return off;
}

#endif /* AEGIS_DEV_H */
