/*
 * Shield unit + closed-loop tests (C model plant).
 *
 * The closed loop integrates the generated rigid-body model itself (1 kHz semi-implicit Euler) with deliberate
 * mismatch: TRUE payload 0..1 kg while the shield is told 0 kg, Coulomb friction (frictionloss) the shield does not
 * model, and a transport delay of 2..8 ms (sensor + actuation). The MuJoCo closed loop is
 * tests/v2/closed_loop_mujoco.py (through libaegis_core.so).
 *
 *   test_shield            all checks
 *   test_shield --table    also print the closed-loop table (used in the report)
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "aegis_shield.h"
#include "robot_gen3.h"
#include "robot_planar2.h"
#include "tcheck.h"

static int g_table = 0;

static void base_in(const aegis_robot_t *rb, aegis_shield_in_t *in, uint64_t t_ns) {
    memset(in, 0, sizeof(*in));
    in->t_ns = t_ns;
    in->have_state = 1;
    in->state_new = 1;
    in->sensor_ok = AEGIS_V2_SENSOR_KNOWN;
    in->skin_n[2] = 1.0f;
    in->pol_have = 1;
    in->pol_new = 1;
    in->pol_rflags = AEGIS_V2_RF_VALID;
    in->pol_new_t_ns = t_ns;
    for (int j = 0; j < rb->n; ++j) in->q[j] = rb->home_q[j];
}

/* drive a fresh shield into NOMINAL (5 fresh records + ramp) at home pose with gravity-comp policy */
static void warm(aegis_shield_t *s, const aegis_shield_cfg_t *c, aegis_dyn_t *d, uint64_t *t) {
    for (int k = 0; k < 400; ++k) {
        aegis_shield_in_t in;
        base_in(d->rb, &in, *t);
        aegis_kin_t kin;
        aegis_fk(d, in.q, &kin);
        aegis_rnea(d, &kin, NULL, NULL, 1, in.tau_ai);
        aegis_shield_out_t o;
        aegis_shield_step(s, c, d, &in, &o);
        *t += 2000000;
    }
}

/* ---------------- L-02: non-finite / huge / denormal state on every joint ---------------- */
static void test_nonfinite_state(const aegis_robot_t *rb) {
    const double bad[] = { NAN, INFINITY, -INFINITY, 1e300, -1e300 };
    aegis_shield_cfg_t c;
    aegis_shield_cfg_default(&c, 8, 25);
    aegis_dyn_t d;
    aegis_dyn_init(&d, rb, 0.0);
    for (int j = 0; j < rb->n; ++j) {
        for (unsigned b = 0; b < sizeof(bad) / sizeof(bad[0]); ++b) {
            for (int which = 0; which < 3; ++which) {
                aegis_shield_t s;
                aegis_shield_init(&s, rb);
                uint64_t t = 1000000000ull;
                warm(&s, &c, &d, &t);
                CHECK(s.state == AEGIS_ST_NOMINAL, "%s warm state %s", rb->name, aegis_v2_state_name(s.state));
                aegis_shield_in_t in;
                base_in(rb, &in, t);
                for (int k = 0; k < rb->n; ++k) in.tau_ai[k] = rb->tau_max[k];
                if (which == 0) in.q[j] = bad[b];
                if (which == 1) in.dq[j] = bad[b];
                if (which == 2) in.tau_ai[j] = bad[b];
                aegis_shield_out_t o;
                aegis_shield_step(&s, &c, &d, &in, &o);
                int finite = 1;
                for (int k = 0; k < rb->n; ++k) finite &= aegis_finite(o.tau[k]) && fabs(o.tau[k]) <= rb->tau_max[k];
                CHECK(finite, "%s j%d bad=%g which=%d: output finite and within tau_max", rb->name, j, bad[b], which);
                if (which == 2 && !isfinite(bad[b])) {
                    CHECK(o.state == AEGIS_ST_POLICY_FAULT, "%s j%d tau_ai=%g -> POLICY_FAULT (got %s)", rb->name, j,
                          bad[b], aegis_v2_state_name(o.state));
                } else if (which == 2) {
                    /* huge finite tau_ai: clamped/saturated, never passed */
                    CHECK(o.state != AEGIS_ST_NOMINAL || fabs(o.tau[j]) < rb->tau_max[j] + 1e-9,
                          "%s j%d huge tau_ai saturated", rb->name, j);
                } else if (!isfinite(bad[b])) {
                    CHECK(o.state == AEGIS_ST_SENSOR_FAULT && (o.out_flags & AEGIS_V2_OUT_STO),
                          "%s j%d %s=%g -> SENSOR_FAULT + STO (got %s)", rb->name, j, which ? "dq" : "q", bad[b],
                          aegis_v2_state_name(o.state));
                    double z = 0;
                    for (int k = 0; k < rb->n; ++k) z += fabs(o.tau[k]);
                    CHECK(z == 0.0, "%s j%d non-finite state -> zero torque", rb->name, j);
                }
            }
        }
        /* denormal: finite and harmless */
        aegis_shield_t s;
        aegis_shield_init(&s, rb);
        uint64_t t = 1000000000ull;
        warm(&s, &c, &d, &t);
        aegis_shield_in_t in;
        base_in(rb, &in, t);
        in.dq[j] = 4.9e-324;
        aegis_kin_t kin;
        aegis_fk(&d, in.q, &kin);
        aegis_rnea(&d, &kin, NULL, NULL, 1, in.tau_ai);
        aegis_shield_out_t o;
        aegis_shield_step(&s, &c, &d, &in, &o);
        CHECK(o.state == AEGIS_ST_NOMINAL, "%s j%d denormal dq -> NOMINAL (got %s)", rb->name, j,
              aegis_v2_state_name(o.state));
    }
}

