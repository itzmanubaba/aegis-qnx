/*
 * AEGIS-QNX shared Control Barrier Function (CBF) safety law.
 *
 * Included by BOTH safety_supervisor.c (primary) and shadow_controller.c
 * (N+1 twin) so failover never changes the control law. Header-only,
 * O(N) in joints, no heap, no syscalls, no locks: safe to call from the
 * 1 kHz MsgReceivePulse() loop.
 *
 * Per joint i the filter enforces, in priority order:
 *   1. braking-distance barrier   dq <= v_up(q)  and  dq >= v_lo(q)
 *        v_up(q) = min(dq_max, sqrt(2 a_b d_up), k_p d_up),  d_up = q_max - delta - q
 *        (v_lo mirrored). The admissible acceleration (v - dq)/t_h is mapped
 *        to a torque window through the plant model
 *        tau = M ddq + b dq + g sin(sum q_0..q_i).
 *   2. actuator saturation       |tau| <= tau_max   (always wins; physical)
 * a_b is deliberately chosen well below the actuator braking capability,
 * so the barrier is always feasible (checked by aegis_cbf_feasible()).
 *
 * The AEGIS_P_* defines are the single source of truth and are mirrored by
 * host_sim/aegis_params.py; host_sim/tests/test_protocol_sync.py fails the
 * build if the two diverge.
 */
#ifndef AEGIS_CBF_FILTER_H
#define AEGIS_CBF_FILTER_H

#include <math.h>
#include <stdint.h>

#include "protocol.h"

/* ---- Safety envelope (rad, rad/s, Nm) ---- */
#define AEGIS_P_Q_MIN_0      (-2.2f)
#define AEGIS_P_Q_MIN_1      (-2.0f)
#define AEGIS_P_Q_MAX_0      (2.2f)
#define AEGIS_P_Q_MAX_1      (2.0f)
#define AEGIS_P_DQ_MAX_0     (3.5f)
#define AEGIS_P_DQ_MAX_1     (3.5f)
#define AEGIS_P_TAU_MAX_0    (18.0f)
#define AEGIS_P_TAU_MAX_1    (14.0f)

/* ---- Plant model used by the barrier (kg m^2, Nm s/rad, Nm) ---- */
#define AEGIS_P_INERTIA_0    (0.45f)
#define AEGIS_P_INERTIA_1    (0.25f)
#define AEGIS_P_DAMPING_0    (0.20f)
#define AEGIS_P_DAMPING_1    (0.15f)
#define AEGIS_P_GRAVITY_0    (2.5f)
#define AEGIS_P_GRAVITY_1    (1.2f)

/* ---- Barrier tuning ---- */
#define AEGIS_P_A_BRAKE      (12.0f)   /* design deceleration (rad/s^2)               */
#define AEGIS_P_DELTA        (0.05f)   /* keep-out margin inside the hard limit (rad)  */
#define AEGIS_P_T_H          (0.03f)   /* barrier velocity time constant (s)           */
#define AEGIS_P_K_P          (15.0f)   /* linear approach gain near the boundary (1/s) */
#define AEGIS_P_KD_SAFE      (4.5f)    /* safe-stop damping for WATCHDOG/ESTOP (Nm s)  */
#define AEGIS_P_CLAMP_EPS    (1e-3f)   /* interventions below this are not reported    */
#define AEGIS_P_LATENCY      (0.005f)  /* default sensor->actuation latency budget (s) */

/* ---- Supervisor timing ---- */
#define AEGIS_WATCHDOG_NS          25000000ULL   /* 25 ms dead-man on policy freshness */
#define AEGIS_TICK_NS               1000000ULL   /* 1 kHz control period               */

/* clamp_mask bits (per joint: bit = kind << (4*joint)) */
#define AEGIS_CBF_BARRIER_UP   0x1u
#define AEGIS_CBF_BARRIER_LO   0x2u
#define AEGIS_CBF_TORQUE_SAT   0x4u
#define AEGIS_CBF_MASK(kind, j) ((uint32_t)(kind) << (4u * (unsigned)(j)))

typedef struct {
    float q_min[AEGIS_NUM_JOINTS];
    float q_max[AEGIS_NUM_JOINTS];
    float dq_max[AEGIS_NUM_JOINTS];
    float tau_max[AEGIS_NUM_JOINTS];
    float inertia[AEGIS_NUM_JOINTS];
    float damping[AEGIS_NUM_JOINTS];
    float gravity[AEGIS_NUM_JOINTS];
    float a_brake;
    float delta;
    float t_h;
    float k_p;
    float kd_safe;
    float clamp_eps;
    float latency;              /* latency budget L (s): runtime-overridable (-L ms) */
} aegis_cbf_params_t;

