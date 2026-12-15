/*
 * AEGIS-QNX shared 1 kHz control step (primary AND shadow).
 *
 * One tick = drain UDP -> validate magic/version/CRC32 -> dead-man watchdog
 *          -> shared CBF law (cbf_filter.h) -> seqlock snapshot -> reply.
 *
 * Real-time rules for everything in aegis_ctrl_step():
 *   - no malloc/free, no stdio, no blocking calls (socket is O_NONBLOCK)
 *   - bounded loops only (packet drain is capped at AEGIS_CTRL_MAX_DRAIN)
 *   - slog2f() only on state *transitions* (rate-limited), never per tick
 */
#ifndef AEGIS_CTRL_H
#define AEGIS_CTRL_H

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#include "aegis_os.h"
#include "aegis_rt.h"
#include "aegis_shm.h"
#include "aegis_events.h"
#include "cbf_filter.h"
#include "protocol.h"

#define AEGIS_CTRL_MAX_DRAIN      16
#define AEGIS_CLAMP_EPISODE_NS    50000000ULL    /* clamps closer than 50 ms = one episode */
#define AEGIS_CRC_LOG_EVERY       1000u


typedef struct {
    const aegis_cbf_params_t *params;
    aegis_shared_state_t     *shm;
    slog2_buffer_t            log;
    uint32_t                  role;           /* AEGIS_ROLE_PRIMARY / AEGIS_ROLE_SHADOW */
    uint32_t                  base_state;     /* NOMINAL (primary) or FAILOVER (shadow) */
    int                       sock;           /* -1 when not bound to :5555             */
    aegis_snapshot_t          snap;           /* local working copy, published each tick */
    aegis_plant_packet_t      latest;
    struct sockaddr_in        peer;
    socklen_t                 peer_len;
    int                       has_peer;
    uint64_t                  last_rx_ns;
    uint64_t                  last_policy_ns;
    uint64_t                  last_clamp_ns;
    uint32_t                  prev_state;
    uint32_t                  seen_reset_seq;
    uint32_t                  violation_logged;
} aegis_ctrl_t;

static inline void aegis_ctrl_init(aegis_ctrl_t *c, aegis_shared_state_t *shm, slog2_buffer_t log,
                                   uint32_t role) {
    memset(c, 0, sizeof(*c));
    c->params = &AEGIS_CBF_DEFAULT;
    c->shm = shm;
    c->log = log;
    c->role = role;
    c->base_state = (role == AEGIS_ROLE_SHADOW) ? AEGIS_STATE_FAILOVER : AEGIS_STATE_NOMINAL;
    c->sock = -1;
    c->seen_reset_seq = AEGIS_LOAD(shm->cmd_reset_seq);
}

/* Control port: AEGIS_UDP_CTRL_PORT, overridable via $AEGIS_UDP_PORT (cold path only;
 * lets the Linux mock target coexist with a QEMU guest that forwards host :5555). */
static inline uint16_t aegis_ctrl_port(void) {
    const char *e = getenv("AEGIS_UDP_PORT");
    long v = e ? strtol(e, NULL, 10) : 0;
    return (v > 0 && v < 65536) ? (uint16_t)v : (uint16_t)AEGIS_UDP_CTRL_PORT;
}

/*
 * Per-process copy of the safety law parameters (cold path). Only the latency budget is
 * runtime-configurable (-L ms); primary and shadow must use the same value, otherwise the
 * shadow's lockstep cross-check reports mismatches.
 */
static aegis_cbf_params_t aegis_params_runtime;

static inline const aegis_cbf_params_t *aegis_params_with_latency_ms(unsigned latency_ms) {
    aegis_params_runtime = AEGIS_CBF_DEFAULT;
    if (latency_ms > 0u) {
        aegis_params_runtime.latency = (float)latency_ms / 1000.0f;
    }
    return &aegis_params_runtime;
}

