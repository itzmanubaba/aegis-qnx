/*
 * v2 receive rules (contract §3.9), transport-free: the controller hands every datagram (bytes, length,
 * truncation flag, source address) and the current monotonic time; this module decides accept/reject in the
 * normative order, counts each reject cause, pins (session, peer), tracks replay/seq, plausibility, the embedded
 * policy record and ESTOP_LATCH datagrams. Heap-free, deterministic.
 */
#ifndef AEGIS_RX_H
#define AEGIS_RX_H

#include <math.h>
#include <stdint.h>
#include <string.h>

#include "aegis_params_v2.h"
#include "aegis_robot.h"
#include "aegis_shield.h"
#include "aegis_wire.h"

typedef struct {
    uint32_t addr;   /* network byte order as received */
    uint16_t port;   /* network byte order */
    uint16_t pad;
} aegis_peer_t;

typedef struct {
    /* config */
    const aegis_robot_t *rb;
    uint8_t  k_plant[AEGIS_V2_KEY_LEN];
    uint8_t  k_policy[AEGIS_V2_KEY_LEN];
    uint8_t  k_estop[AEGIS_V2_KEY_LEN];
    /* pin */
    uint8_t  pinned;
    uint8_t  pad0[7];
    uint64_t session;
    aegis_peer_t peer;
    uint64_t last_seq;
    uint64_t last_valid_ns;       /* last accepted PLANT_STATE (from the pinned peer) */
    uint64_t session_changes;
    /* last accepted state */
    uint8_t  have_state;
    uint8_t  state_new;           /* set when a state was accepted since the last take() */
    uint8_t  session_changed;     /* since last take() */
    uint8_t  bad_reason;          /* since last take(): 1 nonfinite, 2 implausible */
    uint32_t bad_streak;
    uint64_t plant_seq;
    uint64_t t_plant_ns;
    uint64_t plant_step;
    uint32_t psf_flags;
    uint32_t sensor_ok;
    double   q[AEGIS_MAX_N], dq[AEGIS_MAX_N];
    float    ft_force[3], skin_n[3];
    uint32_t n_h;
    aegis_hs_in_t h[AEGIS_V2_MAX_HSPHERES];
    /* policy */
    uint8_t  pol_have;
    uint8_t  pol_new;             /* since last take() */
    uint8_t  pol_session_new;     /* since last take() */
    uint8_t  pol_nonfinite;       /* since last take() */
    uint16_t pol_rflags;
    uint16_t pad1;
    uint64_t pol_session;
    uint64_t pol_seq;
    uint64_t pol_new_ns;
    uint32_t pol_model_hash;
    float    pol_ood;
    double   tau_ai[AEGIS_MAX_N];
    /* estop */
    uint8_t  estop_rx;            /* since last take() */
    uint8_t  pad2[7];
    uint64_t estop_count;
    /* last datagram from anyone (liveness: "receiving but not driving") */
    uint64_t last_any_rx_ns;
    /* counters */
    uint64_t rx_ok;
    uint64_t rejects[AEGIS_REJ_COUNT];
} aegis_rx_t;

static inline void aegis_rx_init(aegis_rx_t *r, const aegis_robot_t *rb, const uint8_t *kp, const uint8_t *kpol,
                                 const uint8_t *kes) {
    memset(r, 0, sizeof(*r));
    r->rb = rb;
    memcpy(r->k_plant, kp, AEGIS_V2_KEY_LEN);
    memcpy(r->k_policy, kpol, AEGIS_V2_KEY_LEN);
    memcpy(r->k_estop, kes, AEGIS_V2_KEY_LEN);
}

/* adopt pin/seq/policy tracking from a takeover snapshot (keys stay ours) */
static inline void aegis_rx_adopt(aegis_rx_t *r, const aegis_rx_t *from) {
    aegis_rx_t keep = *r;
    *r = *from;
    r->rb = keep.rb;
    memcpy(r->k_plant, keep.k_plant, AEGIS_V2_KEY_LEN);
    memcpy(r->k_policy, keep.k_policy, AEGIS_V2_KEY_LEN);
    memcpy(r->k_estop, keep.k_estop, AEGIS_V2_KEY_LEN);
}

static inline int aegis_f32_finite(float x) { return isfinite(x) != 0; }

static inline int aegis_rx_reject(aegis_rx_t *r, int why) {
    if (why >= 0 && why < AEGIS_REJ_COUNT) r->rejects[why]++;
    return why;
}

