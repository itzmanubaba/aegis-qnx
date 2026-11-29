/*
 * Host unit tests for the shared CBF safety law (cbf_filter.h) and CRC32 / wire layout.
 * Build + run: make -C qnx_target test
 *
 * The closed-loop section integrates the same 2-DOF plant as host_sim (RK4) under
 * rogue torque, random policies, failover command holds and watchdog freezes and
 * asserts that no joint ever leaves [q_min, q_max].
 */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cbf_filter.h"
#include "protocol.h"

static int g_fail = 0;
static int g_pass = 0;

#define CHECK(cond, ...)                                                          \
    do {                                                                          \
        if (cond) {                                                               \
            g_pass++;                                                             \
        } else {                                                                  \
            g_fail++;                                                             \
            printf("  FAIL %s:%d: ", __FILE__, __LINE__);                         \
            printf(__VA_ARGS__);                                                  \
            printf("\n");                                                         \
        }                                                                         \
    } while (0)

static const aegis_cbf_params_t *P = &AEGIS_CBF_DEFAULT;

/* ---------------------------------------------------------------- CRC32 */
static void test_crc32(void) {
    printf("[crc32] known-answer vectors + wire layout\n");
    CHECK(aegis_crc32("123456789", 9) == 0xCBF43926u, "CRC32('123456789') = 0x%08X",
          aegis_crc32("123456789", 9));
    CHECK(aegis_crc32("", 0) == 0x00000000u, "CRC32('') must be 0");
    CHECK(aegis_crc32("The quick brown fox jumps over the lazy dog", 43) == 0x414FA339u,
          "CRC32(fox) mismatch");

    /* Fixed packet; expected CRC cross-checked by host_sim/tests/test_protocol_sync.py */
    aegis_plant_packet_t pkt;
    memset(&pkt, 0, sizeof(pkt));
    pkt.magic = AEGIS_MAGIC;
    pkt.version = AEGIS_PROTO_VERSION;
    pkt.flags = AEGIS_FLAG_POLICY_VALID;
    pkt.seq = 42;
    pkt.host_timestamp_ns = 123456789ULL;
    pkt.q[0] = 0.5f; pkt.q[1] = -0.25f;
    pkt.dq[0] = 1.0f; pkt.dq[1] = -1.0f;
    pkt.tau_ai[0] = 80.0f; pkt.tau_ai[1] = 60.0f;
    uint32_t crc = aegis_crc32(&pkt, offsetof(aegis_plant_packet_t, crc32));
    printf("  reference plant packet CRC32 = 0x%08X\n", crc);
    CHECK(crc == 0xCDBDCF71u, "C CRC32 must equal Python zlib.crc32 (got 0x%08X)", crc);

    /* Single-bit corruption is always detected. */
    uint8_t raw[sizeof(pkt)];
    memcpy(raw, &pkt, sizeof(pkt));
    int detected = 0;
    for (size_t byte = 0; byte < offsetof(aegis_plant_packet_t, crc32); ++byte) {
        for (int bit = 0; bit < 8; ++bit) {
            raw[byte] ^= (uint8_t)(1u << bit);
            detected += aegis_crc32(raw, offsetof(aegis_plant_packet_t, crc32)) != crc;
            raw[byte] ^= (uint8_t)(1u << bit);
        }
    }
    CHECK(detected == 48 * 8, "single-bit flips detected %d/384", detected);

    CHECK(sizeof(aegis_plant_packet_t) == 56, "plant packet size %zu", sizeof(aegis_plant_packet_t));
    CHECK(sizeof(aegis_cmd_packet_t) == 56, "cmd packet size %zu", sizeof(aegis_cmd_packet_t));
    CHECK(offsetof(aegis_plant_packet_t, q) == 24, "plant q offset");
    CHECK(offsetof(aegis_cmd_packet_t, tau_safe) == 24, "cmd tau_safe offset");
    CHECK(offsetof(aegis_cmd_packet_t, active_role) == 40, "cmd active_role offset");
}