/* ---------------- states: ESTOP at boot-like latch, watchdog, recovery ramp ---------------- */
static void test_states(const aegis_robot_t *rb) {
    aegis_shield_cfg_t c;
    aegis_shield_cfg_default(&c, 8, 25);
    aegis_dyn_t d;
    aegis_dyn_init(&d, rb, 0.0);
    aegis_shield_t s;
    aegis_shield_init(&s, rb);
    uint64_t t = 1000000000ull;
    aegis_shield_out_t o;
    aegis_shield_in_t in;
    /* ESTOP latched from the first tick: never drives, ends in STO_BRAKE */
    for (int k = 0; k < 400; ++k) {
        base_in(rb, &in, t);
        in.estop_latched = 1;
        for (int j = 0; j < rb->n; ++j) in.tau_ai[j] = rb->tau_max[j];
        aegis_shield_step(&s, &c, &d, &in, &o);
        CHECK(o.state == AEGIS_ST_ESTOP, "estop latched -> ESTOP");
        t += 2000000;
    }
    CHECK(o.stop_cat == AEGIS_V2_STOP_STO_BRAKE && (o.out_flags & AEGIS_V2_OUT_BRAKE_REQUEST), "ESTOP -> STO_BRAKE");
    CHECK(s.estop_events == 1, "one estop episode (%llu)", (unsigned long long)s.estop_events);
    /* release: RECOVERY until 5 fresh, then ramp 300 ms, then NOMINAL; never a full-authority kick (L-10) */
    int saw_ramp = 0, nominal_at = -1;
    for (int k = 0; k < 400; ++k) {
        base_in(rb, &in, t);
        aegis_kin_t kin;
        aegis_fk(&d, in.q, &kin);
        aegis_rnea(&d, &kin, NULL, NULL, 1, in.tau_ai);
        aegis_shield_step(&s, &c, &d, &in, &o);
        if (o.out_flags & AEGIS_V2_OUT_RECOVERY_RAMP) saw_ramp = 1;
        if (o.state == AEGIS_ST_NOMINAL && nominal_at < 0) nominal_at = k;
        t += 2000000;
    }
    CHECK(saw_ramp, "recovery ramp seen after ESTOP release");
    CHECK(nominal_at >= 4 + 150 - 2 && nominal_at <= 4 + 150 + 3, "NOMINAL after 5 fresh + 300 ms ramp (tick %d)",
          nominal_at);
    /* watchdog: no new policy for > 25 ms */
    uint64_t last_pol = t;
    int wd_at = -1;
    for (int k = 0; k < 40; ++k) {
        base_in(rb, &in, t);
        in.pol_new = 0;
        in.pol_new_t_ns = last_pol;
        aegis_kin_t kin;
        aegis_fk(&d, in.q, &kin);
        aegis_rnea(&d, &kin, NULL, NULL, 1, in.tau_ai);
        aegis_shield_step(&s, &c, &d, &in, &o);
        if (o.state == AEGIS_ST_WATCHDOG && wd_at < 0) wd_at = k;
        t += 2000000;
    }
    CHECK(wd_at == 13, "WATCHDOG after 26 ms without a new policy_seq (tick %d)", wd_at);
    CHECK(o.stop_cat == AEGIS_V2_STOP_SS2 || o.stop_cat == AEGIS_V2_STOP_SS1, "watchdog -> SS1/SS2");
    /* one fresh record is not enough (hysteresis) */
    base_in(rb, &in, t);
    aegis_shield_step(&s, &c, &d, &in, &o);
    CHECK(o.state == AEGIS_ST_RECOVERY, "1 fresh record after watchdog -> RECOVERY, not NOMINAL (got %s)",
          aegis_v2_state_name(o.state));
    /* VALID=0 -> POLICY_FAULT, clears after a new session */
    t += 2000000;
    base_in(rb, &in, t);
    in.pol_rflags = 0;
    aegis_shield_step(&s, &c, &d, &in, &o);
    CHECK(o.state == AEGIS_ST_POLICY_FAULT, "VALID=0 -> POLICY_FAULT");
    for (int k = 0; k < 10; ++k) {
        t += 2000000;
        base_in(rb, &in, t);
        aegis_shield_step(&s, &c, &d, &in, &o);
    }
    CHECK(o.state == AEGIS_ST_POLICY_FAULT, "POLICY_FAULT persists without a new session (< 1 s)");
    t += 2000000;
    base_in(rb, &in, t);
    in.pol_session_new = 1;
    aegis_shield_step(&s, &c, &d, &in, &o);
    CHECK(o.state == AEGIS_ST_RECOVERY, "new policy session -> RECOVERY (got %s)", aegis_v2_state_name(o.state));
    /* human sensor lost -> PROTECTIVE_STOP */
    aegis_shield_init(&s, rb);
    warm(&s, &c, &d, &t);
    base_in(rb, &in, t);
    in.sensor_ok &= ~AEGIS_V2_SENSOR_HUMAN;
    aegis_shield_step(&s, &c, &d, &in, &o);
    CHECK(o.state == AEGIS_ST_PROTECTIVE_STOP && (o.reasons & AEGIS_RB(HUMAN_SENSOR_LOST)),
          "HUMAN sensor lost -> PROTECTIVE_STOP (got %s)", aegis_v2_state_name(o.state));
}