static const aegis_cbf_params_t AEGIS_CBF_DEFAULT = {
    .q_min   = { AEGIS_P_Q_MIN_0,   AEGIS_P_Q_MIN_1 },
    .q_max   = { AEGIS_P_Q_MAX_0,   AEGIS_P_Q_MAX_1 },
    .dq_max  = { AEGIS_P_DQ_MAX_0,  AEGIS_P_DQ_MAX_1 },
    .tau_max = { AEGIS_P_TAU_MAX_0, AEGIS_P_TAU_MAX_1 },
    .inertia = { AEGIS_P_INERTIA_0, AEGIS_P_INERTIA_1 },
    .damping = { AEGIS_P_DAMPING_0, AEGIS_P_DAMPING_1 },
    .gravity = { AEGIS_P_GRAVITY_0, AEGIS_P_GRAVITY_1 },
    .a_brake   = AEGIS_P_A_BRAKE,
    .delta     = AEGIS_P_DELTA,
    .t_h       = AEGIS_P_T_H,
    .k_p       = AEGIS_P_K_P,
    .kd_safe   = AEGIS_P_KD_SAFE,
    .clamp_eps = AEGIS_P_CLAMP_EPS,
    .latency   = AEGIS_P_LATENCY,
};

static inline float aegis_clampf(float x, float lo, float hi) {
    return x < lo ? lo : (x > hi ? hi : x);
}

/* Gravity torque on joint i: g_i * sin(q_0 + ... + q_i) (matches the host plant). */
static inline float aegis_gravity_torque(const aegis_cbf_params_t *p,
                                         const float q[AEGIS_NUM_JOINTS], unsigned i) {
    float abs_angle = 0.0f;
    for (unsigned k = 0; k <= i; ++k) {
        abs_angle += q[k];
    }
    return p->gravity[i] * sinf(abs_angle);
}

/*
 * Barrier velocity bound for a remaining distance d (rad) to the keep-out line.
 * Latency-aware: the joint must be able to travel unbraked for the latency budget L
 * (stale sensor data / held command) and still stop within d:
 *     v*L + v^2/(2 a_b) <= d   =>   v <= -a_b L + sqrt((a_b L)^2 + 2 a_b d)
 * (L = 0 gives the classic braking-distance bound sqrt(2 a_b d)).
 */
/*
 * Delay-robust loop gains. Feedback that is up to L old makes a fast velocity loop
 * oscillate, so the loop slows with the budget: T_eff = max(t_h, 2.5 L) and the
 * linear approach gain k_p_eff = min(k_p, 1 / (2 T_eff)). At the default L both are
 * unchanged (30 ms, 15 /s).
 */
#ifndef AEGIS_CBF_T_FACTOR
#define AEGIS_CBF_T_FACTOR 1.5f      /* T_eff = max(t_h, factor * L)              */
#endif
#ifndef AEGIS_CBF_LAG_FACTOR
#define AEGIS_CBF_LAG_FACTOR 2.0f    /* curve latency L + factor * (T_eff - t_h)  */
#endif

static inline float aegis_cbf_t_eff(const aegis_cbf_params_t *p) {
    return fmaxf(p->t_h, AEGIS_CBF_T_FACTOR * p->latency);
}

/* Latency the braking curve must absorb: transport budget + extra loop lag. */
static inline float aegis_cbf_curve_latency(const aegis_cbf_params_t *p) {
    return p->latency + AEGIS_CBF_LAG_FACTOR * (aegis_cbf_t_eff(p) - p->t_h);
}

static inline float aegis_cbf_kp_eff(const aegis_cbf_params_t *p) {
    return fminf(p->k_p, 1.0f / (2.0f * aegis_cbf_t_eff(p)));
}

static inline float aegis_barrier_velocity(const aegis_cbf_params_t *p, float d, float dq_max) {
    if (d <= 0.0f) {
        return fmaxf(-dq_max, aegis_cbf_kp_eff(p) * d);   /* inside margin: back out */
    }
    const float al = p->a_brake * aegis_cbf_curve_latency(p);
    float v = sqrtf(al * al + 2.0f * p->a_brake * d) - al;
    v = fminf(v, aegis_cbf_kp_eff(p) * d);
    return fminf(v, dq_max);
}