/* ---------------------------------------------------------------- static filter properties */
static void test_torque_saturation(void) {
    printf("[cbf] torque saturation\n");
    float q[2] = { 0.0f, 0.0f }, dq[2] = { 0.0f, 0.0f }, out[2], m[2];
    float big[2] = { 80.0f, 60.0f };
    uint32_t mask = aegis_cbf_filter(P, q, dq, big, out, m);
    CHECK(out[0] <= P->tau_max[0] + 1e-6f && out[0] > 0.0f, "j0 +80 -> %.3f (max %.1f)", out[0], P->tau_max[0]);
    CHECK(out[1] <= P->tau_max[1] + 1e-6f && out[1] > 0.0f, "j1 +60 -> %.3f (max %.1f)", out[1], P->tau_max[1]);
    CHECK(mask & AEGIS_CBF_MASK(AEGIS_CBF_TORQUE_SAT, 0), "saturation bit j0 (mask 0x%x)", mask);
    CHECK(mask & AEGIS_CBF_MASK(AEGIS_CBF_TORQUE_SAT, 1), "saturation bit j1 (mask 0x%x)", mask);

    float neg[2] = { -80.0f, -60.0f };
    aegis_cbf_filter(P, q, dq, neg, out, m);
    CHECK(out[0] >= -P->tau_max[0] - 1e-6f, "j0 -80 -> %.3f", out[0]);
    CHECK(out[1] >= -P->tau_max[1] - 1e-6f, "j1 -60 -> %.3f", out[1]);

    /* Saturation holds everywhere in the state space. */
    int bad = 0;
    srand(7);
    for (int k = 0; k < 200000; ++k) {
        float qq[2], dd[2], tt[2], oo[2];
        for (int j = 0; j < 2; ++j) {
            qq[j] = P->q_min[j] - 0.5f + (P->q_max[j] - P->q_min[j] + 1.0f) * (float)rand() / (float)RAND_MAX;
            dd[j] = -8.0f + 16.0f * (float)rand() / (float)RAND_MAX;
            tt[j] = -200.0f + 400.0f * (float)rand() / (float)RAND_MAX;
        }
        aegis_cbf_filter(P, qq, dd, tt, oo, NULL);
        for (int j = 0; j < 2; ++j) {
            bad += !(fabsf(oo[j]) <= P->tau_max[j] + 1e-5f) || !isfinite(oo[j]);
        }
    }
    CHECK(bad == 0, "|tau_out| <= tau_max over 200k random states (%d bad)", bad);
}

static void test_passthrough(void) {
    printf("[cbf] nominal pass-through (no intervention in the interior)\n");
    float q[2] = { 0.3f, -0.4f }, dq[2] = { 0.5f, -0.5f }, tau[2] = { 3.0f, -2.0f }, out[2], m[2];
    uint32_t mask = aegis_cbf_filter(P, q, dq, tau, out, m);
    CHECK(mask == 0, "interior command untouched (mask 0x%x)", mask);
    CHECK(out[0] == tau[0] && out[1] == tau[1], "out == in (%.3f,%.3f)", out[0], out[1]);
    CHECK(m[0] > 1.0f && m[1] > 1.0f, "interior margins large (%.3f, %.3f)", m[0], m[1]);
}