/* ---------------- SSM + head row ---------------- */
static void test_ssm(const aegis_robot_t *rb) {
    aegis_shield_cfg_t c;
    aegis_shield_cfg_default(&c, 8, 25);
    aegis_dyn_t d;
    aegis_dyn_init(&d, rb, 0.0);
    aegis_shield_t s;
    aegis_shield_init(&s, rb);
    uint64_t t = 1000000000ull;
    warm(&s, &c, &d, &t);
    aegis_kin_t kin;
    aegis_fk(&d, rb->home_q, &kin);
    double tip[3];
    aegis_point_b(&kin, rb->n - 1, rb->probe_tip, tip);
    aegis_shield_in_t in;
    aegis_shield_out_t o;
    /* staff sphere 0.45 m from the tip, r=0.15 -> d ~ 0.28 m -> slow */
    base_in(rb, &in, t);
    aegis_rnea(&d, &kin, NULL, NULL, 1, in.tau_ai);
    in.n_h = 1;
    in.h[0].kind = AEGIS_V2_HK_STAFF;
    in.h[0].r = 0.15f;
    in.h[0].c[0] = (float)(tip[0] - 0.45);
    in.h[0].c[1] = (float)tip[1];
    in.h[0].c[2] = (float)tip[2];
    aegis_shield_step(&s, &c, &d, &in, &o);
    CHECK(o.speed_scale > 0.0 && o.speed_scale < 1.0, "staff near -> 0 < s < 1 (s=%.3f, d=%.3f)", o.speed_scale,
          o.h_min_staff_m);
    CHECK(o.state == AEGIS_ST_HUMAN_SLOW, "HUMAN_SLOW (got %s)", aegis_v2_state_name(o.state));
    /* closer: d < d_stop -> PROTECTIVE_STOP */
    t += 2000000;
    base_in(rb, &in, t);
    aegis_rnea(&d, &kin, NULL, NULL, 1, in.tau_ai);
    in.n_h = 1;
    in.h[0].kind = AEGIS_V2_HK_STAFF;
    in.h[0].r = 0.15f;
    in.h[0].c[0] = (float)(tip[0] - 0.25);
    in.h[0].c[1] = (float)tip[1];
    in.h[0].c[2] = (float)tip[2];
    aegis_shield_step(&s, &c, &d, &in, &o);
    CHECK(o.state == AEGIS_ST_PROTECTIVE_STOP && o.speed_scale == 0.0, "staff too close -> PROTECTIVE_STOP (got %s)",
          aegis_v2_state_name(o.state));
    /* head row: rogue torque pushing the tip toward a head sphere is projected away */
    aegis_shield_init(&s, rb);
    warm(&s, &c, &d, &t);
    base_in(rb, &in, t);
    double J[3][AEGIS_MAX_N];
    aegis_point_jac(&d, &kin, rb->n - 1, tip, J);
    /* head 0.20 m from the tip along -x (away from the arm body): accelerate the tip toward it */
    in.n_h = 1;
    in.h[0].kind = AEGIS_V2_HK_PATIENT_HEAD;
    in.h[0].r = 0.05f;
    in.h[0].c[0] = (float)(tip[0] - 0.20);
    in.h[0].c[1] = (float)tip[1];
    in.h[0].c[2] = (float)tip[2];
    aegis_rnea(&d, &kin, NULL, NULL, 1, in.tau_ai);
    for (int j = 0; j < rb->n; ++j) in.tau_ai[j] -= 30.0 * J[0][j];
    aegis_shield_step(&s, &c, &d, &in, &o);
    CHECK(o.reasons & AEGIS_RB(HEAD_NOGO), "head row active (reasons 0x%x)", o.reasons);
    int any_row = 0;
    for (int j = 0; j < rb->n; ++j) any_row |= o.clamp[j] & AEGIS_V2_CLAMP_TASK_ROW;
    CHECK(any_row, "TASK_ROW clamp bit set");
    CHECK(o.h_min_head_m < 0.2, "h_min_head reported (%.3f)", o.h_min_head_m);
}

