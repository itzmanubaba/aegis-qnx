/*
 * AEGIS v2 shield (contract §4.2-§4.8): N-DOF latency-aware joint box in acceleration space, Tier-A task-space
 * ECBF projection (human spheres, probe force row), QNX-side speed-and-separation scaling, stop categories
 * SS1 / SS2 / STO_BRAKE, watchdog, recovery ramp and the state/reason machine.
 *
 * Pure and deterministic: aegis_shield_step(state, input) -> output depends only on the shield state struct and
 * the input struct (no clocks, no I/O, no heap, fixed iteration counts). That is what makes the standby's lockstep
 * a real replica cross-check: it re-runs the exact step from the active's published pre-step state and input.
 *
 * What the box does and does not establish (L-16 / CBF2-01, stated honestly):
 *   With the exact model and no latency, keeping ddq inside [a_lo, a_hi] makes dq track v_up(q) from below, and
 *   v_up(q) -> -a_brake*L as q -> q_max - delta, so the joint stops before the keep-out limit. The e_tau margin
 *   covers bounded torque mismatch (undeclared payload <= payload_max_kg, friction, float error) up to the
 *   e_tau computed by the generator. Latency L is handled by the -a_brake*L velocity offset. Outside these
 *   assumptions (larger mismatch, latency > L, saturation) the result is not established; the closed-loop tests
 *   measure what happens and INFEASIBLE is reported whenever the box cannot be met.
 *
 * Deviations from the contract text (documented in docs/mega/requests/qnx-core.md):
 *   D1 the -a_brake*L latency offset is applied to the braking (position) curve only, not to the SSM speed cap,
 *      otherwise s = 0 makes v_lo > v_up and the box is empty at every pose;
 *   D2 lie_ff (default on, CBF2-01): a_hi/a_lo include d(v_up)/dt = dv_up/dq * dq of the braking curve;
 *   D3 h_joint = min(q_bar - q, q - q_low) / ((q_bar - q_low)/2), clipped to [0,1] (1 = centre, 0 = keep-out).
 */
#ifndef AEGIS_SHIELD_H
#define AEGIS_SHIELD_H

#include <math.h>
#include <stdint.h>
#include <string.h>

#include "aegis_dyn.h"
#include "aegis_params_v2.h"
#include "aegis_proto_v2.h"

#ifndef AEGIS_LIE_GAIN_CAP
#define AEGIS_LIE_GAIN_CAP 0.25
#endif
#define AEGIS_MS_NS(ms) ((uint64_t)(ms) * 1000000ull)

/* ---------------- configuration ---------------- */
typedef struct {
    double dt_s;
    double latency_s;
    double t_eff_s;
    double watchdog_s;
    int    lie_ff;
    double kp[AEGIS_MAX_N], kd[AEGIS_MAX_N];
} aegis_shield_cfg_t;

/* ---------------- per-tick input (published to shm for lockstep; plain data) ---------------- */
typedef struct {
    float    c[3];
    float    r;
    float    v[3];
    uint8_t  kind;
    uint8_t  pad[3];
} aegis_hs_in_t;

typedef struct {
    uint64_t t_ns;                     /* controller monotonic time of this tick */
    uint8_t  have_state;               /* an accepted state exists (q, dq valid) */
    uint8_t  state_new;                /* a NEW state was accepted this tick */
    uint8_t  sensor_fault_cond;        /* rx: 3 consecutive bad states or no state for 10 ms while driving */
    uint8_t  state_bad_reason;         /* reason bits from rx this tick: 1 nonfinite, 2 implausible */
    uint8_t  estop_latched;
    uint8_t  promoted;                 /* this controller took over (FAILOVER report) */
    uint8_t  plant_session_changed;
    uint8_t  fault_injection_flag;     /* informational only */
    double   q[AEGIS_MAX_N];
    double   dq[AEGIS_MAX_N];
    uint32_t sensor_ok;
    float    ft_force[3];
    float    skin_n[3];
    uint32_t n_h;
    aegis_hs_in_t h[AEGIS_V2_MAX_HSPHERES];
    /* policy */
    uint8_t  pol_have;                 /* any record accepted ever in this plant session */
    uint8_t  pol_new;                  /* a NEW policy_seq accepted this tick */
    uint8_t  pol_session_new;          /* the new record started a new policy_session */
    uint8_t  pol_nonfinite;            /* the new record had non-finite tau_ai (valid MAC) */
    uint16_t pol_rflags;
    uint16_t pad1;
    uint64_t pol_new_t_ns;             /* controller time of the last NEW accepted policy_seq */
    double   tau_ai[AEGIS_MAX_N];
    double   payload_kg;               /* declared (PAYLOAD command) */
} aegis_shield_in_t;

/* ---------------- shield state (everything that carries across ticks) ---------------- */
typedef struct {
    uint32_t magic;
    uint8_t  robot_id;
    uint8_t  n;
    uint8_t  state;          /* reported state code (last tick) */
    uint8_t  stop_cat;
    /* latches */
    uint8_t  estop_seen;     /* ESTOP stop sequence started */
    uint8_t  sensor_fault;
    uint8_t  policy_fault;
    uint8_t  watchdog;
    uint8_t  prot_stop;
    uint8_t  force_limit;
    uint8_t  recovering;     /* waiting for fresh records or ramping */
    uint8_t  ramping;
    uint8_t  in_contact;
    uint8_t  hold_valid;
    uint8_t  sto;            /* STO latched for the current stop episode */
    uint8_t  any_driving;    /* we have produced a filtered (non-stop) command at least once */
    uint64_t stop_t0_ns;     /* start of the current stop episode */
    uint64_t pf_t0_ns;       /* POLICY_FAULT entry */
    uint64_t sf_good_t0_ns;  /* SENSOR_FAULT: first good tick */
    uint64_t ssm_ok_t0_ns;   /* PROTECTIVE_STOP: d_eff > d_stop + margin since */
    uint64_t f_hard_t0_ns;   /* f_n > F_hard since (0 = not) */
    uint64_t f_clear_t0_ns;  /* f_n < F_clear since */
    uint64_t ramp_t0_ns;
    uint32_t fresh_streak;
    uint32_t pad0;
    uint64_t last_pol_t_ns;  /* time of the previous new record (fresh streak) */
    double   q_hold[AEGIS_MAX_N];
    double   tau_prev[AEGIS_MAX_N];
    /* counters (episode counters increment on entry) */
    uint64_t ticks, clamp_events, watchdog_events, estop_events, sensor_faults, policy_faults,
             human_slow_events, protective_stops, force_limit_events, infeasible_ticks, recoveries,
             limit_violations, clamp_ticks;
    uint8_t  was_clamped, was_slow, was_infeasible, pad2;
    uint32_t pad3;
} aegis_shield_t;

typedef struct {
    double   tau[AEGIS_MAX_N];
    double   h_joint[AEGIS_MAX_N];
    uint8_t  clamp[AEGIS_MAX_N];
    uint32_t reasons;
    uint8_t  state;
    uint8_t  stop_cat;
    uint8_t  out_flags;
    uint8_t  infeasible;
    double   speed_scale;
    double   h_min_staff_m;
    double   h_min_head_m;
    double   probe_force_n;
    double   force_limit_n;
    double   task_residual;
} aegis_shield_out_t;

#define AEGIS_SHIELD_MAGIC 0xAE61514Du

