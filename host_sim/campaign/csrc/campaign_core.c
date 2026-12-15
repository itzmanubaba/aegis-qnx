/*
 * campaign_core.c -- in-process harness around the SHIPPED v1 control step.
 *
 * This file adds no safety logic. It #includes the unmodified controller headers
 * (qnx_target/src/aegis_ctrl.h -> cbf_filter.h) and drives aegis_ctrl_step() with the
 * socket closed (sock = -1). The harness plays the part of aegis_ctrl_drain(): it
 * copies one accepted plant packet into the controller exactly as drain() does
 * (latest, has_peer, last_rx_ns, last_policy_ns if POLICY_VALID). Everything after
 * that -- ESTOP / dead-man watchdog / CBF filter / safe stop / episode counters /
 * slog2 lines -- is the real controller code compiled for Linux with the test-only
 * QNX API shim. Used by the Monte Carlo campaign (host_sim/campaign) only.
 */
#include "aegis_ctrl.h"

#include <stdlib.h>

typedef struct {
    aegis_shared_state_t shm;       /* private memory, never shm_open()ed */
    aegis_ctrl_t         c;
    aegis_cbf_params_t   params;
    aegis_shim_slog2_t   log;
    int                  fed;       /* a packet was fed since the last step */
} cc_ctx_t;

typedef struct {
    uint32_t state;
    uint32_t mask;
    uint32_t replied;              /* aegis_ctrl_step would have sent a SAFE reply */
    float    tau_in[AEGIS_NUM_JOINTS];
    float    tau_safe[AEGIS_NUM_JOINTS];
    float    margin[AEGIS_NUM_JOINTS];
    uint32_t clamp_events, clamp_ticks, watchdog_events, estop_events, limit_violations;
    uint64_t tick_count;
    uint64_t seq;
} cc_out_t;

size_t cc_ctx_size(void) { return sizeof(cc_ctx_t); }
size_t cc_out_size(void) { return sizeof(cc_out_t); }
unsigned cc_num_joints(void) { return AEGIS_NUM_JOINTS; }
uint64_t cc_watchdog_ns(void) { return AEGIS_WATCHDOG_NS; }

/* role: 1 primary, 2 shadow. latency_s <= 0 keeps the compiled default. log_path may be NULL. */
cc_ctx_t *cc_new(uint32_t role, float latency_s, const char *log_path) {
    cc_ctx_t *x = (cc_ctx_t *)calloc(1, sizeof(cc_ctx_t));
    if (!x) {
        return NULL;
    }
    x->log.fd = -1;
    snprintf(x->log.set_name, sizeof(x->log.set_name), "%s",
             role == AEGIS_ROLE_SHADOW ? "aegis_shadow" : "aegis_primary");
    snprintf(x->log.buf_name, sizeof(x->log.buf_name), "ctrl");
    if (log_path && *log_path) {
        x->log.fd = open(log_path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0600);
    }
    x->shm.magic = AEGIS_SHM_MAGIC;
    x->shm.layout = AEGIS_SHM_LAYOUT;
    aegis_ctrl_init(&x->c, &x->shm, &x->log, role);
    x->params = AEGIS_CBF_DEFAULT;
    if (latency_s > 0.0f) {
        x->params.latency = latency_s;
    }
    x->c.params = &x->params;
    return x;
}

void cc_free(cc_ctx_t *x) {
    if (x) {
        if (x->log.fd >= 0) {
            close(x->log.fd);
        }
        free(x);
    }
}

int cc_feasible(const cc_ctx_t *x) { return aegis_cbf_feasible(&x->params); }

/* Bytes the controller has written to its slog2 file so far (0 when not logging). */
long cc_log_bytes(const cc_ctx_t *x) {
    return x->log.fd >= 0 ? (long)lseek(x->log.fd, 0, SEEK_CUR) : 0L;
}

void cc_set_estop(cc_ctx_t *x, int on) { AEGIS_STORE(x->shm.estop_latched, on ? 1u : 0u); }

/* Emulates one valid datagram accepted by aegis_ctrl_drain() at time now_ns. */
void cc_feed(cc_ctx_t *x, uint64_t seq, const float *q, const float *dq, const float *tau_ai,
             int policy_valid, uint64_t now_ns) {
    aegis_ctrl_t *c = &x->c;
    memset(&c->latest, 0, sizeof(c->latest));
    c->latest.magic = AEGIS_MAGIC;
    c->latest.version = AEGIS_PROTO_VERSION;
    c->latest.flags = (uint16_t)(policy_valid ? AEGIS_FLAG_POLICY_VALID : 0u);
    c->latest.seq = seq;
    for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i) {
        c->latest.q[i] = q[i];
        c->latest.dq[i] = dq[i];
        c->latest.tau_ai[i] = tau_ai[i];
    }
    c->has_peer = 1;
    c->last_rx_ns = now_ns;
    if (policy_valid) {
        c->last_policy_ns = now_ns;
    }
    x->fed = 1;
}

/* One controller tick (the real aegis_ctrl_step with a closed socket). */
void cc_step(cc_ctx_t *x, uint64_t now_ns, cc_out_t *o) {
    aegis_ctrl_t *c = &x->c;
    int fed = x->fed;
    x->fed = 0;
    aegis_ctrl_step(c, now_ns);
    /* drain() returned 0 because the socket is closed, so step() skipped its got_new-only
     * work: the target-side joint-limit counter and the reply. Mirror both, unchanged. */
    if (fed && c->has_peer) {
        const aegis_cbf_params_t *p = c->params;
        for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i) {
            float qi = c->latest.q[i];
            if (qi < p->q_min[i] || qi > p->q_max[i]) {
                c->snap.limit_violations++;
                break;
            }
        }
    }
    const aegis_snapshot_t *s = &c->snap;
    o->state = s->state;
    o->mask = s->clamp_mask;
    o->replied = (uint32_t)(fed && c->has_peer);
    for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i) {
        o->tau_in[i] = s->tau_in[i];
        o->tau_safe[i] = s->tau_safe[i];
        o->margin[i] = s->cbf_margin[i];
    }
    o->clamp_events = s->clamp_events;
    o->clamp_ticks = s->clamp_ticks;
    o->watchdog_events = s->watchdog_events;
    o->estop_events = s->estop_events;
    o->limit_violations = s->limit_violations;
    o->tick_count = s->tick_count;
    o->seq = s->last_seq;
}