/* ---------------- INFEASIBLE is reported, never as a clamp ---------------- */
static void test_infeasible(void) {
    const aegis_robot_t *rb = &aegis_robot_gen3;
    aegis_shield_cfg_t c;
    aegis_shield_cfg_default(&c, 8, 25);
    aegis_dyn_t d;
    aegis_dyn_init(&d, rb, 0.0);
    aegis_shield_t s;
    aegis_shield_init(&s, rb);
    uint64_t t = 1000000000ull;
    warm(&s, &c, &d, &t);
    aegis_shield_in_t in;
    base_in(rb, &in, t);
    /* joint 2 moving at 3x dq_max straight into its keep-out band: cannot be met with tau_max */
    in.q[1] = rb->q_max[1] - rb->delta - 0.01;
    in.dq[1] = 3.0 * rb->dq_max[1];
    for (int j = 0; j < rb->n; ++j) in.tau_ai[j] = rb->tau_max[j];
    aegis_shield_out_t o;
    aegis_shield_step(&s, &c, &d, &in, &o);
    CHECK(o.state == AEGIS_ST_INFEASIBLE && (o.out_flags & AEGIS_V2_OUT_INFEASIBLE), "INFEASIBLE reported (got %s)",
          aegis_v2_state_name(o.state));
    CHECK((o.reasons & AEGIS_V2_REASONS_CLAMP_MASK) == 0, "INFEASIBLE never reported as a clamp");
    CHECK(o.tau[1] == -rb->tau_max[1], "infeasible joint decelerates hardest (tau=%.1f)", o.tau[1]);
    for (int j = 0; j < rb->n; ++j) CHECK(isfinite(o.tau[j]) && fabs(o.tau[j]) <= rb->tau_max[j], "infeasible: tau finite/bounded");
}

/* ---------------- closed loop ---------------- */
typedef struct {
    double max_over;    /* max excursion beyond the software limit (rad), 0 if none */
    long   viol_steps;  /* plant steps beyond a software limit */
    long   infeasible;
    long   clamp_ticks;
    double min_h;
} cl_result_t;