static inline int aegis_finite(double x) { return isfinite(x) != 0; }
static inline double aegis_clampd(double x, double lo, double hi) { return x < lo ? lo : (x > hi ? hi : x); }

static inline void aegis_shield_cfg_default(aegis_shield_cfg_t *c, unsigned latency_ms, unsigned watchdog_ms) {
    static const double kp[8] = AEGIS_P2_KP_INIT, kd[8] = AEGIS_P2_KD_INIT;
    memset(c, 0, sizeof(*c));
    c->dt_s = AEGIS_P2_DT_S;
    c->latency_s = latency_ms * 1e-3;
    c->t_eff_s = fmax(AEGIS_P2_T_EFF_DT_FACTOR * c->dt_s, AEGIS_P2_T_EFF_L_FACTOR * c->latency_s);
    c->watchdog_s = watchdog_ms * 1e-3;
    c->lie_ff = AEGIS_P2_LIE_FF;
    for (int j = 0; j < AEGIS_MAX_N; ++j) {
        c->kp[j] = kp[j];
        c->kd[j] = kd[j];
    }
}

static inline void aegis_shield_init(aegis_shield_t *s, const aegis_robot_t *rb) {
    memset(s, 0, sizeof(*s));
    s->magic = AEGIS_SHIELD_MAGIC;
    s->robot_id = rb->robot_id;
    s->n = (uint8_t)rb->n;
    s->state = AEGIS_ST_INIT;
}

/* ---------------- canonical params block (hash) ---------------- */
static inline void aegis_params_fill(aegis_params_block_t *p, const aegis_robot_t *rb, const aegis_shield_cfg_t *c,
                                     double payload_kg) {
    memset(p, 0, sizeof(*p));
    p->schema = 2;
    p->robot_id = rb->robot_id;
    p->n = (uint8_t)rb->n;
    p->lie_ff = (uint8_t)c->lie_ff;
    p->dt_s = c->dt_s;
    p->latency_s = c->latency_s;
    p->t_eff_s = c->t_eff_s;
    p->watchdog_s = c->watchdog_s;
    p->delta = rb->delta;
    p->payload_declared_kg = payload_kg;
    for (int j = 0; j < rb->n; ++j) {
        p->q_min[j] = rb->q_min[j];
        p->q_max[j] = rb->q_max[j];
        p->dq_max[j] = rb->dq_max[j];
        p->tau_max[j] = rb->tau_max[j];
        p->a_brake[j] = rb->a_brake[j];
        p->e_tau[j] = rb->e_tau[j];
        p->kp[j] = c->kp[j];
        p->kd[j] = c->kd[j];
    }
    p->t_t_s = AEGIS_P2_T_T_S;
    p->d_min_head_m = AEGIS_P2_D_MIN_HEAD_M;
    p->d_min_body_m = AEGIS_P2_D_MIN_BODY_M;
    p->d_min_probe_ok_m = AEGIS_P2_D_MIN_PROBE_OK_M;
    p->d_stop_m = AEGIS_P2_D_STOP_M;
    p->d_slow_m = AEGIS_P2_D_SLOW_M;
    p->t_stop_s = AEGIS_P2_T_STOP_S;
    p->f_soft_n = AEGIS_P2_F_SOFT_N;
    p->f_hard_n = AEGIS_P2_F_HARD_N;
    p->k_f = AEGIS_P2_K_F;
    p->t_s_s = AEGIS_P2_T_S_S;
    p->recovery_ramp_s = AEGIS_P2_RECOVERY_RAMP_MS * 1e-3;
}

/* ---------------- per-tick scratch (stack) ---------------- */
typedef struct {
    int          n;
    aegis_dyn_t *dyn;
    aegis_kin_t  kin;
    double       M[AEGIS_MAX_N][AEGIS_MAX_N];
    aegis_chol_t ch;
    double       b[AEGIS_MAX_N];      /* RNEA bias + viscous damping */
    double       g[AEGIS_MAX_N];
    double       a_lo[AEGIS_MAX_N], a_hi[AEGIS_MAX_N];
    uint8_t      vel_bound_hi[AEGIS_MAX_N], vel_bound_lo[AEGIS_MAX_N];
} aegis_tick_t;

/* joint box bounds; s = speed scale; dissipative = only remove energy toward limits */
static inline int aegis_box_bounds(const aegis_robot_t *rb, const aegis_shield_cfg_t *c, const double *q,
                                   const double *dq, double s, int dissipative, aegis_tick_t *t) {
    int infeasible = 0;
    for (int j = 0; j < t->n; ++j) {
        const double a = rb->a_brake[j], L = c->latency_s;
        const double qbar = rb->q_max[j] - rb->delta, qlow = rb->q_min[j] + rb->delta;
        const double du = fmax(0.0, qbar - q[j]), dl = fmax(0.0, q[j] - qlow);
        const double su = sqrt(2.0 * a * du), sl = sqrt(2.0 * a * dl);
        const double pu = su - a * L, pl = -sl + a * L;          /* braking curves with latency offset (D1) */
        const double vcap = s * rb->dq_max[j];
        double vu = fmin(vcap, pu), vl = fmax(-vcap, pl);
        t->vel_bound_hi[j] = (uint8_t)(vcap < pu);
        t->vel_bound_lo[j] = (uint8_t)(-vcap > pl);
        if (vl > vu) {                                          /* speed cap conflicts with braking curve */
            vu = pu;
            vl = pl;
            t->vel_bound_hi[j] = t->vel_bound_lo[j] = 0;
            if (vl > vu) {
                vu = vl = 0.5 * (pu + pl);
                infeasible = 1;
            }
        }
        if (dissipative) {
            vu = fmax(vu, 0.0);
            vl = fmin(vl, 0.0);
        }
        double ahi = (vu - dq[j]) / c->t_eff_s, alo = (vl - dq[j]) / c->t_eff_s;
        if (c->lie_ff && !dissipative) {
            /* D2: d/dt of the braking curve along the motion; only where the curve is the active term */
            /* gain capped at AEGIS_LIE_GAIN_CAP/T_eff: near the limit a/sqrt(2 a d) -> inf, which would make the
             * sampled, delayed loop unstable (measured in test_shield before the cap was added) */
            const double gcap = AEGIS_LIE_GAIN_CAP / c->t_eff_s;
            if (!t->vel_bound_hi[j] && du > 0.0) {
                ahi += -fmin(a / fmax(su, 1e-6), gcap) * dq[j];
            }
            if (!t->vel_bound_lo[j] && dl > 0.0) {
                alo += -fmin(a / fmax(sl, 1e-6), gcap) * dq[j];
            }
        }
        if (alo > ahi) {
            infeasible = 1;
            const double m = 0.5 * (alo + ahi);
            alo = ahi = m;
        }
        t->a_hi[j] = ahi;
        t->a_lo[j] = alo;
    }
    return infeasible;
}

static inline double aegis_h_joint(const aegis_robot_t *rb, int j, double q) {
    const double qbar = rb->q_max[j] - rb->delta, qlow = rb->q_min[j] + rb->delta;
    const double half = 0.5 * (qbar - qlow);
    const double h = fmin(qbar - q, q - qlow) / half;
    return aegis_clampd(h, 0.0, 1.0);
}

/* ---------------- task rows ---------------- */
typedef struct {
    double  a[AEGIS_MAX_N];
    double  beta;
    double  viol;     /* beta - a^T ddq (>0 = violated) */
    uint8_t kind;     /* 0 = force row, else human kind */
} aegis_row_t;