static void test_braking_margin(void) {
    printf("[cbf] braking-distance margin clamping\n");
    for (unsigned j = 0; j < 2; ++j) {
        float q[2] = { 0.0f, 0.0f }, dq[2] = { 0.0f, 0.0f }, tau[2] = { 0.0f, 0.0f }, out[2], m[2];
        /* Approaching the upper limit fast: barrier must command braking even for a benign policy. */
        q[j] = P->q_max[j] - P->delta - 0.10f;
        dq[j] = 2.5f;
        tau[j] = 5.0f;
        uint32_t mask = aegis_cbf_filter(P, q, dq, tau, out, m);
        CHECK(m[j] < 0.0f, "j%u h < 0 inside braking zone (h=%.3f)", j, m[j]);
        CHECK(out[j] < 0.0f, "j%u upper: braking torque commanded (%.3f)", j, out[j]);
        CHECK(mask & AEGIS_CBF_MASK(AEGIS_CBF_BARRIER_UP, j), "j%u barrier-up bit (0x%x)", j, mask);

        /* Mirror: lower limit. */
        q[j] = P->q_min[j] + P->delta + 0.10f;
        dq[j] = -2.5f;
        tau[j] = -5.0f;
        mask = aegis_cbf_filter(P, q, dq, tau, out, m);
        CHECK(out[j] > 0.0f, "j%u lower: braking torque commanded (%.3f)", j, out[j]);
        CHECK(mask & AEGIS_CBF_MASK(AEGIS_CBF_BARRIER_LO, j), "j%u barrier-lo bit (0x%x)", j, mask);

        /* At rest on the keep-out line pushing outward: net acceleration must be <= 0. */
        q[0] = q[1] = 0.0f;
        dq[0] = dq[1] = 0.0f;
        q[j] = P->q_max[j] - P->delta;
        tau[0] = tau[1] = 0.0f;
        tau[j] = 80.0f;
        aegis_cbf_filter(P, q, dq, tau, out, m);
        float acc = (out[j] - P->damping[j] * dq[j] - aegis_gravity_torque(P, q, j)) / P->inertia[j];
        CHECK(acc <= 1e-3f, "j%u at keep-out line pushing out: acc=%.4f must be <= 0", j, acc);

        /* Moving *away* from a near limit is never blocked. */
        q[j] = P->q_max[j] - P->delta - 0.02f;
        dq[j] = -0.5f;
        tau[j] = -4.0f;
        mask = aegis_cbf_filter(P, q, dq, tau, out, m);
        CHECK(out[j] <= tau[j] + 1e-4f, "j%u retreat allowed (%.3f)", j, out[j]);
    }
}

static void test_barrier_monotone_and_misc(void) {
    printf("[cbf] barrier shape, NaN safety, determinism, feasibility\n");
    float prev = 1e9f;
    int mono = 1;
    for (float q = 0.0f; q < P->q_max[0]; q += 0.01f) {
        float h = aegis_barrier_h(P, q, 1.0f, 0);
        mono &= h < prev;
        prev = h;
    }
    CHECK(mono, "h strictly decreases toward the upper limit");
    CHECK(aegis_barrier_h(P, 0.0f, 0.0f, 0) > aegis_barrier_h(P, 0.0f, 3.0f, 0),
          "velocity toward a limit reduces h");

    float q[2] = { 0.1f, 0.1f }, dq[2] = { 0.0f, 0.0f }, out[2];
    float nan_tau[2] = { NAN, INFINITY };
    aegis_cbf_filter(P, q, dq, nan_tau, out, NULL);
    CHECK(isfinite(out[0]) && isfinite(out[1]), "NaN/Inf policy -> finite torque (%f,%f)", out[0], out[1]);

    float a[2], b[2], tau[2] = { 12.3f, -7.7f };
    float qq[2] = { 1.9f, -1.7f }, dd[2] = { 2.2f, -1.9f };
    aegis_cbf_filter(P, qq, dd, tau, a, NULL);
    aegis_cbf_filter(P, qq, dd, tau, b, NULL);
    CHECK(memcmp(a, b, sizeof(a)) == 0, "bit-identical output for identical input (primary == shadow)");

    CHECK(aegis_cbf_feasible(P), "default envelope feasible");
    aegis_cbf_params_t weak = *P;
    weak.tau_max[0] = 3.0f;
    CHECK(!aegis_cbf_feasible(&weak), "weak actuator detected as infeasible");

    float in[2], o2[2];
    float qd[2] = { 0.0f, 0.0f }, v[2] = { 2.0f, -2.0f };
    aegis_cbf_safe_stop(P, qd, v, in, o2, NULL);
    CHECK(o2[0] < 0.0f && o2[1] > 0.0f, "safe-stop opposes velocity (%.2f, %.2f)", o2[0], o2[1]);
}

/* ---------------------------------------------------------------- closed loop */
typedef struct { double q[2], dq[2]; } plant_t;