/* policy record checks (only called for an accepted state) */
static inline void aegis_rx_policy(aegis_rx_t *r, const aegis_v2_plant_state_t *ps, uint64_t now_ns) {
    const aegis_v2_policy_record_t *rec = &ps->record;
    if (rec->rec_magic == AEGIS_V2_REC_MAGIC_U) {
        aegis_rx_reject(r, AEGIS_REJ_POLICY_WRONG_TWIN);
        return;
    }
    if (rec->rec_magic != AEGIS_V2_REC_MAGIC_P || rec->version != AEGIS_V2_VERSION ||
        rec->n_joints != (uint8_t)r->rb->n) {
        aegis_rx_reject(r, AEGIS_REJ_POLICY_MAC);
        return;
    }
    if (!aegis_v2_mac_ok(r->k_policy, rec, sizeof(*rec))) {
        aegis_rx_reject(r, AEGIS_REJ_POLICY_MAC);
        return;
    }
    if (rec->plant_session != r->session) {
        aegis_rx_reject(r, AEGIS_REJ_POLICY_SESSION);
        return;
    }
    if (rec->obs_seq > ps->hdr.seq || ps->hdr.seq - rec->obs_seq > AEGIS_P2_POLICY_STALE_SEQ) {
        aegis_rx_reject(r, AEGIS_REJ_POLICY_STALE);
        return;
    }
    const int new_session = !r->pol_have || rec->policy_session != r->pol_session;
    if (!new_session) {
        if (rec->policy_seq == r->pol_seq) return;          /* no news */
        if (rec->policy_seq < r->pol_seq) {                 /* older record re-embedded */
            aegis_rx_reject(r, AEGIS_REJ_POLICY_STALE);
            return;
        }
    }
    int finite = 1;
    for (int j = 0; j < r->rb->n; ++j) finite &= aegis_f32_finite(rec->tau_ai[j]);
    if (new_session && r->pol_have) r->pol_session_new = 1;
    r->pol_have = 1;
    r->pol_new = 1;
    r->pol_session = rec->policy_session;
    r->pol_seq = rec->policy_seq;
    r->pol_new_ns = now_ns;
    r->pol_rflags = rec->rflags;
    r->pol_model_hash = rec->model_hash32;
    r->pol_ood = aegis_f32_finite(rec->ood_score) ? rec->ood_score : 0.0f;
    if (!finite) {
        r->pol_nonfinite = 1;   /* POLICY_FAULT; never treated as 0 */
        for (int j = 0; j < AEGIS_MAX_N; ++j) r->tau_ai[j] = 0.0;
        return;
    }
    for (int j = 0; j < AEGIS_MAX_N; ++j) r->tau_ai[j] = j < r->rb->n ? (double)rec->tau_ai[j] : 0.0;
}

/*
 * Process one datagram. len = bytes copied (<= cap), truncated = MSG_TRUNC seen.
 * Returns AEGIS_REJ_OK (accepted PLANT_STATE or ESTOP_LATCH) or the reject code.
 */