/* Cold path: open + bind the UDP control port. Returns 0 on success. */
static inline int aegis_ctrl_bind(aegis_ctrl_t *c) {
    if (c->sock >= 0) {
        return 0;
    }
    int s = socket(AF_INET, SOCK_DGRAM, 0);
    if (s < 0) {
        return -1;
    }
    /*
     * Deliberately NO SO_REUSEADDR: UDP :5555 is the exclusive "right to drive"
     * lock. The kernel lets a controller bind only once the previous owner's
     * socket is really gone (process dead or port released in a handover), so a
     * late or fenced controller can never transmit alongside the new owner.
     */
    int fl = fcntl(s, F_GETFL, 0);
    (void)fcntl(s, F_SETFL, (fl < 0 ? 0 : fl) | O_NONBLOCK);
    /* Never leak the port into a posix_spawn()ed primary (it would hold :5555 forever). */
    (void)fcntl(s, F_SETFD, FD_CLOEXEC);
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons(aegis_ctrl_port());
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    if (bind(s, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        int e = errno;
        close(s);
        errno = e;
        return -1;
    }
    c->sock = s;
    return 0;
}

static inline void aegis_ctrl_release(aegis_ctrl_t *c) {
    if (c->sock >= 0) {
        close(c->sock);
        c->sock = -1;
    }
}

/* Take over the published state (counters, last plant state, peer) -- zero-bump handoff. */
static inline void aegis_ctrl_adopt(aegis_ctrl_t *c, const aegis_snapshot_t *s, uint64_t now) {
    c->snap = *s;
    c->snap.active_role = c->role;
    for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i) {
        c->latest.q[i] = s->q[i];
        c->latest.dq[i] = s->dq[i];
        c->latest.tau_ai[i] = s->tau_ai[i];
    }
    c->latest.seq = s->last_seq;
    c->has_peer = s->has_peer != 0;
    if (c->has_peer) {
        memset(&c->peer, 0, sizeof(c->peer));
        c->peer.sin_family = AF_INET;
        c->peer.sin_addr.s_addr = s->peer_ip;
        c->peer.sin_port = s->peer_port;
        c->peer_len = sizeof(c->peer);
    }
    c->last_rx_ns = now;
    /* A frozen policy stays frozen across failover: inherit staleness. */
    c->last_policy_ns = (s->state == AEGIS_STATE_WATCHDOG) ? 0 : now;
    c->prev_state = s->state;
    c->seen_reset_seq = AEGIS_LOAD(c->shm->cmd_reset_seq);
}

static inline int aegis_ctrl_validate(const aegis_plant_packet_t *rx) {
    if (rx->magic != AEGIS_MAGIC || rx->version != AEGIS_PROTO_VERSION) {
        return 0;
    }
    return aegis_crc32(rx, offsetof(aegis_plant_packet_t, crc32)) == rx->crc32;
}

/* Drain the socket (bounded). Returns 1 if at least one valid packet arrived. */
static inline int aegis_ctrl_drain(aegis_ctrl_t *c, uint64_t now) {
    int got = 0;
    for (int k = 0; k < AEGIS_CTRL_MAX_DRAIN && c->sock >= 0; ++k) {
        aegis_plant_packet_t rx;
        struct sockaddr_in from;
        socklen_t from_len = sizeof(from);
        ssize_t n = recvfrom(c->sock, &rx, sizeof(rx), 0, (struct sockaddr *)&from, &from_len);
        if (n < 0) {
            break;                                  /* EWOULDBLOCK: drained */
        }
        if (n != (ssize_t)sizeof(rx) || !aegis_ctrl_validate(&rx)) {
            c->snap.crc_rejects++;
            if (c->snap.crc_rejects == 1u || (c->snap.crc_rejects % AEGIS_CRC_LOG_EVERY) == 0u) {
                slog2f(c->log, AEGIS_EV_CRC_REJECT, SLOG2_WARNING,
                       "REJECT plant packet (len=%d, bad magic/version/CRC32) total=%u",
                       (int)n, c->snap.crc_rejects);
            }
            continue;
        }
        c->latest = rx;
        c->peer = from;
        c->peer_len = from_len;
        c->has_peer = 1;
        c->last_rx_ns = now;
        if (rx.flags & AEGIS_FLAG_POLICY_VALID) {
            c->last_policy_ns = now;
        }
        got = 1;
    }
    return got;
}

