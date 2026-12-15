/*
 * libaegis_core.so: the exact QNX shield / wire code for host tools (proto-py ctypes wrapper, training with the
 * shield in the loop, closed-loop MuJoCo tests). Same headers as the controllers, no re-implementation.
 *
 * Exported C ABI (all little-endian, natural alignment, layouts below are fixed for schema 2):
 *   void  *aegis_filter_new(int robot_id);                         robot_id 1 planar2, 2 gen3; L=8 ms, W=25 ms
 *   void  *aegis_filter_new_ex(int robot_id, unsigned latency_ms, unsigned watchdog_ms, int lie_ff);
 *   void   aegis_filter_free(void *h);
 *   int    aegis_filter_set_payload(void *h, double kg);           declared payload (PAYLOAD command)
 *   int    aegis_filter_step(void *h, const aegis_core_state_t *s, const aegis_core_policy_t *p,
 *                            aegis_core_out_t *out);               p may be NULL (no new record this tick)
 *   int    aegis_v2_seal(unsigned type, const uint8_t key[32], void *buf, size_t len);
 *   int    aegis_v2_open(unsigned type, const uint8_t key[32], const void *buf, size_t len, void *out);
 *                                                                 returns -1 (OK) or the reject code; out gets
 *                                                                 the verified frame (len bytes) on success
 *   size_t aegis_status_render(void *h, char *buf, size_t cap);    aegis.status.v2 JSON of the filter's last step
 *   size_t aegis_core_sizeof(int which);                           0 state, 1 policy, 2 out (ABI check)
 *   const char *aegis_core_state_name(unsigned code), *aegis_core_reason_name(unsigned bit),
 *              *aegis_core_reject_name(int code);
 *   void   aegis_core_params_hash(void *h, char out[17]);
 */
#include <stdlib.h>

#define aegis_v2_seal       aegis_v2_seal_impl
#define aegis_status_render aegis_status_render_impl
#include "aegis_status2.h"
#undef aegis_v2_seal
#undef aegis_status_render

#include "robot_gen3.h"
#include "robot_planar2.h"

#define API __attribute__((visibility("default")))

typedef struct {
    uint64_t      t_ns;          /* monotonic time of this tick (ns); must increase */
    uint32_t      n;             /* must equal the robot's n */
    uint32_t      sensor_ok;     /* AEGIS_V2_SENSOR_* bits */
    double        q[8];
    double        dq[8];
    float         ft_force[3];
    float         skin_n[3];
    uint32_t      n_h;
    uint32_t      estop;         /* 1 = ESTOP latched */
    aegis_hs_in_t h[16];
} aegis_core_state_t;

typedef struct {
    uint64_t policy_session;
    uint64_t policy_seq;         /* a different (session, seq) than last time = new record */
    uint32_t rflags;             /* AEGIS_V2_RF_* */
    uint32_t pad;
    double   tau_ai[8];
} aegis_core_policy_t;

typedef aegis_shield_out_t aegis_core_out_t;

typedef struct {
    const aegis_robot_t *rb;
    aegis_shield_cfg_t   cfg;
    aegis_dyn_t          dyn;
    aegis_shield_t       sh;
    double               payload;
    int                  pol_have;
    uint64_t             pol_session, pol_seq, pol_t;
    uint16_t             rflags;
    double               tau_ai[8];
    aegis_snap2_t        snap;
    uint64_t             ticks;
} filter_t;

API size_t aegis_core_sizeof(int which) {
    return which == 0 ? sizeof(aegis_core_state_t) : which == 1 ? sizeof(aegis_core_policy_t)
                                                                : which == 2 ? sizeof(aegis_core_out_t) : 0;
}

API void *aegis_filter_new_ex(int robot_id, unsigned latency_ms, unsigned watchdog_ms, int lie_ff) {
    const aegis_robot_t *rb = robot_id == 2 ? &aegis_robot_gen3 : robot_id == 1 ? &aegis_robot_planar2 : NULL;
    if (!rb || latency_ms < AEGIS_P2_LATENCY_MS_MIN || latency_ms > AEGIS_P2_LATENCY_MS_MAX ||
        watchdog_ms < AEGIS_P2_WATCHDOG_MS_MIN || watchdog_ms > AEGIS_P2_WATCHDOG_MS_MAX)
        return NULL;
    filter_t *f = (filter_t *)calloc(1, sizeof(*f));
    if (!f) return NULL;
    f->rb = rb;
    aegis_shield_cfg_default(&f->cfg, latency_ms, watchdog_ms);
    f->cfg.lie_ff = lie_ff ? 1 : 0;
    aegis_dyn_init(&f->dyn, rb, 0.0);
    aegis_shield_init(&f->sh, rb);
    return f;
}

API void *aegis_filter_new(int robot_id) {
    return aegis_filter_new_ex(robot_id, AEGIS_P2_LATENCY_MS_DEFAULT, AEGIS_P2_WATCHDOG_MS_DEFAULT, AEGIS_P2_LIE_FF);
}

API void aegis_filter_free(void *h) { free(h); }