static inline int aegis_rx_datagram(aegis_rx_t *r, const uint8_t *buf, size_t len, int truncated,
                                    aegis_peer_t from, uint64_t now_ns) {
    r->last_any_rx_ns = now_ns;
    if (truncated || len < AEGIS_V2_LEN_HEADER) return aegis_rx_reject(r, AEGIS_REJ_LEN);
    aegis_v2_header_t h;
    memcpy(&h, buf, sizeof(h));
    /* the type decides the key and the expected length; check order stays len -> magic -> version -> type */
    unsigned type = h.msg_type;
    if (type != AEGIS_V2_MSG_PLANT_STATE && type != AEGIS_V2_MSG_ESTOP_LATCH) {
        if (len != AEGIS_V2_LEN_PLANT_STATE && len != AEGIS_V2_LEN_ESTOP_LATCH) return aegis_rx_reject(r, AEGIS_REJ_LEN);
        if (h.magic != AEGIS_V2_MAGIC) return aegis_rx_reject(r, AEGIS_REJ_MAGIC);
        if (h.version != AEGIS_V2_VERSION) return aegis_rx_reject(r, AEGIS_REJ_VERSION);
        return aegis_rx_reject(r, AEGIS_REJ_TYPE);
    }
    if (type == AEGIS_V2_MSG_ESTOP_LATCH) {
        /* latch-only; any source; never a reply; robot/n not checked (dashboard is robot-agnostic) */
        const int rc = aegis_v2_check(type, r->k_estop, buf, len, 0, 0);
        if (rc != AEGIS_REJ_OK) return aegis_rx_reject(r, rc);
        r->estop_rx = 1;
        r->estop_count++;
        return AEGIS_REJ_OK;
    }
    const int rc = aegis_v2_check(type, r->k_plant, buf, len, (unsigned)r->rb->n, r->rb->robot_id);
    if (rc != AEGIS_REJ_OK) return aegis_rx_reject(r, rc);
    aegis_v2_plant_state_t ps;
    memcpy(&ps, buf, sizeof(ps));
    /* session / peer pin */
    if (!r->pinned) {
        r->pinned = 1;
        r->session = ps.hdr.session_id;
        r->peer = from;
        r->last_seq = 0;
        r->have_state = 0;
    } else if (ps.hdr.session_id != r->session || from.addr != r->peer.addr || from.port != r->peer.port) {
        if (now_ns - r->last_valid_ns < AEGIS_MS_NS(AEGIS_P2_SESSION_SWITCH_MS)) {
            return aegis_rx_reject(r, ps.hdr.session_id != r->session ? AEGIS_REJ_SESSION : AEGIS_REJ_PEER);
        }
        r->session = ps.hdr.session_id;
        r->peer = from;
        r->last_seq = 0;
        r->have_state = 0;
        r->pol_have = 0;
        r->session_changes++;
        r->session_changed = 1;
    }
    /* replay */
    if (ps.hdr.seq <= r->last_seq) return aegis_rx_reject(r, AEGIS_REJ_REPLAY);
    if (r->last_seq != 0 && ps.hdr.seq - r->last_seq > AEGIS_P2_SEQ_JUMP_MAX) return aegis_rx_reject(r, AEGIS_REJ_SEQ_JUMP);
    if (r->last_seq == 0 && ps.hdr.seq > AEGIS_P2_SEQ_JUMP_MAX) return aegis_rx_reject(r, AEGIS_REJ_SEQ_JUMP);
    /* finite */
    const int n = r->rb->n;
    int fin = 1;
    for (int j = 0; j < n; ++j) fin &= aegis_f32_finite(ps.q[j]) & aegis_f32_finite(ps.dq[j]) &
                                       aegis_f32_finite(ps.tau_applied[j]);
    for (int a = 0; a < 3; ++a) fin &= aegis_f32_finite(ps.ft_force_b[a]) & aegis_f32_finite(ps.ft_torque_b[a]) &
                                       aegis_f32_finite(ps.skin_normal_b[a]);
    for (uint32_t k = 0; k < ps.n_spheres && k < AEGIS_V2_MAX_HSPHERES; ++k) {
        for (int a = 0; a < 3; ++a) fin &= aegis_f32_finite(ps.spheres[k].c_b[a]) & aegis_f32_finite(ps.spheres[k].v_b[a]);
        fin &= aegis_f32_finite(ps.spheres[k].r);
    }
    if (!fin) {
        r->bad_streak++;
        r->bad_reason |= 1;
        return aegis_rx_reject(r, AEGIS_REJ_NONFINITE);
    }
    /* plausibility */
    int ok = 1;
    const double dt = r->have_state && ps.t_plant_ns > r->t_plant_ns ? (double)(ps.t_plant_ns - r->t_plant_ns) * 1e-9 : 0.0;
    for (int j = 0; j < n; ++j) {
        const double q = ps.q[j], dq = ps.dq[j];
        ok &= fabs(q) <= r->rb->q_hard[j] + AEGIS_P2_Q_HARD_MARGIN;
        ok &= fabs(dq) <= AEGIS_P2_DQ_FACTOR * r->rb->dq_max[j];
        if (r->have_state) {
            ok &= ps.t_plant_ns > r->t_plant_ns;
            ok &= fabs(q - r->q[j]) <= AEGIS_P2_DQ_FACTOR * r->rb->dq_max[j] * dt + AEGIS_P2_DQ_JUMP_EXTRA;
        }
    }
    for (uint32_t k = 0; k < ps.n_spheres && k < AEGIS_V2_MAX_HSPHERES; ++k) {
        ok &= ps.spheres[k].r >= 0.0f && ps.spheres[k].r <= 2.0f;
        for (int a = 0; a < 3; ++a) ok &= fabsf(ps.spheres[k].c_b[a]) <= 20.0f && fabsf(ps.spheres[k].v_b[a]) <= 20.0f;
    }
    for (int a = 0; a < 3; ++a) ok &= fabsf(ps.ft_force_b[a]) <= 2000.0f && fabsf(ps.skin_normal_b[a]) <= 1.01f;
    if (!ok) {
        r->bad_streak++;
        r->bad_reason |= 2;
        return aegis_rx_reject(r, AEGIS_REJ_IMPLAUSIBLE);
    }
    /* accepted */
    r->bad_streak = 0;
    r->last_seq = ps.hdr.seq;
    r->last_valid_ns = now_ns;
    r->have_state = 1;
    r->state_new = 1;
    r->plant_seq = ps.hdr.seq;
    r->t_plant_ns = ps.t_plant_ns;
    r->plant_step = ps.plant_step;
    r->psf_flags = ps.hdr.flags;
    r->sensor_ok = ps.sensor_ok;
    for (int j = 0; j < AEGIS_MAX_N; ++j) {
        r->q[j] = j < n ? (double)ps.q[j] : 0.0;
        r->dq[j] = j < n ? (double)ps.dq[j] : 0.0;
    }
    memcpy(r->ft_force, ps.ft_force_b, sizeof(r->ft_force));
    memcpy(r->skin_n, ps.skin_normal_b, sizeof(r->skin_n));
    r->n_h = ps.n_spheres;
    memset(r->h, 0, sizeof(r->h));
    for (uint32_t k = 0; k < ps.n_spheres && k < AEGIS_V2_MAX_HSPHERES; ++k) {
        memcpy(r->h[k].c, ps.spheres[k].c_b, sizeof(r->h[k].c));
        r->h[k].r = ps.spheres[k].r;
        memcpy(r->h[k].v, ps.spheres[k].v_b, sizeof(r->h[k].v));
        r->h[k].kind = ps.spheres[k].kind;
    }
    r->rx_ok++;
    if (ps.hdr.flags & AEGIS_V2_PSF_HAS_POLICY_RECORD) aegis_rx_policy(r, &ps, now_ns);
    return AEGIS_REJ_OK;
}