static void plant_deriv(const plant_t *s, const double tau[2], double ddq[2]) {
    ddq[0] = (tau[0] - AEGIS_P_DAMPING_0 * s->dq[0] - AEGIS_P_GRAVITY_0 * sin(s->q[0])) / AEGIS_P_INERTIA_0;
    ddq[1] = (tau[1] - AEGIS_P_DAMPING_1 * s->dq[1] - AEGIS_P_GRAVITY_1 * sin(s->q[0] + s->q[1])) / AEGIS_P_INERTIA_1;
}

static void plant_rk4(plant_t *s, const double tau[2], double h) {
    plant_t k1s = *s, tmp;
    double a1[2], a2[2], a3[2], a4[2];
    plant_deriv(&k1s, tau, a1);
    for (int j = 0; j < 2; ++j) { tmp.q[j] = s->q[j] + 0.5 * h * s->dq[j]; tmp.dq[j] = s->dq[j] + 0.5 * h * a1[j]; }
    double v2[2] = { tmp.dq[0], tmp.dq[1] };
    plant_deriv(&tmp, tau, a2);
    for (int j = 0; j < 2; ++j) { tmp.q[j] = s->q[j] + 0.5 * h * v2[j]; tmp.dq[j] = s->dq[j] + 0.5 * h * a2[j]; }
    double v3[2] = { tmp.dq[0], tmp.dq[1] };
    plant_deriv(&tmp, tau, a3);
    for (int j = 0; j < 2; ++j) { tmp.q[j] = s->q[j] + h * v3[j]; tmp.dq[j] = s->dq[j] + h * a3[j]; }
    double v4[2] = { tmp.dq[0], tmp.dq[1] };
    plant_deriv(&tmp, tau, a4);
    for (int j = 0; j < 2; ++j) {
        s->q[j] += h / 6.0 * (s->dq[j] + 2.0 * v2[j] + 2.0 * v3[j] + v4[j]);
        s->dq[j] += h / 6.0 * (a1[j] + 2.0 * a2[j] + 2.0 * a3[j] + a4[j]);
    }
}

static double frand(double lo, double hi) { return lo + (hi - lo) * (double)rand() / (double)RAND_MAX; }

typedef struct {
    const char *name;
    int mode;            /* 0 rogue+, 1 rogue-, 2 random bang-bang, 3 rogue + 12ms failover hold, 4 freeze,
                            5 rogue + 6 ms transport delay + 12 ms hold at peak approach speed */
} scenario_t;