typedef struct {
    double d_staff, vclose_staff, d_head;
    double fn;
    int    head_active, body_active, force_soft;
} aegis_task_info_t;

static inline int aegis_build_rows(const aegis_robot_t *rb, const aegis_tick_t *t, const aegis_shield_in_t *in,
                                   const double *ddq, aegis_row_t *rows, int max_rows, aegis_task_info_t *ti) {
    const int n = t->n;
    const double Tt = AEGIS_P2_T_T_S, k1 = 2.0 / Tt, k0 = 1.0 / (Tt * Tt);
    aegis_row_t cand[AEGIS_MAX_RSPHERES < 64 ? 64 : AEGIS_MAX_RSPHERES];
    int nc = 0;
    ti->d_staff = 99.0;
    ti->vclose_staff = 0.0;
    ti->d_head = 99.0;
    const int nh = (int)(in->n_h > AEGIS_V2_MAX_HSPHERES ? AEGIS_V2_MAX_HSPHERES : in->n_h);
    for (int i = 0; i < rb->n_spheres; ++i) {
        const aegis_rsphere_t *rs = &rb->spheres[i];
        double p[3];
        aegis_point_b(&t->kin, rs->link, rs->c, p);
        double J[3][AEGIS_MAX_N];
        int jac_done = 0;
        double dJdq[3] = { 0, 0, 0 };
        for (int k = 0; k < nh; ++k) {
            const aegis_hs_in_t *h = &in->h[k];
            const unsigned kind = h->kind;
            if (kind == AEGIS_V2_HK_PATIENT_BODY && rs->is_probe) continue;
            double dmin;
            switch (kind) {
            case AEGIS_V2_HK_PATIENT_HEAD: dmin = AEGIS_P2_D_MIN_HEAD_M; break;
            case AEGIS_V2_HK_PATIENT_BODY: dmin = AEGIS_P2_D_MIN_BODY_M; break;
            case AEGIS_V2_HK_PATIENT_CONTACT_OK:
                dmin = rs->is_probe ? AEGIS_P2_D_MIN_PROBE_OK_M : AEGIS_P2_D_MIN_BODY_M;
                break;
            case AEGIS_V2_HK_STAFF: dmin = AEGIS_P2_D_STOP_M; break;
            default: continue;
            }
            double r[3] = { p[0] - h->c[0], p[1] - h->c[1], p[2] - h->c[2] };
            const double dist = sqrt(r[0] * r[0] + r[1] * r[1] + r[2] * r[2]);
            const double d = dist - rs->r - h->r;
            if (!jac_done) {
                aegis_point_jac(t->dyn, &t->kin, rs->link, p, J);
                aegis_point_dJdq(t->dyn, &t->kin, in->dq, rs->link, p, dJdq);
                jac_done = 1;
            }
            double nrm[3] = { 0, 0, 1 };
            if (dist > 1e-9) {
                for (int a = 0; a < 3; ++a) nrm[a] = r[a] / dist;
            }
            double v[3] = { 0, 0, 0 };
            for (int a = 0; a < 3; ++a)
                for (int j = 0; j < n; ++j) v[a] += J[a][j] * in->dq[j];
            const double ddot = nrm[0] * (v[0] - h->v[0]) + nrm[1] * (v[1] - h->v[1]) + nrm[2] * (v[2] - h->v[2]);
            if (kind == AEGIS_V2_HK_STAFF) {
                if (d < ti->d_staff) ti->d_staff = d;
                if (-ddot > ti->vclose_staff) ti->vclose_staff = -ddot;
            }
            if (kind == AEGIS_V2_HK_PATIENT_HEAD && d < ti->d_head) ti->d_head = d;
            if (d > AEGIS_P2_ROW_HORIZON_M || nc >= (int)(sizeof(cand) / sizeof(cand[0]))) continue;
            aegis_row_t *rw = &cand[nc];
            memset(rw, 0, sizeof(*rw));
            double ad = 0.0;
            for (int j = 0; j < n; ++j) {
                rw->a[j] = nrm[0] * J[0][j] + nrm[1] * J[1][j] + nrm[2] * J[2][j];
                ad += rw->a[j] * ddq[j];
            }
            rw->beta = -aegis_v3_dot(nrm, dJdq) - k1 * ddot - k0 * (d - dmin);
            rw->viol = rw->beta - ad;
            rw->kind = (uint8_t)kind;
            if (rw->viol > 0.0) {
                if (kind == AEGIS_V2_HK_PATIENT_HEAD) ti->head_active = 1;
                if (kind == AEGIS_V2_HK_PATIENT_BODY || kind == AEGIS_V2_HK_PATIENT_CONTACT_OK) ti->body_active = 1;
            }
            ++nc;
        }
    }
    /* probe force row (§4.5) */
    ti->fn = 0.0;
    if (in->sensor_ok & AEGIS_V2_SENSOR_FORCE_TORQUE) {
        const double fn = -(in->ft_force[0] * in->skin_n[0] + in->ft_force[1] * in->skin_n[1] +
                            in->ft_force[2] * in->skin_n[2]);
        ti->fn = fn > 0.0 ? fn : 0.0;
        if (fn > AEGIS_P2_F_SOFT_N && nc < (int)(sizeof(cand) / sizeof(cand[0]))) {
            const int last = n - 1;
            double p[3], J[3][AEGIS_MAX_N], dJ[3];
            aegis_point_b(&t->kin, last, rb->probe_tip, p);
            aegis_point_jac(t->dyn, &t->kin, last, p, J);
            aegis_point_dJdq(t->dyn, &t->kin, in->dq, last, p, dJ);
            const double nn[3] = { in->skin_n[0], in->skin_n[1], in->skin_n[2] };
            aegis_row_t *rw = &cand[nc++];
            memset(rw, 0, sizeof(*rw));
            double ad = 0;
            for (int j = 0; j < n; ++j) {
                rw->a[j] = nn[0] * J[0][j] + nn[1] * J[1][j] + nn[2] * J[2][j];
                ad += rw->a[j] * ddq[j];
            }
            rw->beta = AEGIS_P2_K_F * (fn - AEGIS_P2_F_SOFT_N) - aegis_v3_dot(nn, dJ);
            rw->viol = rw->beta - ad;
            rw->kind = 0;
            ti->force_soft = 1;
        }
    }
    /* select the <= max_rows most violated (force row first when present) */
    int out = 0;
    uint8_t used[64];
    memset(used, 0, sizeof(used));
    for (int pass = 0; pass < max_rows; ++pass) {
        int best = -1;
        for (int i = 0; i < nc; ++i) {
            if (used[i] || cand[i].viol <= 0.0) continue;
            if (best < 0) {
                best = i;
                continue;
            }
            const int fi = cand[i].kind == 0, fb = cand[best].kind == 0;
            if (fi > fb || (fi == fb && cand[i].viol > cand[best].viol)) best = i;
        }
        if (best < 0) break;
        used[best] = 1;
        rows[out++] = cand[best];
    }
    return out;
}

/*
 * Tier B: Hildreth's dual coordinate ascent for  min ||ddq - ddq0||_M  s.t.  a_r . ddq >= beta_r  (r < nr <= 6).
 * Each sweep visits every row; lambda_r >= 0 is kept, so a row activated by an earlier row and later made slack
 * gives its correction back (the Tier A single sequential sweep could not). Converges to the exact QP optimum for
 * feasible row sets; bounded by AEGIS_HILDRETH_SWEEPS (deterministic run time), then the box again.
 */