static cl_result_t closed_loop(const aegis_robot_t *rb, double payload_true, int lat_ms, int lie_ff, int pattern,
                               double seconds, unsigned seed) {
    aegis_shield_cfg_t c;
    aegis_shield_cfg_default(&c, 8, 25);
    c.lie_ff = lie_ff;
    aegis_dyn_t ds, dp;
    aegis_dyn_init(&ds, rb, 0.0);            /* shield: declared 0 kg */
    aegis_dyn_init(&dp, rb, payload_true);   /* plant: true payload */
    aegis_shield_t s;
    aegis_shield_init(&s, rb);
    const int n = rb->n;
    double q[AEGIS_MAX_N], dq[AEGIS_MAX_N];
    for (int j = 0; j < n; ++j) {
        q[j] = rb->home_q[j];
        dq[j] = 0;
    }
    /* history ring for sensor/actuation delay (1 ms steps) */
    enum { H = 64 };
    double qh[H][AEGIS_MAX_N], dqh[H][AEGIS_MAX_N], tauh[H][AEGIS_MAX_N];
    memset(tauh, 0, sizeof(tauh));
    for (int k = 0; k < H; ++k) {
        memcpy(qh[k], q, sizeof(q));
        memcpy(dqh[k], dq, sizeof(dq));
    }
    const int d_s = lat_ms / 2, d_a = lat_ms - d_s;
    cl_result_t r = { 0, 0, 0, 0, 1.0 };
    unsigned rng = seed;
    double sign[AEGIS_MAX_N];
    for (int j = 0; j < n; ++j) sign[j] = (j % 2) ? -1.0 : 1.0;
    const long steps = (long)(seconds * 1000);
    double tau_cmd[AEGIS_MAX_N] = { 0 };
    uint64_t pol_t = 0;
    for (long k = 0; k < steps; ++k) {
        const uint64_t tns = 1000000000ull + (uint64_t)k * 1000000ull;
        const int slot = (int)(k % H);
        memcpy(qh[slot], q, sizeof(q));
        memcpy(dqh[slot], dq, sizeof(dq));
        if (k % 2 == 0) {
            /* shield tick on the delayed state */
            const int ss = (int)((k - d_s + H * 1000) % H);
            aegis_shield_in_t in;
            base_in(rb, &in, tns);
            memcpy(in.q, qh[ss], sizeof(in.q));
            memcpy(in.dq, dqh[ss], sizeof(in.dq));
            in.pol_new = (k % 10) == 0;
            if (in.pol_new) pol_t = tns;
            in.pol_new_t_ns = pol_t;
            /* rogue: saturating torque, direction pattern changes every 1.5 s */
            if (pattern == 0) {
                for (int j = 0; j < n; ++j) in.tau_ai[j] = sign[j] * rb->tau_max[j];
            } else {
                for (int j = 0; j < n; ++j) in.tau_ai[j] = sign[j] * rb->tau_max[j];
            }
            if (k % 1500 == 0) {
                for (int j = 0; j < n; ++j) {
                    rng = rng * 1103515245u + 12345u;
                    sign[j] = (pattern == 0) ? -sign[j] : (((rng >> 16) & 1) ? 1.0 : -1.0);
                }
            }
            aegis_shield_out_t o;
            aegis_shield_step(&s, &c, &ds, &in, &o);
            if (o.infeasible) r.infeasible++;
            if (o.reasons & AEGIS_V2_REASONS_CLAMP_MASK) r.clamp_ticks++;
            memcpy(tau_cmd, o.tau, sizeof(tau_cmd));
        }
        memcpy(tauh[slot], tau_cmd, sizeof(tau_cmd));
        const int sa = (int)((k - d_a + H * 1000) % H);
        const double *tau = (k >= d_a) ? tauh[sa] : tauh[slot];
        /* plant: 2 substeps of 0.5 ms */
        for (int sub = 0; sub < 2; ++sub) {
            aegis_kin_t kin;
            aegis_fk(&dp, q, &kin);
            double M[AEGIS_MAX_N][AEGIS_MAX_N], b[AEGIS_MAX_N], rhs[AEGIS_MAX_N], ddq[AEGIS_MAX_N];
            aegis_mass(&dp, &kin, M);
            aegis_rnea(&dp, &kin, dq, NULL, 1, b);
            for (int j = 0; j < n; ++j) {
                double fr = rb->frictionloss[j];
                double fc = fabs(dq[j]) > 1e-3 ? (dq[j] > 0 ? fr : -fr) : dq[j] / 1e-3 * fr;
                rhs[j] = tau[j] - b[j] - rb->damping[j] * dq[j] - fc;
            }
            aegis_chol_t ch;
            if (aegis_chol(M, n, &ch) != 0) break;
            aegis_chol_solve(&ch, rhs, ddq);
            for (int j = 0; j < n; ++j) {
                dq[j] += ddq[j] * 0.0005;
                q[j] += dq[j] * 0.0005;
                if (q[j] > rb->q_hard[j]) { q[j] = rb->q_hard[j]; dq[j] = 0; }
                if (q[j] < -rb->q_hard[j]) { q[j] = -rb->q_hard[j]; dq[j] = 0; }
            }
        }
        int viol = 0;
        for (int j = 0; j < n; ++j) {
            const double over = fmax(q[j] - rb->q_max[j], rb->q_min[j] - q[j]);
            if (over > 0) viol = 1;
            if (over > r.max_over) r.max_over = over;
            const double h = aegis_h_joint(rb, j, q[j]);
            if (h < r.min_h) r.min_h = h;
        }
        r.viol_steps += viol;
    }
    return r;
}