/*
 * Build the shield input for this tick and clear the per-tick latches.
 * driving = this controller is active and has been receiving (for the 10 ms no-state rule).
 */
static inline void aegis_rx_take(aegis_rx_t *r, uint64_t now_ns, int estop_latched, int promoted, double payload_kg,
                                 aegis_shield_in_t *in) {
    memset(in, 0, sizeof(*in));
    in->t_ns = now_ns;
    in->have_state = r->have_state;
    in->state_new = r->state_new;
    in->state_bad_reason = r->bad_reason;
    in->sensor_fault_cond = r->bad_streak >= AEGIS_P2_SENSOR_BAD_STREAK ||
                            (r->have_state && now_ns > r->last_valid_ns &&
                             now_ns - r->last_valid_ns > AEGIS_MS_NS(AEGIS_P2_SENSOR_NOSTATE_MS));
    in->estop_latched = (uint8_t)(estop_latched != 0);
    in->promoted = (uint8_t)(promoted != 0);
    in->plant_session_changed = r->session_changed;
    in->fault_injection_flag = (r->psf_flags & AEGIS_V2_PSF_FAULT_INJECTION_ACTIVE) != 0;
    memcpy(in->q, r->q, sizeof(in->q));
    memcpy(in->dq, r->dq, sizeof(in->dq));
    in->sensor_ok = r->sensor_ok;
    memcpy(in->ft_force, r->ft_force, sizeof(in->ft_force));
    memcpy(in->skin_n, r->skin_n, sizeof(in->skin_n));
    in->n_h = r->n_h > AEGIS_V2_MAX_HSPHERES ? AEGIS_V2_MAX_HSPHERES : r->n_h;
    memcpy(in->h, r->h, sizeof(in->h));
    in->pol_have = r->pol_have;
    in->pol_new = r->pol_new;
    in->pol_session_new = r->pol_session_new;
    in->pol_nonfinite = r->pol_nonfinite;
    in->pol_rflags = r->pol_rflags;
    in->pol_new_t_ns = r->pol_new_ns;
    memcpy(in->tau_ai, r->tau_ai, sizeof(in->tau_ai));
    in->payload_kg = payload_kg;
    r->state_new = 0;
    r->session_changed = 0;
    r->bad_reason = 0;
    r->pol_new = 0;
    r->pol_session_new = 0;
    r->pol_nonfinite = 0;
}

#endif /* AEGIS_RX_H */