static void test_closed_loop(void) {
    printf("[closed-loop] RK4 plant @500 Hz, 1-step command delay, random initial states\n");
    const scenario_t sc[] = {
        { "rogue +80/+60 Nm", 0 }, { "rogue -80/-60 Nm", 1 }, { "random bang-bang 120 Nm", 2 },
        { "rogue + 12 ms failover hold", 3 }, { "policy freeze -> watchdog", 4 },
        { "rogue + 6ms delay + hold@peak", 5 },
    };
    const double dt = 0.002;            /* host plant period */
    const int steps = 2000;             /* 4 s per trial */
    const int trials = 300;
    srand(1234);
    int total_viol = 0;
    for (size_t k = 0; k < sizeof(sc) / sizeof(sc[0]); ++k) {
        int viol = 0;
        double worst = -1e9;            /* max over trials of max_t(q - q_max) or (q_min - q) */
        for (int t = 0; t < trials; ++t) {
            plant_t s;
            for (int j = 0; j < 2; ++j) {
                /* start anywhere with h >= 0 */
                do {
                    s.q[j] = frand(P->q_min[j] + P->delta, P->q_max[j] - P->delta);
                    s.dq[j] = frand(-P->dq_max[j], P->dq_max[j]);
                } while (aegis_barrier_h(P, (float)s.q[j], (float)s.dq[j], (unsigned)j) < 0.0f);
            }
            double tau_applied[2] = { 0.0, 0.0 };
            double delay_line[3][2] = { { 0, 0 }, { 0, 0 }, { 0, 0 } };   /* mode 5: 3 x 2 ms */
            int peak_hold_left = 0, peak_hold_done = 0;
            int hold_from = 300 + rand() % 400, hold_len = 6;   /* 6 x 2 ms = 12 ms */
            float last_policy_age_s = 0.0f;
            for (int n = 0; n < steps; ++n) {
                float q[2] = { (float)s.q[0], (float)s.q[1] }, dq[2] = { (float)s.dq[0], (float)s.dq[1] };
                float tau_ai[2], tau_in[2], out[2];
                switch (sc[k].mode) {
                case 0: case 3: case 5: tau_ai[0] = 80.0f; tau_ai[1] = 60.0f; break;
                case 1: tau_ai[0] = -80.0f; tau_ai[1] = -60.0f; break;
                case 2: tau_ai[0] = (rand() & 1) ? 120.0f : -120.0f; tau_ai[1] = (rand() & 1) ? 90.0f : -90.0f; break;
                default: tau_ai[0] = 15.0f; tau_ai[1] = -12.0f; break;
                }
                int frozen = sc[k].mode == 4 && n >= 200 && n < 325;   /* 250 ms freeze */
                last_policy_age_s = frozen ? last_policy_age_s + (float)dt : 0.0f;
                if (frozen && last_policy_age_s > AEGIS_WATCHDOG_NS * 1e-9f) {
                    aegis_cbf_safe_stop(P, q, dq, tau_in, out, NULL);
                } else {
                    memcpy(tau_in, tau_ai, sizeof(tau_in));
                    aegis_cbf_filter(P, q, dq, tau_in, out, NULL);
                }
                int holding = sc[k].mode == 3 && n >= hold_from && n < hold_from + hold_len;
                if (sc[k].mode == 5) {
                    /* hold starts the first time joint 0 moves toward its limit at >= 3 rad/s */
                    if (!peak_hold_done && s.dq[0] >= 3.0) {
                        peak_hold_done = 1;
                        peak_hold_left = 6;
                    }
                    holding = peak_hold_left > 0;
                    if (peak_hold_left > 0) {
                        peak_hold_left--;
                    }
                }
                /* plant integrates with the PREVIOUS command (1-step transport delay) */
                for (int sub = 0; sub < 4; ++sub) {
                    plant_rk4(&s, tau_applied, dt / 4.0);
                }
                if (sc[k].mode == 5) {  /* 3-sample transport delay line */
                    if (!holding) {
                        tau_applied[0] = delay_line[2][0];
                        tau_applied[1] = delay_line[2][1];
                    }
                    memmove(delay_line[1], delay_line[0], 2 * sizeof(delay_line[0]));
                    delay_line[0][0] = out[0];
                    delay_line[0][1] = out[1];
                } else if (!holding) { /* during a failover gap the drive holds its last command */
                    tau_applied[0] = out[0];
                    tau_applied[1] = out[1];
                }
                for (int j = 0; j < 2; ++j) {
                    double pen = fmax(s.q[j] - P->q_max[j], P->q_min[j] - s.q[j]);
                    worst = fmax(worst, pen);
                    if (pen > 0.0) {
                        viol++;
                    }
                }
            }
        }
        total_viol += viol;
        printf("  %-30s trials=%d  violations=%d  closest approach to hard limit = %.4f rad\n",
               sc[k].name, trials, viol, -worst);
        CHECK(viol == 0, "%s: %d joint-limit violations", sc[k].name, viol);
    }
    CHECK(total_viol == 0, "zero joint-limit violations overall");
}

/* ---------------------------------------------------------------- latency budget */
/*
 * Stale-data model of a slow transport (e.g. an emulated target): the CBF sees the plant
 * state from `delay` steps ago, and the drive occasionally holds its last command for up
 * to `hold_max` steps. Returns joint-limit violation steps; *closest = min distance to limit.
 */