API int aegis_filter_set_payload(void *h, double kg) {
    filter_t *f = (filter_t *)h;
    if (!f || !(kg >= 0.0 && kg <= 2.0)) return -1;
    f->payload = kg;
    aegis_dyn_init(&f->dyn, f->rb, kg);
    return 0;
}

API int aegis_filter_step(void *h, const aegis_core_state_t *s, const aegis_core_policy_t *p, aegis_core_out_t *out) {
    filter_t *f = (filter_t *)h;
    if (!f || !s || !out || (int)s->n != f->rb->n) return -1;
    aegis_shield_in_t in;
    memset(&in, 0, sizeof(in));
    in.t_ns = s->t_ns;
    in.have_state = 1;
    in.state_new = 1;
    in.estop_latched = (uint8_t)(s->estop != 0);
    memcpy(in.q, s->q, sizeof(in.q));
    memcpy(in.dq, s->dq, sizeof(in.dq));
    in.sensor_ok = s->sensor_ok;
    memcpy(in.ft_force, s->ft_force, sizeof(in.ft_force));
    memcpy(in.skin_n, s->skin_n, sizeof(in.skin_n));
    in.n_h = s->n_h > 16 ? 16 : s->n_h;
    memcpy(in.h, s->h, sizeof(in.h));
    if (p && (!f->pol_have || p->policy_session != f->pol_session || p->policy_seq != f->pol_seq)) {
        in.pol_new = 1;
        in.pol_session_new = f->pol_have && p->policy_session != f->pol_session;
        f->pol_have = 1;
        f->pol_session = p->policy_session;
        f->pol_seq = p->policy_seq;
        f->pol_t = s->t_ns;
        f->rflags = (uint16_t)p->rflags;
        int fin = 1;
        for (int j = 0; j < f->rb->n; ++j) fin &= isfinite(p->tau_ai[j]) != 0;
        in.pol_nonfinite = (uint8_t)!fin;
        for (int j = 0; j < 8; ++j) f->tau_ai[j] = (j < f->rb->n && fin) ? p->tau_ai[j] : 0.0;
    }
    in.pol_have = (uint8_t)f->pol_have;
    in.pol_rflags = f->rflags;
    in.pol_new_t_ns = f->pol_t;
    memcpy(in.tau_ai, f->tau_ai, sizeof(in.tau_ai));
    in.payload_kg = f->payload;
    const aegis_shield_t pre = f->sh;
    aegis_shield_step(&f->sh, &f->cfg, &f->dyn, &in, out);
    /* keep a snapshot for status rendering */
    aegis_snap2_t *sn = &f->snap;
    memset(sn, 0, sizeof(*sn));
    sn->t_ns = s->t_ns;
    sn->tick = ++f->ticks;
    sn->robot_id = f->rb->robot_id;
    sn->n = (uint8_t)f->rb->n;
    sn->role = AEGIS_V2_ROLE_NONE;
    sn->shield_pre = pre;
    sn->shield_post = f->sh;
    sn->in = in;
    sn->out = *out;
    sn->rx.pol_have = (uint8_t)f->pol_have;
    sn->rx.pol_session = f->pol_session;
    sn->rx.pol_seq = f->pol_seq;
    sn->rx.pol_new_ns = f->pol_t;
    sn->rx.pol_rflags = f->rflags;
    sn->rx.have_state = 1;
    sn->rx.last_valid_ns = s->t_ns;
    sn->payload_kg = f->payload;
    aegis_params_fill(&sn->params, f->rb, &f->cfg, f->payload);
    aegis_params_hash(&sn->params, sn->params_hash);
    return 0;
}

API int aegis_v2_seal(unsigned type, const uint8_t key[32], void *buf, size_t len) {
    return aegis_v2_seal_impl(type, key, buf, len);
}

API int aegis_v2_open(unsigned type, const uint8_t key[32], const void *buf, size_t len, void *out) {
    const int rc = aegis_v2_check(type, key, buf, len, 0, 0);
    if (rc == AEGIS_REJ_OK && out) memcpy(out, buf, len);
    return rc;
}

API size_t aegis_status_render(void *h, char *buf, size_t cap) {
    filter_t *f = (filter_t *)h;
    if (!f || !buf || cap < 64) return 0;
    aegis_status_ctx_t cx = { "libcore", "0000000000000000", f->snap.t_ns };
    if (!f->ticks) return aegis_status_error(buf, cap, "no_snapshot", 0);
    return aegis_status_render_snap(buf, cap, &cx, NULL, &f->snap);
}

API void aegis_core_params_hash(void *h, char out[17]) {
    filter_t *f = (filter_t *)h;
    aegis_params_block_t pb;
    aegis_params_fill(&pb, f->rb, &f->cfg, f->payload);
    aegis_params_hash(&pb, out);
}

API const char *aegis_core_state_name(unsigned code) { return aegis_v2_state_name(code); }
API const char *aegis_core_reason_name(unsigned bit) { return aegis_v2_reason_name(bit); }
API const char *aegis_core_reject_name(int code) { return aegis_v2_reject_name(code); }