#ifndef AEGIS_HILDRETH_SWEEPS
#define AEGIS_HILDRETH_SWEEPS 24
#endif
static inline double aegis_project_rows(const aegis_tick_t *t, aegis_row_t *rows, int nr, double *ddq) {
    const int n = t->n;
    double Minva[AEGIS_P2_MAX_ROWS][AEGIS_MAX_N], den[AEGIS_P2_MAX_ROWS], lam[AEGIS_P2_MAX_ROWS];
    for (int r = 0; r < nr; ++r) {
        aegis_chol_solve(&t->ch, rows[r].a, Minva[r]);
        den[r] = 0.0;
        for (int j = 0; j < n; ++j) den[r] += rows[r].a[j] * Minva[r][j];
        lam[r] = 0.0;
    }
    for (int sweep = 0; sweep < AEGIS_HILDRETH_SWEEPS; ++sweep) {
        double moved = 0.0;
        for (int r = 0; r < nr; ++r) {
            if (!(den[r] > 1e-12)) continue;
            double ad = 0;
            for (int j = 0; j < n; ++j) ad += rows[r].a[j] * ddq[j];
            double d = (rows[r].beta - ad) / den[r];
            if (d < -lam[r]) d = -lam[r];
            if (d == 0.0) continue;
            lam[r] += d;
            for (int j = 0; j < n; ++j) ddq[j] += Minva[r][j] * d;
            moved += fabs(d);
        }
        if (moved < 1e-10) break;
    }
    for (int j = 0; j < n; ++j) ddq[j] = aegis_clampd(ddq[j], t->a_lo[j], t->a_hi[j]);
    double res = 0.0;
    for (int r = 0; r < nr; ++r) {
        double ad = 0;
        for (int j = 0; j < n; ++j) ad += rows[r].a[j] * ddq[j];
        if (rows[r].beta - ad > res) res = rows[r].beta - ad;
    }
    return res;
}

/* SS2 hold torque */
static inline void aegis_hold_tau(const aegis_shield_cfg_t *c, const aegis_tick_t *t, const double *q,
                                  const double *dq, const double *q_hold, double *tau) {
    for (int j = 0; j < t->n; ++j) tau[j] = t->g[j] - c->kd[j] * dq[j] - c->kp[j] * (q[j] - q_hold[j]);
}


/*
 * Saturation-aware torque (deviation D4, measured need: closed_loop_mujoco 1 kg / 4 ms / random rogue).
 * tau = M*ddq + b (+/- e_tau on active bounds) is exact only if no joint saturates: clipping one joint's torque
 * changes EVERY joint's realised acceleration through the off-diagonal inertia, which pushed a non-clamped wrist
 * joint at 250 rad/s^2 into its limit. Here saturated joints keep their limit torque and the remaining joints'
 * torques are re-solved so their accelerations stay exactly at the boxed values:
 *   ddq_S = M_SS^-1 (tau_S - b_S - M_SF ddq_F),  tau_F = M_FF ddq_F + M_FS ddq_S + b_F (+/- e_tau)
 * repeated while new joints saturate (at most n rounds). Returns 1 if a saturated joint's realised acceleration
 * leaves its box on the side of an active bound or of its braking-curve bound (INFEASIBLE).
 */
static inline int aegis_sat_torque(const aegis_robot_t *rb, const aegis_tick_t *t, const double *ddq, const int *hi,
                                   const int *lo, double *tau, int *satj) {
    const int n = t->n;
    double s0[AEGIS_MAX_N], dd[AEGIS_MAX_N];
    for (int j = 0; j < n; ++j) {
        double s = t->b[j];
        for (int k = 0; k < n; ++k) s += t->M[j][k] * ddq[k];
        if (hi[j]) s -= rb->e_tau[j];
        if (lo[j]) s += rb->e_tau[j];
        s0[j] = s;
        satj[j] = 0;
        dd[j] = ddq[j];
    }
    for (int round = 0; round <= n; ++round) {
        int ns = 0, idx[AEGIS_MAX_N];
        for (int j = 0; j < n; ++j)
            if (satj[j]) idx[ns++] = j;
        for (int j = 0; j < n; ++j) dd[j] = ddq[j];
        if (ns > 0) {
            /* solve M_SS x = tau_S - b_S - M_SF ddq_F by Gaussian elimination with partial pivoting */
            double A[AEGIS_MAX_N][AEGIS_MAX_N + 1];
            for (int a = 0; a < ns; ++a) {
                const int ja = idx[a];
                double r = tau[ja] - t->b[ja];
                for (int k = 0; k < n; ++k)
                    if (!satj[k]) r -= t->M[ja][k] * ddq[k];
                for (int c = 0; c < ns; ++c) A[a][c] = t->M[ja][idx[c]];
                A[a][ns] = r;
            }
            int ok = 1;
            for (int c = 0; c < ns && ok; ++c) {
                int pv = c;
                for (int r = c + 1; r < ns; ++r)
                    if (fabs(A[r][c]) > fabs(A[pv][c])) pv = r;
                if (!(fabs(A[pv][c]) > 1e-12)) {
                    ok = 0;
                    break;
                }
                if (pv != c)
                    for (int k = 0; k <= ns; ++k) {
                        const double tmp = A[c][k];
                        A[c][k] = A[pv][k];
                        A[pv][k] = tmp;
                    }
                for (int r = c + 1; r < ns; ++r) {
                    const double f = A[r][c] / A[c][c];
                    for (int k = c; k <= ns; ++k) A[r][k] -= f * A[c][k];
                }
            }
            if (ok) {
                double x[AEGIS_MAX_N];
                for (int c = ns - 1; c >= 0; --c) {
                    double r = A[c][ns];
                    for (int k = c + 1; k < ns; ++k) r -= A[c][k] * x[k];
                    x[c] = r / A[c][c];
                }
                for (int a = 0; a < ns; ++a) dd[idx[a]] = x[a];
            }
        }
        int newsat = 0;
        for (int j = 0; j < n; ++j) {
            if (satj[j]) continue;
            double s = t->b[j];
            for (int k = 0; k < n; ++k) s += t->M[j][k] * dd[k];
            if (hi[j]) s -= rb->e_tau[j];
            if (lo[j]) s += rb->e_tau[j];
            if (round == 0) s = s0[j];
            if (s > rb->tau_max[j] || s < -rb->tau_max[j]) {
                satj[j] = 1;
                tau[j] = s > 0 ? rb->tau_max[j] : -rb->tau_max[j];
                newsat = 1;
            } else {
                tau[j] = s;
            }
        }
        if (!newsat) break;
    }
    int infeasible = 0;
    for (int j = 0; j < n; ++j) {
        if (!satj[j]) continue;
        if (dd[j] > t->a_hi[j] + 1e-6 && (hi[j] || !t->vel_bound_hi[j])) infeasible = 1;
        if (dd[j] < t->a_lo[j] - 1e-6 && (lo[j] || !t->vel_bound_lo[j])) infeasible = 1;
    }
    return infeasible;
}