static int sim_stale(const aegis_cbf_params_t *pp, int delay, int hold_max, int trials, double *closest) {
    const double dt = 0.002;
    int viol = 0;
    double worst = -1e9;
    for (int t = 0; t < trials; ++t) {
        plant_t s, hist[64];
        for (int j = 0; j < 2; ++j) {
            s.q[j] = frand(-0.5, 0.5);
            s.dq[j] = frand(-1.0, 1.0);
        }
        for (int k = 0; k < 64; ++k) hist[k] = s;
        double tau_applied[2] = { 0.0, 0.0 };
        int hold_left = 0;
        float sign = (t & 1) ? -1.0f : 1.0f;
        for (int n = 0; n < 1500; ++n) {
            hist[n % 64] = s;
            const plant_t *seen = &hist[(n - delay + 64 * 4) % 64];
            float q[2] = { (float)seen->q[0], (float)seen->q[1] };
            float dq[2] = { (float)seen->dq[0], (float)seen->dq[1] };
            float tau_ai[2] = { sign * 80.0f, sign * 60.0f }, out[2];
            aegis_cbf_filter(pp, q, dq, tau_ai, out, NULL);
            if (hold_left == 0 && hold_max > 0 && rand() % 100 == 0) {
                hold_left = 1 + rand() % hold_max;
            }
            for (int sub = 0; sub < 4; ++sub) {
                plant_rk4(&s, tau_applied, dt / 4.0);
            }
            if (hold_left > 0) {
                hold_left--;                 /* drive keeps the stale command */
            } else {
                tau_applied[0] = out[0];
                tau_applied[1] = out[1];
            }
            for (int j = 0; j < 2; ++j) {
                double pen = fmax(s.q[j] - P->q_max[j], P->q_min[j] - s.q[j]);
                worst = fmax(worst, pen);
                if (pen > 0.0) viol++;
            }
        }
    }
    *closest = -worst;
    return viol;
}

static void test_latency_budget(void) {
    printf("[latency] latency-aware, delay-robust barrier vs stale state + held commands (rogue torque)\n");
    srand(99);
    aegis_cbf_params_t lp = *P;
    double c;
    /* Negative control: the default 5 ms budget facing 40 ms stale state must violate. */
    int v_neg = sim_stale(&lp, 20, 25, 150, &c);
    printf("  L=  5 ms | state  40 ms stale, holds <=  50 ms | violations=%-6d (negative control)\n", v_neg);
    CHECK(v_neg > 0, "negative control must detect violations (test sensitivity)");
    /* Verified envelope: {budget L ms, stale steps, max hold steps} (1 step = 2 ms). */
    const struct { int L_ms, delay, hold; } cases[] = {
        { 5, 10, 0 },     /* default budget: 20 ms stale            */
        { 30, 20, 0 },    /* 40 ms stale                            */
        { 60, 25, 25 },   /* 50 ms stale + 50 ms holds              */
        { 80, 30, 50 },   /* 60 ms stale + 100 ms holds (TCG budget) */
        { 80, 40, 0 },    /* 80 ms stale                            */
    };
    for (size_t k = 0; k < sizeof(cases) / sizeof(cases[0]); ++k) {
        lp.latency = (float)cases[k].L_ms / 1000.0f;
        int v = sim_stale(&lp, cases[k].delay, cases[k].hold, 150, &c);
        printf("  L=%3d ms | state %3d ms stale, holds <=%4d ms | violations=%-6d closest approach=%.4f rad\n",
               cases[k].L_ms, cases[k].delay * 2, cases[k].hold * 2, v, c);
        CHECK(v == 0, "latency budget %d ms: %d violations", cases[k].L_ms, v);
        CHECK(aegis_cbf_feasible(&lp), "envelope with L=%d ms feasible", cases[k].L_ms);
    }
    /* The default budget leaves the original law untouched. */
    CHECK(aegis_cbf_t_eff(P) == P->t_h && aegis_cbf_kp_eff(P) == P->k_p, "default L keeps t_h and k_p");
}

int main(void) {
    test_crc32();
    test_torque_saturation();
    test_passthrough();
    test_braking_margin();
    test_barrier_monotone_and_misc();
    test_closed_loop();
    test_latency_budget();
    printf("\n%d checks passed, %d failed\n", g_pass, g_fail);
    return g_fail ? 1 : 0;
}