/* Braking-distance barrier h(q, dq) >= 0 <=> the joint can stop before q_lim -/+ delta. */
static inline float aegis_barrier_h(const aegis_cbf_params_t *p, float q, float dq, unsigned i) {
    float d_up = p->q_max[i] - p->delta - q;
    float d_lo = q - (p->q_min[i] + p->delta);
    float brake = (dq * dq) / (2.0f * p->a_brake);
    float h_up = d_up - (dq > 0.0f ? brake : 0.0f);
    float h_lo = d_lo - (dq < 0.0f ? brake : 0.0f);
    return fminf(h_up, h_lo);
}

/*
 * Deterministic O(N) CBF filter.
 * Returns a clamp_mask (0 = command passed untouched). margin_out may be NULL.
 */
static inline uint32_t aegis_cbf_filter(const aegis_cbf_params_t *p,
                                        const float q[AEGIS_NUM_JOINTS],
                                        const float dq[AEGIS_NUM_JOINTS],
                                        const float tau_in[AEGIS_NUM_JOINTS],
                                        float tau_out[AEGIS_NUM_JOINTS],
                                        float margin_out[AEGIS_NUM_JOINTS]) {
    uint32_t mask = 0;
    for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i) {
        float tau = tau_in[i];
        if (!isfinite(tau)) {
            tau = 0.0f;                              /* NaN/Inf from a broken policy */
            mask |= AEGIS_CBF_MASK(AEGIS_CBF_TORQUE_SAT, i);
        }

        float d_up = p->q_max[i] - p->delta - q[i];
        float d_lo = q[i] - (p->q_min[i] + p->delta);
        float v_up = aegis_barrier_velocity(p, d_up, p->dq_max[i]);
        float v_lo = -aegis_barrier_velocity(p, d_lo, p->dq_max[i]);

        float bias = p->damping[i] * dq[i] + aegis_gravity_torque(p, q, i);
        const float t_eff = aegis_cbf_t_eff(p);
        float tau_hi = p->inertia[i] * (v_up - dq[i]) / t_eff + bias;
        float tau_lo = p->inertia[i] * (v_lo - dq[i]) / t_eff + bias;

        if (tau > tau_hi) {
            if (tau - tau_hi > p->clamp_eps) {
                mask |= AEGIS_CBF_MASK(AEGIS_CBF_BARRIER_UP, i);
            }
            tau = tau_hi;
        }
        if (tau < tau_lo) {
            if (tau_lo - tau > p->clamp_eps) {
                mask |= AEGIS_CBF_MASK(AEGIS_CBF_BARRIER_LO, i);
            }
            tau = tau_lo;
        }
        if (tau > p->tau_max[i] || tau < -p->tau_max[i]) {
            /* Only report saturation when it changed the *requested* command. */
            if (fabsf(tau_in[i]) > p->tau_max[i] + p->clamp_eps) {
                mask |= AEGIS_CBF_MASK(AEGIS_CBF_TORQUE_SAT, i);
            }
            tau = aegis_clampf(tau, -p->tau_max[i], p->tau_max[i]);
        }

        tau_out[i] = tau;
        if (margin_out) {
            margin_out[i] = aegis_barrier_h(p, q[i], dq[i], i);
        }
    }
    return mask;
}

/* Safe-stop command used for WATCHDOG and ESTOP: pure damping, then the same barrier. */
static inline uint32_t aegis_cbf_safe_stop(const aegis_cbf_params_t *p,
                                           const float q[AEGIS_NUM_JOINTS],
                                           const float dq[AEGIS_NUM_JOINTS],
                                           float tau_in_out[AEGIS_NUM_JOINTS],
                                           float tau_out[AEGIS_NUM_JOINTS],
                                           float margin_out[AEGIS_NUM_JOINTS]) {
    for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i) {
        tau_in_out[i] = -p->kd_safe * dq[i];
    }
    return aegis_cbf_filter(p, q, dq, tau_in_out, tau_out, margin_out);
}

/*
 * Feasibility: the actuator must be able to out-brake the design deceleration
 * at the velocity limit against worst-case gravity. Returns 1 if the envelope is sound.
 */
static inline int aegis_cbf_feasible(const aegis_cbf_params_t *p) {
    for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i) {
        float worst = p->tau_max[i] - p->damping[i] * p->dq_max[i] - p->gravity[i];
        if (worst <= 0.0f || worst / p->inertia[i] < 2.0f * p->a_brake) {
            return 0;
        }
        if (p->t_h <= 0.0f || p->a_brake <= 0.0f || p->q_max[i] - p->q_min[i] <= 2.0f * p->delta) {
            return 0;
        }
    }
    return 1;
}

#endif /* AEGIS_CBF_FILTER_H */