/* torque -> box (accel space) -> torque with the safe-side margin and saturation. returns infeasible */
static inline int aegis_box_torque(const aegis_robot_t *rb, const aegis_tick_t *t, const double *tau_in,
                                   double *tau_out, uint8_t *clamp, uint32_t *reasons, int report) {
    const int n = t->n;
    double rhs[AEGIS_MAX_N], ddq[AEGIS_MAX_N];
    for (int j = 0; j < n; ++j) rhs[j] = tau_in[j] - t->b[j];
    aegis_chol_solve(&t->ch, rhs, ddq);
    int hi[AEGIS_MAX_N] = { 0 }, lo[AEGIS_MAX_N] = { 0 }, infeasible = 0;
    for (int j = 0; j < n; ++j) {
        hi[j] = ddq[j] > t->a_hi[j] + 1e-9;
        lo[j] = ddq[j] < t->a_lo[j] - 1e-9;
        ddq[j] = aegis_clampd(ddq[j], t->a_lo[j], t->a_hi[j]);
    }
    int satj[AEGIS_MAX_N];
    double tq[AEGIS_MAX_N];
    infeasible = aegis_sat_torque(rb, t, ddq, hi, lo, tq, satj);
    for (int j = 0; j < n; ++j) {
        if (report && satj[j]) {
            clamp[j] |= AEGIS_V2_CLAMP_TORQUE_SAT;
            *reasons |= AEGIS_RB(TORQUE_SAT);
        }
        if (report && hi[j]) {
            clamp[j] |= AEGIS_V2_CLAMP_UPPER;
            *reasons |= t->vel_bound_hi[j] ? AEGIS_RB(CLAMP_JOINT_VEL) : AEGIS_RB(CLAMP_JOINT_POS);
        }
        if (report && lo[j]) {
            clamp[j] |= AEGIS_V2_CLAMP_LOWER;
            *reasons |= t->vel_bound_lo[j] ? AEGIS_RB(CLAMP_JOINT_VEL) : AEGIS_RB(CLAMP_JOINT_POS);
        }
        tau_out[j] = tq[j];
    }
    return infeasible;
}

/*
 * The full filter on an accepted state: box -> rows -> box -> torque. Returns infeasible.
 */
static inline int aegis_filter_core(const aegis_robot_t *rb, const aegis_tick_t *t, const aegis_shield_in_t *in,
                                    aegis_shield_out_t *o, aegis_task_info_t *ti, double *tau) {
    const int n = t->n;
    double rhs[AEGIS_MAX_N], ddq_ai[AEGIS_MAX_N], ddq[AEGIS_MAX_N];
    for (int j = 0; j < n; ++j) rhs[j] = in->tau_ai[j] - t->b[j];
    aegis_chol_solve(&t->ch, rhs, ddq_ai);
    int hi[AEGIS_MAX_N] = { 0 }, lo[AEGIS_MAX_N] = { 0 };
    for (int j = 0; j < n; ++j) {
        hi[j] = ddq_ai[j] > t->a_hi[j] + 1e-9;
        lo[j] = ddq_ai[j] < t->a_lo[j] - 1e-9;
        ddq[j] = aegis_clampd(ddq_ai[j], t->a_lo[j], t->a_hi[j]);
    }
    aegis_row_t rows[AEGIS_P2_MAX_ROWS];
    const int nr = aegis_build_rows(rb, t, in, ddq, rows, AEGIS_P2_MAX_ROWS, ti);
    double before[AEGIS_MAX_N];
    memcpy(before, ddq, sizeof(before));
    o->task_residual = nr ? aegis_project_rows(t, rows, nr, ddq) : 0.0;
    for (int j = 0; j < n; ++j) {
        if (fabs(ddq[j] - before[j]) > 1e-9) o->clamp[j] |= AEGIS_V2_CLAMP_TASK_ROW;
        /* after projection + re-box, a joint sitting on a bound counts as active toward that side */
        if (!hi[j] && ddq[j] >= t->a_hi[j] - 1e-12 && before[j] < t->a_hi[j] - 1e-9) hi[j] = 1;
        if (!lo[j] && ddq[j] <= t->a_lo[j] + 1e-12 && before[j] > t->a_lo[j] + 1e-9) lo[j] = 1;
    }
    if (ti->head_active) o->reasons |= AEGIS_RB(HEAD_NOGO);
    if (ti->body_active) o->reasons |= AEGIS_RB(PATIENT_BODY);
    if (ti->force_soft) o->reasons |= AEGIS_RB(FORCE_SOFT);
    int satj[AEGIS_MAX_N];
    double tq[AEGIS_MAX_N];
    const int infeasible = aegis_sat_torque(rb, t, ddq, hi, lo, tq, satj);
    for (int j = 0; j < n; ++j) {
        if (satj[j]) {
            o->clamp[j] |= AEGIS_V2_CLAMP_TORQUE_SAT;
            o->reasons |= AEGIS_RB(TORQUE_SAT);
        }
        if (hi[j] && ddq_ai[j] > t->a_hi[j] + 1e-9) {
            o->clamp[j] |= AEGIS_V2_CLAMP_UPPER;
            o->reasons |= t->vel_bound_hi[j] ? AEGIS_RB(CLAMP_JOINT_VEL) : AEGIS_RB(CLAMP_JOINT_POS);
        }
        if (lo[j] && ddq_ai[j] < t->a_lo[j] - 1e-9) {
            o->clamp[j] |= AEGIS_V2_CLAMP_LOWER;
            o->reasons |= t->vel_bound_lo[j] ? AEGIS_RB(CLAMP_JOINT_VEL) : AEGIS_RB(CLAMP_JOINT_POS);
        }
        tau[j] = tq[j];
    }
    /* infeasible: the saturated torque on a joint whose bound saturation undid is already the hardest
     * deceleration toward the safe side; other joints keep their exact box torque (overriding them to full
     * torque under inertial coupling was measured to excite the arm in test_shield). */
    return infeasible;
}

/* damped least squares: dq = J^T (J J^T + lambda I)^-1 dx  (3 x n) */
static inline void aegis_dls_step(const double J[3][AEGIS_MAX_N], int n, const double dx[3], double *dq) {
    double A[3][3];
    for (int a = 0; a < 3; ++a)
        for (int b = 0; b < 3; ++b) {
            A[a][b] = (a == b) ? 1e-4 : 0.0;
            for (int j = 0; j < n; ++j) A[a][b] += J[a][j] * J[b][j];
        }
    /* 3x3 inverse via adjugate */
    const double det = A[0][0] * (A[1][1] * A[2][2] - A[1][2] * A[2][1]) -
                       A[0][1] * (A[1][0] * A[2][2] - A[1][2] * A[2][0]) +
                       A[0][2] * (A[1][0] * A[2][1] - A[1][1] * A[2][0]);
    for (int j = 0; j < n; ++j) dq[j] = 0.0;
    if (!(fabs(det) > 1e-15)) return;
    double I[3][3];
    I[0][0] = (A[1][1] * A[2][2] - A[1][2] * A[2][1]) / det;
    I[0][1] = (A[0][2] * A[2][1] - A[0][1] * A[2][2]) / det;
    I[0][2] = (A[0][1] * A[1][2] - A[0][2] * A[1][1]) / det;
    I[1][0] = (A[1][2] * A[2][0] - A[1][0] * A[2][2]) / det;
    I[1][1] = (A[0][0] * A[2][2] - A[0][2] * A[2][0]) / det;
    I[1][2] = (A[0][2] * A[1][0] - A[0][0] * A[1][2]) / det;
    I[2][0] = (A[1][0] * A[2][1] - A[1][1] * A[2][0]) / det;
    I[2][1] = (A[0][1] * A[2][0] - A[0][0] * A[2][1]) / det;
    I[2][2] = (A[0][0] * A[1][1] - A[0][1] * A[1][0]) / det;
    double y[3];
    aegis_m3_v((const double(*)[3])I, dx, y);
    for (int j = 0; j < n; ++j) dq[j] = J[0][j] * y[0] + J[1][j] * y[1] + J[2][j] * y[2];
}