static inline void aegis_ctrl_reply(aegis_ctrl_t *c) {
    if (c->sock < 0 || !c->has_peer) {
        return;
    }
    aegis_cmd_packet_t tx;
    memset(&tx, 0, sizeof(tx));
    tx.magic = AEGIS_MAGIC;
    tx.version = AEGIS_PROTO_VERSION;
    tx.state = (uint16_t)c->snap.state;
    tx.seq = c->latest.seq;
    tx.qnx_tick_count = c->snap.tick_count;
    for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i) {
        tx.tau_safe[i] = c->snap.tau_safe[i];
        tx.cbf_margin[i] = c->snap.cbf_margin[i];
    }
    tx.active_role = c->role;
    tx.clamp_events = c->snap.clamp_events;
    tx.failover_count = c->snap.failover_count;
    tx.crc32 = aegis_crc32(&tx, offsetof(aegis_cmd_packet_t, crc32));
    (void)sendto(c->sock, &tx, sizeof(tx), 0, (const struct sockaddr *)&c->peer, c->peer_len);
}

/* One deterministic control tick. Zero allocation. */
static inline void aegis_ctrl_step(aegis_ctrl_t *c, uint64_t now) {
    const aegis_cbf_params_t *p = c->params;
    aegis_snapshot_t *s = &c->snap;
    int got_new = aegis_ctrl_drain(c, now);

    uint32_t rs = AEGIS_LOAD(c->shm->cmd_reset_seq);
    if (rs != c->seen_reset_seq) {
        c->seen_reset_seq = rs;
        s->clamp_events = s->clamp_ticks = s->watchdog_events = 0;
        s->estop_events = s->failover_count = s->crc_rejects = s->limit_violations = 0;
        c->violation_logged = 0;
        slog2f(c->log, AEGIS_EV_COUNTERS_RESET, SLOG2_NOTICE,
               "RESET_COUNTERS applied by %s", aegis_role_name(c->role));
    }

    s->tick_count++;
    s->t_ns = now;
    s->active_role = c->role;

    if (!c->has_peer) {
        /* No plant yet: nothing is driven. A latched ESTOP is still reported as ESTOP, so an operator (and
         * verify_e2e RESMGR1-03) sees the latch take effect before the first plant packet (integrator fix). */
        s->state = AEGIS_LOAD(c->shm->estop_latched) ? AEGIS_STATE_ESTOP : AEGIS_STATE_INIT;
        aegis_snapshot_publish(c->shm, s);
        return;
    }

    /* Packed wire fields -> aligned locals (no unaligned pointers into the packet). */
    float q[AEGIS_NUM_JOINTS], dq[AEGIS_NUM_JOINTS], tau_ai[AEGIS_NUM_JOINTS];
    for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i) {
        q[i] = c->latest.q[i];
        dq[i] = c->latest.dq[i];
        tau_ai[i] = c->latest.tau_ai[i];
    }
    uint32_t state;
    uint32_t mask;

    if (AEGIS_LOAD(c->shm->estop_latched)) {
        state = AEGIS_STATE_ESTOP;
        mask = aegis_cbf_safe_stop(p, q, dq, s->tau_in, s->tau_safe, s->cbf_margin);
    } else if (now - c->last_policy_ns > AEGIS_WATCHDOG_NS) {
        state = AEGIS_STATE_WATCHDOG;
        mask = aegis_cbf_safe_stop(p, q, dq, s->tau_in, s->tau_safe, s->cbf_margin);
    } else {
        for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i) {
            s->tau_in[i] = tau_ai[i];
        }
        mask = aegis_cbf_filter(p, q, dq, s->tau_in, s->tau_safe, s->cbf_margin);
        if (c->base_state == AEGIS_STATE_FAILOVER) {
            state = AEGIS_STATE_FAILOVER;
        } else {
            state = mask ? AEGIS_STATE_CBF_CLAMPED : AEGIS_STATE_NOMINAL;
        }
    }

    /* ---- event accounting (transition-only logging) ---- */
    if (mask && (state == AEGIS_STATE_CBF_CLAMPED || state == AEGIS_STATE_FAILOVER)) {
        s->clamp_ticks++;
        if (c->last_clamp_ns == 0 || now - c->last_clamp_ns > AEGIS_CLAMP_EPISODE_NS) {
            s->clamp_events++;
            slog2f(c->log, AEGIS_EV_CBF_CLAMP, SLOG2_NOTICE,
                   "CBF_CLAMP #%u by %s mask=0x%02x tau_ai=(%.1f,%.1f) -> tau_safe=(%.1f,%.1f)",
                   s->clamp_events, aegis_role_name(c->role), (unsigned)mask,
                   (double)s->tau_in[0], (double)s->tau_in[1],
                   (double)s->tau_safe[0], (double)s->tau_safe[1]);
        }
        c->last_clamp_ns = now;
    }
    if (state == AEGIS_STATE_WATCHDOG && c->prev_state != AEGIS_STATE_WATCHDOG) {
        s->watchdog_events++;
        slog2f(c->log, AEGIS_EV_WATCHDOG, SLOG2_WARNING,
               "WATCHDOG #%u: AI policy stale > %u ms, safe-stop damping engaged",
               s->watchdog_events, (unsigned)(AEGIS_WATCHDOG_NS / 1000000ULL));
    } else if (state != AEGIS_STATE_WATCHDOG && c->prev_state == AEGIS_STATE_WATCHDOG) {
        slog2f(c->log, AEGIS_EV_WATCHDOG_CLEAR, SLOG2_NOTICE, "WATCHDOG cleared: policy fresh again");
    }
    if (state == AEGIS_STATE_ESTOP && c->prev_state != AEGIS_STATE_ESTOP) {
        s->estop_events++;
        slog2f(c->log, AEGIS_EV_ESTOP, SLOG2_CRITICAL, "ESTOP latched: safe-stop damping by %s",
               aegis_role_name(c->role));
    } else if (state != AEGIS_STATE_ESTOP && c->prev_state == AEGIS_STATE_ESTOP) {
        slog2f(c->log, AEGIS_EV_ESTOP_CLEAR, SLOG2_NOTICE, "ESTOP released");
    }
    if (got_new) {
        for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i) {
            if (q[i] < p->q_min[i] || q[i] > p->q_max[i]) {
                s->limit_violations++;
                if (!c->violation_logged) {
                    c->violation_logged = 1;
                    slog2f(c->log, AEGIS_EV_LIMIT_VIOLATE, SLOG2_ERROR,
                           "JOINT LIMIT VIOLATION j%u q=%.3f", i, (double)q[i]);
                }
                break;
            }
        }
    }
    c->prev_state = state;

    /* ---- seqlock snapshot for resmgr + shadow ---- */
    s->state = state;
    s->clamp_mask = mask;
    s->last_seq = c->latest.seq;
    for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i) {
        s->q[i] = q[i];
        s->dq[i] = dq[i];
        s->tau_ai[i] = tau_ai[i];
    }
    s->has_peer = 1;
    s->peer_ip = c->peer.sin_addr.s_addr;
    s->peer_port = c->peer.sin_port;
    aegis_snapshot_publish(c->shm, s);

    if (got_new) {
        aegis_ctrl_reply(c);
    }
}

#endif /* AEGIS_CTRL_H */