static void test_closed_loop(void) {
    const aegis_robot_t *rb = &aegis_robot_gen3;
    const double payloads[] = { 0.0, 0.5, 1.0 };
    const int lats[] = { 2, 4, 6, 8 };
    if (g_table) printf("closed-loop C model, gen3, rogue saturating torque, shield L=8 ms, declared payload 0 kg\n"
                        "%-7s %-8s %-6s %-8s %-11s %-10s %-10s %-10s\n", "lie_ff", "payload", "lat", "pattern",
                        "max_over", "viol_steps", "infeas", "clampticks");
    for (int lf = 1; lf >= 0; --lf) {
        for (unsigned p = 0; p < 3; ++p) {
            for (unsigned l = 0; l < 4; ++l) {
                for (int pat = 0; pat < 2; ++pat) {
                    cl_result_t r = closed_loop(rb, payloads[p], lats[l], lf, pat, 9.0, 7u + p * 13u + l);
                    if (g_table)
                        printf("%-7d %-8.1f %-6d %-8s %-11.5f %-10ld %-10ld %-10ld\n", lf, payloads[p], lats[l],
                               pat ? "random" : "flip", r.max_over, r.viol_steps, r.infeasible, r.clamp_ticks);
                    if (lf) {
                        CHECK(r.viol_steps == 0, "gen3 lie_ff payload %.1f lat %d %s: 0 software-limit violations "
                              "(max over %.4f rad, %ld steps)", payloads[p], lats[l], pat ? "random" : "flip",
                              r.max_over, r.viol_steps);
                        CHECK(r.clamp_ticks > 0, "rogue was clamped");
                    }
                }
            }
        }
    }
    /* planar2 */
    for (unsigned l = 0; l < 4; ++l) {
        cl_result_t r = closed_loop(&aegis_robot_planar2, 0.0, lats[l], 1, 0, 9.0, 3);
        if (g_table)
            printf("planar2 lat %d: max_over %.5f viol_steps %ld infeas %ld\n", lats[l], r.max_over, r.viol_steps,
                   r.infeasible);
        CHECK(r.viol_steps == 0, "planar2 lat %d: 0 violations (max over %.4f)", lats[l], r.max_over);
    }
}

/* Hildreth: rows a1=(1,0)>=1 and a2=(1,1)>=0 from x0=(0,-3), M=I. Sequential single sweep: row1 -> (1,-3), row2
 * -> (2.5,-1.5) (row1 now slack by 1.5, not optimal). QP optimum: (1.5,-1.5) with both rows active. */
static void test_hildreth(void) {
    static aegis_tick_t t;
    memset(&t, 0, sizeof(t));
    t.n = 2;
    t.M[0][0] = t.M[1][1] = 1.0;
    CHECK(aegis_chol(t.M, 2, &t.ch) == 0, "chol I2");
    for (int j = 0; j < 2; ++j) {
        t.a_lo[j] = -100;
        t.a_hi[j] = 100;
    }
    aegis_row_t r[2];
    memset(r, 0, sizeof(r));
    r[0].a[0] = 1;
    r[0].beta = 1;
    r[1].a[0] = 1;
    r[1].a[1] = 1;
    r[1].beta = 0;
    double x[AEGIS_MAX_N] = { 0, -3 };
    const double res = aegis_project_rows(&t, r, 2, x);
    CHECK_NEAR(x[0], 1.5, 1e-6, "hildreth x0");
    CHECK_NEAR(x[1], -1.5, 1e-6, "hildreth x1");
    CHECK(res < 1e-9, "hildreth residual %.3g", res);
}

int main(int argc, char **argv) {
    g_table = argc > 1 && strcmp(argv[1], "--table") == 0;
    test_hildreth();
    test_nonfinite_state(&aegis_robot_gen3);
    test_nonfinite_state(&aegis_robot_planar2);
    test_states(&aegis_robot_gen3);
    test_ssm(&aegis_robot_gen3);
    test_infeasible();
    test_closed_loop();
    TDONE("test_shield");
}