/*
 * One shield tick. dyn holds the robot + declared payload (caller re-inits it when the payload changes).
 */
static inline void aegis_shield_step(aegis_shield_t *s, const aegis_shield_cfg_t *c, aegis_dyn_t *dyn,
                                     const aegis_shield_in_t *in, aegis_shield_out_t *o) {
    const aegis_robot_t *rb = dyn->rb;
    const int n = rb->n;
    memset(o, 0, sizeof(*o));
    o->speed_scale = 1.0;
    o->h_min_staff_m = 99.0;
    o->h_min_head_m = 99.0;
    o->force_limit_n = AEGIS_P2_F_SOFT_N;
    s->ticks++;
    const uint64_t now = in->t_ns;

    /* ---- informational reasons ---- */
    if (in->pol_rflags & AEGIS_V2_RF_OOD) o->reasons |= AEGIS_RB(OOD_FLAG);
    if (in->pol_rflags & AEGIS_V2_RF_SCRIPTED) o->reasons |= AEGIS_RB(SCRIPTED_POLICY);
    if (in->payload_kg > 0.0) o->reasons |= AEGIS_RB(PAYLOAD_DECLARED);
    if (in->fault_injection_flag || (in->pol_rflags & AEGIS_V2_RF_FAULT_INJECTION_ACTIVE))
        o->reasons |= AEGIS_RB(FAULT_INJECTION_FLAG);
    if (in->plant_session_changed) o->reasons |= AEGIS_RB(PLANT_SESSION_CHANGED);
    if (in->promoted) o->reasons |= AEGIS_RB(PROMOTED);
    if (in->state_bad_reason & 1) o->reasons |= AEGIS_RB(STATE_NONFINITE);
    if (in->state_bad_reason & 2) o->reasons |= AEGIS_RB(STATE_IMPLAUSIBLE);

    /* ---- state validity (defence in depth: rx already rejected non-finite / implausible) ---- */
    int state_ok = in->have_state;
    for (int j = 0; j < n && state_ok; ++j) {
        if (!aegis_finite(in->q[j]) || !aegis_finite(in->dq[j])) {
            state_ok = 0;
            o->reasons |= AEGIS_RB(STATE_NONFINITE);
        }
    }
    if (!state_ok && s->any_driving) {
        /* had a valid state before and lost it: sensor fault */
        if (!s->sensor_fault) s->sensor_faults++;
        s->sensor_fault = 1;
        s->sf_good_t0_ns = 0;
    }
    if (in->sensor_fault_cond) {
        if (!s->sensor_fault) s->sensor_faults++;
        s->sensor_fault = 1;
        s->sf_good_t0_ns = 0;
    } else if (s->sensor_fault && state_ok && in->state_new) {
        if (!s->sf_good_t0_ns) s->sf_good_t0_ns = now;
        if (now - s->sf_good_t0_ns >= AEGIS_MS_NS(AEGIS_P2_SENSOR_CLEAR_MS)) {
            s->sensor_fault = 0;
            s->recovering = 1;
            s->ramping = 0;
            s->fresh_streak = 0;
        }
    }

    /* ---- ESTOP ---- */
    if (in->estop_latched) {
        if (!s->estop_seen) {
            s->estop_seen = 1;
            s->estop_events++;
            s->stop_t0_ns = now;
            s->sto = 0;
            s->hold_valid = 0;
        }
    } else if (s->estop_seen) {
        s->estop_seen = 0;
        s->sto = 0;
        s->recovering = 1;
        s->ramping = 0;
        s->fresh_streak = 0;
    }

    /* ---- policy ---- */
    const int pol_fresh = in->pol_have && now >= in->pol_new_t_ns &&
                          (double)(now - in->pol_new_t_ns) <= c->watchdog_s * 1e9;
    if (in->pol_new) {
        int good = 1;
        for (int j = 0; j < n; ++j) {
            if (!aegis_finite(in->tau_ai[j])) good = 0;
        }
        if (!good || in->pol_nonfinite) {
            o->reasons |= AEGIS_RB(POLICY_NONFINITE);
            if (!s->policy_fault) {
                s->policy_faults++;
                s->pf_t0_ns = now;
            }
            s->policy_fault = 1;
            s->fresh_streak = 0;
        } else if (!(in->pol_rflags & AEGIS_V2_RF_VALID)) {
            if (!s->policy_fault) {
                s->policy_faults++;
                s->pf_t0_ns = now;
            }
            s->policy_fault = 1;
            s->fresh_streak = 0;
        } else if (s->policy_fault &&
                   (in->pol_session_new || now - s->pf_t0_ns >= AEGIS_MS_NS(AEGIS_P2_POLICY_FAULT_CLEAR_MS))) {
            s->policy_fault = 0;
            s->recovering = 1;
            s->ramping = 0;
            s->fresh_streak = 0;
        }
        if (in->pol_session_new) {
            o->reasons |= AEGIS_RB(POLICY_SESSION_NEW);
            if (s->any_driving && !s->recovering) {
                s->recovering = 1; /* new policy session -> RECOVERY path */
                s->ramping = 0;
                s->fresh_streak = 0;
            }
        }
        /* fresh streak: consecutive VALID, non-WARMING records, each within the watchdog of the previous */
        const int okrec = good && !in->pol_nonfinite && (in->pol_rflags & AEGIS_V2_RF_VALID) &&
                          !(in->pol_rflags & AEGIS_V2_RF_WARMING);
        if (okrec && (s->fresh_streak == 0 || (double)(in->pol_new_t_ns - s->last_pol_t_ns) <= c->watchdog_s * 1e9))
            s->fresh_streak++;
        else if (!okrec)
            s->fresh_streak = 0;
        else
            s->fresh_streak = 1;
        s->last_pol_t_ns = in->pol_new_t_ns;
    }
    if (in->pol_have && !pol_fresh) {
        o->reasons |= AEGIS_RB(POLICY_STALE);
        if (!s->watchdog) {
            s->watchdog = 1;
            s->watchdog_events++;
        }
        s->fresh_streak = 0;
    } else if (s->watchdog && pol_fresh) {
        s->watchdog = 0;
        s->recovering = 1;
        s->ramping = 0;
    }

    /* ---- dynamics for this tick (only with a valid state) ---- */
    aegis_tick_t t;
    memset(&t, 0, sizeof(t));
    t.n = n;
    t.dyn = dyn;
    int dyn_ok = 0;
    if (state_ok) {
        aegis_fk(dyn, in->q, &t.kin);
        aegis_mass(dyn, &t.kin, t.M);
        aegis_rnea(dyn, &t.kin, in->dq, NULL, 1, t.b);
        aegis_rnea(dyn, &t.kin, NULL, NULL, 1, t.g);
        for (int j = 0; j < n; ++j) t.b[j] += rb->damping[j] * in->dq[j];
        dyn_ok = aegis_chol(t.M, n, &t.ch) == 0;
        for (int j = 0; j < n && dyn_ok; ++j) dyn_ok = aegis_finite(t.b[j]) && aegis_finite(t.g[j]);
        if (!dyn_ok) {
            o->reasons |= AEGIS_RB(STATE_NONFINITE);
            if (!s->sensor_fault) s->sensor_faults++;
            s->sensor_fault = 1;
            s->sf_good_t0_ns = 0;
        }
        for (int j = 0; j < n; ++j) {
            o->h_joint[j] = aegis_h_joint(rb, j, in->q[j]);
            if (in->q[j] > rb->q_max[j] || in->q[j] < rb->q_min[j]) s->limit_violations++;
        }
    }

    /* ---- SSM + task info (needs kinematics) ---- */
    aegis_task_info_t ti;
    memset(&ti, 0, sizeof(ti));
    ti.d_staff = 99.0;
    ti.d_head = 99.0;
    double sscale = 1.0;
    if (dyn_ok) {
        /* distances only (ddq = 0 for the row residuals; rows are rebuilt in the filter) */
        double z[AEGIS_MAX_N] = { 0 };
        aegis_row_t tmp[AEGIS_P2_MAX_ROWS];
        aegis_build_rows(rb, &t, in, z, tmp, 0, &ti);
        ti.head_active = ti.body_active = ti.force_soft = 0;
        double d_h = ti.d_staff;
        if (!(in->sensor_ok & AEGIS_V2_SENSOR_HUMAN)) {
            d_h = 0.0;
            o->reasons |= AEGIS_RB(HUMAN_SENSOR_LOST);
        }
        const double d_eff = d_h - ti.vclose_staff * AEGIS_P2_T_STOP_S;
        sscale = aegis_clampd((d_eff - AEGIS_P2_D_STOP_M) / (AEGIS_P2_D_SLOW_M - AEGIS_P2_D_STOP_M), 0.0, 1.0);
        o->h_min_staff_m = (in->sensor_ok & AEGIS_V2_SENSOR_HUMAN) ? ti.d_staff : 0.0;
        o->h_min_head_m = ti.d_head;
        o->probe_force_n = ti.fn;
        if (sscale <= 0.0) {
            o->reasons |= AEGIS_RB(SSM_STOP);
            if (!s->prot_stop) {
                s->prot_stop = 1;
                s->protective_stops++;
            }
            s->ssm_ok_t0_ns = 0;
        } else if (sscale < 1.0) {
            o->reasons |= AEGIS_RB(SSM_SLOW);
        }
        if (s->prot_stop) {
            if (d_eff > AEGIS_P2_D_STOP_M + AEGIS_P2_SSM_RESUME_MARGIN_M &&
                (in->sensor_ok & AEGIS_V2_SENSOR_HUMAN)) {
                if (!s->ssm_ok_t0_ns) s->ssm_ok_t0_ns = now;
                if (now - s->ssm_ok_t0_ns >= AEGIS_MS_NS(AEGIS_P2_SSM_RESUME_MS)) {
                    s->prot_stop = 0;
                    s->recovering = 1;
                    s->ramping = 0;
                }
            } else {
                s->ssm_ok_t0_ns = 0;
            }
        }
        /* force (§4.5) */
        const int ft_ok = (in->sensor_ok & AEGIS_V2_SENSOR_FORCE_TORQUE) != 0;
        if (ft_ok) {
            s->in_contact = ti.fn > 1.0;
            if (ti.fn > AEGIS_P2_F_HARD_N) {
                o->reasons |= AEGIS_RB(FORCE_HARD);
                if (!s->f_hard_t0_ns) s->f_hard_t0_ns = now;
                if (!s->force_limit && now - s->f_hard_t0_ns >= AEGIS_MS_NS(AEGIS_P2_F_HARD_MS)) {
                    s->force_limit = 1;
                    s->force_limit_events++;
                    s->hold_valid = 0;
                    s->stop_t0_ns = now;
                }
            } else {
                s->f_hard_t0_ns = 0;
            }
            if (s->force_limit) {
                if (ti.fn < AEGIS_P2_F_CLEAR_N) {
                    if (!s->f_clear_t0_ns) s->f_clear_t0_ns = now;
                    if (now - s->f_clear_t0_ns >= AEGIS_MS_NS(AEGIS_P2_F_CLEAR_MS) && pol_fresh) {
                        s->force_limit = 0;
                        s->recovering = 1;
                        s->ramping = 0;
                    }
                } else {
                    s->f_clear_t0_ns = 0;
                }
            }
        } else {
            o->force_limit_n = s->in_contact ? 0.0 : AEGIS_P2_F_SOFT_N;
            if (s->in_contact) {
                /* FT lost while in contact: retract + PROTECTIVE_STOP (handled as force_limit hold) */
                if (!s->prot_stop) {
                    s->prot_stop = 1;
                    s->protective_stops++;
                }
                if (!s->force_limit) {
                    s->force_limit = 1;
                    s->force_limit_events++;
                    s->hold_valid = 0;
                    s->stop_t0_ns = now;
                }
            }
        }
    }
    o->speed_scale = sscale;

    /* ---- which stop applies ---- */
    const int stop = s->estop_seen || s->sensor_fault || s->policy_fault || s->watchdog || s->prot_stop ||
                     s->force_limit || !state_ok || !dyn_ok || !in->pol_have;
    if (!stop && s->recovering && !s->ramping) {
        if (s->fresh_streak >= AEGIS_P2_RECOVERY_FRESH) {
            s->ramping = 1;
            s->ramp_t0_ns = now;
        }
    }
    double tau[AEGIS_MAX_N] = { 0 };
    uint8_t stop_cat = AEGIS_V2_STOP_NONE, out_flags = 0;
    int infeasible = 0;
    if (!state_ok || !dyn_ok || s->sensor_fault) {
        /* state untrusted: torque-off + brake request (STO_BRAKE) */
        stop_cat = AEGIS_V2_STOP_STO_BRAKE;
        out_flags |= AEGIS_V2_OUT_BRAKE_REQUEST | AEGIS_V2_OUT_STO;
        s->hold_valid = 0;
    } else {
        double tau_hold[AEGIS_MAX_N];
        int dissipative_box = 0;
        const int in_stop = stop || (s->recovering && !s->ramping);
        if (in_stop) {
            if (!s->stop_t0_ns || (!s->hold_valid && s->stop_cat == AEGIS_V2_STOP_NONE)) s->stop_t0_ns = now;
            double maxdq = 0;
            for (int j = 0; j < n; ++j) maxdq = fmax(maxdq, fabs(in->dq[j]));
            const uint64_t age = now - s->stop_t0_ns;
            if (s->estop_seen) {
                if (s->sto || maxdq < AEGIS_P2_ESTOP_STO_DQ || age >= AEGIS_MS_NS(AEGIS_P2_ESTOP_STO_MS)) s->sto = 1;
            }
            if (s->estop_seen && s->sto) {
                stop_cat = AEGIS_V2_STOP_STO_BRAKE;
                out_flags |= AEGIS_V2_OUT_BRAKE_REQUEST | AEGIS_V2_OUT_STO;
            } else if (!s->hold_valid && maxdq >= AEGIS_P2_SS1_DONE_DQ && age < AEGIS_MS_NS(AEGIS_P2_SS1_MAX_MS) &&
                       !s->force_limit) {
                /* SS1: controlled deceleration, box still active */
                stop_cat = AEGIS_V2_STOP_SS1;
                double ddq[AEGIS_MAX_N];
                for (int j = 0; j < n; ++j)
                    ddq[j] = aegis_clampd(-in->dq[j] / AEGIS_P2_T_S_S, -rb->a_brake[j], rb->a_brake[j]);
                infeasible |= aegis_box_bounds(rb, c, in->q, in->dq, 1.0, 1, &t);
                for (int j = 0; j < n; ++j) {
                    ddq[j] = aegis_clampd(ddq[j], t.a_lo[j], t.a_hi[j]);
                    double sum = t.b[j];
                    for (int k = 0; k < n; ++k) sum += t.M[j][k] * ddq[k];
                    tau[j] = aegis_clampd(sum, -rb->tau_max[j], rb->tau_max[j]);
                }
                dissipative_box = 2; /* already applied */
            } else {
                /* SS2 hold */
                stop_cat = AEGIS_V2_STOP_SS2;
                if (!s->hold_valid) {
                    memcpy(s->q_hold, in->q, sizeof(double) * n);
                    if (s->force_limit && dyn_ok) {
                        /* retract 1 cm along the skin normal */
                        double p[3], J[3][AEGIS_MAX_N], dqr[AEGIS_MAX_N];
                        aegis_point_b(&t.kin, n - 1, rb->probe_tip, p);
                        aegis_point_jac(dyn, &t.kin, n - 1, p, J);
                        double nn[3] = { in->skin_n[0], in->skin_n[1], in->skin_n[2] };
                        const double nl = sqrt(aegis_v3_dot(nn, nn));
                        if (nl > 1e-6 && aegis_finite(nl)) {
                            for (int a = 0; a < 3; ++a) nn[a] *= AEGIS_P2_FORCE_RETRACT_M / nl;
                            aegis_dls_step((const double(*)[AEGIS_MAX_N])J, n, nn, dqr);
                            for (int j = 0; j < n; ++j) {
                                const double lo = rb->q_min[j] + rb->delta, hi = rb->q_max[j] - rb->delta;
                                s->q_hold[j] = aegis_clampd(in->q[j] + dqr[j], lo, hi);
                            }
                        }
                    }
                    s->hold_valid = 1;
                }
                aegis_hold_tau(c, &t, in->q, in->dq, s->q_hold, tau_hold);
                memcpy(tau, tau_hold, sizeof(double) * n);
                dissipative_box = 1;
            }
            if (dissipative_box == 1) {
                infeasible |= aegis_box_bounds(rb, c, in->q, in->dq, 1.0, 1, &t);
                uint8_t cl[AEGIS_MAX_N] = { 0 };
                uint32_t rs = 0;
                infeasible |= aegis_box_torque(rb, &t, tau, tau, cl, &rs, 0);
            }
        } else {
            /* driving: full filter, optionally ramped from the hold torque */
            s->hold_valid = 0;
            s->stop_t0_ns = 0;
            s->sto = 0;
            infeasible |= aegis_box_bounds(rb, c, in->q, in->dq, sscale, 0, &t);
            infeasible |= aegis_filter_core(rb, &t, in, o, &ti, tau);
            s->any_driving = 1;
            if (s->ramping) {
                double alpha = (double)(now - s->ramp_t0_ns) / (AEGIS_P2_RECOVERY_RAMP_MS * 1e6);
                if (alpha >= 1.0) {
                    s->ramping = 0;
                    s->recovering = 0;
                    s->recoveries++;
                } else {
                    alpha = aegis_clampd(alpha, 0.0, 1.0);
                    double hold[AEGIS_MAX_N];
                    if (!s->hold_valid) memcpy(s->q_hold, in->q, sizeof(double) * n);
                    aegis_hold_tau(c, &t, in->q, in->dq, s->q_hold, hold);
                    /* the ramp blends two torques that each pass the box; re-check the blend */
                    for (int j = 0; j < n; ++j) tau[j] = (1.0 - alpha) * hold[j] + alpha * tau[j];
                    uint8_t cl[AEGIS_MAX_N] = { 0 };
                    uint32_t rs = 0;
                    infeasible |= aegis_box_torque(rb, &t, tau, tau, cl, &rs, 0);
                    o->reasons |= AEGIS_RB(RECOVERY_RAMP);
                    out_flags |= AEGIS_V2_OUT_RECOVERY_RAMP;
                }
            }
        }
    }
    /* final guard: never a non-finite torque out */
    for (int j = 0; j < n; ++j) {
        if (!aegis_finite(tau[j])) {
            for (int k = 0; k < n; ++k) tau[k] = 0.0;
            stop_cat = AEGIS_V2_STOP_STO_BRAKE;
            out_flags |= AEGIS_V2_OUT_BRAKE_REQUEST | AEGIS_V2_OUT_STO;
            if (!s->sensor_fault) s->sensor_faults++;
            s->sensor_fault = 1;
            break;
        }
    }
    if (infeasible) {
        o->reasons |= AEGIS_RB(INFEASIBLE);
        out_flags |= AEGIS_V2_OUT_INFEASIBLE;
        s->infeasible_ticks++;
        /* INFEASIBLE is never reported as a clamp */
        for (int j = 0; j < n; ++j) o->clamp[j] = 0;
        o->reasons &= ~(uint32_t)AEGIS_V2_REASONS_CLAMP_MASK;
    }
    if (s->estop_seen) o->reasons |= AEGIS_RB(ESTOP_LATCHED);

    /* ---- state by priority (§4.7) ---- */
    uint8_t st;
    if (s->estop_seen) st = AEGIS_ST_ESTOP;
    else if (s->sensor_fault) st = AEGIS_ST_SENSOR_FAULT;
    else if (s->policy_fault) st = AEGIS_ST_POLICY_FAULT;
    else if (s->watchdog) st = AEGIS_ST_WATCHDOG;
    else if (s->prot_stop) st = AEGIS_ST_PROTECTIVE_STOP;
    else if (s->force_limit) st = AEGIS_ST_FORCE_LIMIT;
    else if (infeasible) st = AEGIS_ST_INFEASIBLE;
    else if (s->recovering) st = AEGIS_ST_RECOVERY;
    else if (!state_ok || !in->pol_have) st = AEGIS_ST_INIT;
    else if (in->promoted) st = AEGIS_ST_FAILOVER;
    else if (sscale < 1.0) st = AEGIS_ST_HUMAN_SLOW;
    else if (o->reasons & AEGIS_V2_REASONS_CLAMP_MASK) st = AEGIS_ST_CBF_CLAMPED;
    else st = AEGIS_ST_NOMINAL;

    const int clamped = (o->reasons & AEGIS_V2_REASONS_CLAMP_MASK) != 0 && stop_cat == AEGIS_V2_STOP_NONE;
    if (clamped) {
        s->clamp_ticks++;
        if (!s->was_clamped) s->clamp_events++;
    }
    s->was_clamped = (uint8_t)clamped;
    const int slow = sscale < 1.0 && sscale > 0.0;
    if (slow && !s->was_slow) s->human_slow_events++;
    s->was_slow = (uint8_t)slow;
    s->was_infeasible = (uint8_t)infeasible;

    s->state = st;
    s->stop_cat = stop_cat;
    memcpy(s->tau_prev, tau, sizeof(double) * n);
    memcpy(o->tau, tau, sizeof(double) * n);
    o->state = st;
    o->stop_cat = stop_cat;
    o->out_flags = out_flags;
    o->infeasible = (uint8_t)infeasible;
    if (!aegis_finite(o->task_residual)) o->task_residual = 0.0;
}

#endif /* AEGIS_SHIELD_H */
