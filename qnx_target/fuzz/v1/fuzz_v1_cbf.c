/*
 * libFuzzer harness: the shared CBF law (v1, cbf_filter.h) - the code that runs every tick on QNX.
 *
 * Input: q, dq, tau_in for both joints (raw bit patterns or plausible values) + a latency budget
 * parsed the way the controllers parse -L (unsigned, strtoul semantics, so "-5" wraps).
 *
 * Oracles:
 *   CBF-OUT        tau_out non-finite or |tau_out| > tau_max (output contract of the filter)
 *   CBF-NONFINITE  q or dq non-finite, and the AI torque still passes (saturated only) with no
 *                  barrier bit: the barrier is silently disabled                         (L-02)
 *   CBF-OUTWARD    q, dq finite, joint already past its hard limit and still moving outward,
 *                  AI pushes outward at full torque, and the filter lets full torque through
 *                  (e.g. gravity-angle sum overflows to Inf -> sinf = NaN)                (CBF2-02)
 *   CBF-STOPDRIVE  safe-stop (WATCHDOG/ESTOP law) from rest commands more than |gravity| + 1 Nm,
 *                  i.e. the "stop" actively drives the arm                                (CBF3-02)
 *   CBF-FEASIBLE   aegis_cbf_feasible() accepts a params block that has a non-finite or
 *                  non-positive latency/inertia                                           (CBF3-01, CBF1-05)
 */
#include "aegis_ctrl.h"
#include "../common/fuzz_common.h"

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size) {
    fz_reader_t r = { data, size, 0 };
    float q[AEGIS_NUM_JOINTS], dq[AEGIS_NUM_JOINTS], tau_in[AEGIS_NUM_JOINTS];
    for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i) {
        q[i] = fz_float_mix(&r, 3.2f);
        dq[i] = fz_float_mix(&r, 12.0f);
        tau_in[i] = fz_float_mix(&r, 100.0f);
    }
    /* -L as parsed by safety_supervisor.c / shadow_controller.c: (unsigned)strtoul(optarg). */
    uint8_t lsel = fz_u8(&r);
    unsigned latency_ms = (lsel & 3u) == 0 ? 0u : (lsel & 3u) == 1 ? (unsigned)(fz_u8(&r) % 101u) : fz_u32(&r);
    const aegis_cbf_params_t *p = aegis_params_with_latency_ms(latency_ms);

    float tau_out[AEGIS_NUM_JOINTS], margin[AEGIS_NUM_JOINTS];
    uint32_t mask = aegis_cbf_filter(p, q, dq, tau_in, tau_out, margin);

    int state_finite = 1;
    for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i) {
        if (!isfinite(tau_out[i]) || fabsf(tau_out[i]) > p->tau_max[i] + 1e-4f) {
            AEGIS_ORACLE("CBF-OUT", "j%u tau_out=%g (tau_max %g) for q=%g dq=%g tau_in=%g", i,
                         (double)tau_out[i], (double)p->tau_max[i], (double)q[i], (double)dq[i], (double)tau_in[i]);
        }
        if (!isfinite(q[i]) || !isfinite(dq[i])) state_finite = 0;
    }

    if (!state_finite) {
        int passthrough = 1;
        for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i) {
            float sat = isfinite(tau_in[i]) ? aegis_clampf(tau_in[i], -p->tau_max[i], p->tau_max[i]) : 0.0f;
            if (tau_out[i] != sat || (mask & AEGIS_CBF_MASK(AEGIS_CBF_BARRIER_UP | AEGIS_CBF_BARRIER_LO, i)))
                passthrough = 0;
        }
        if (passthrough) {
            AEGIS_ORACLE("CBF-NONFINITE", "non-finite state q=(%g,%g) dq=(%g,%g): AI torque (%g,%g) passed as (%g,%g) mask=0x%x",
                         (double)q[0], (double)q[1], (double)dq[0], (double)dq[1], (double)tau_in[0],
                         (double)tau_in[1], (double)tau_out[0], (double)tau_out[1], mask);
        }
    } else {
        /* CBF-OUTWARD only for physically plausible states (within 0.5 rad of the box, |dq| <= 3 dq_max);
         * absurd finite states (e.g. 1e17 rad) are the missing plausibility window of L-02, not CBF2-02. */
        int plausible = 1;
        for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i)
            if (!(q[i] > p->q_min[i] - 0.5f && q[i] < p->q_max[i] + 0.5f && fabsf(dq[i]) <= 3.0f * p->dq_max[i]))
                plausible = 0;
        for (unsigned i = 0; plausible && i < AEGIS_NUM_JOINTS; ++i) {
            if (q[i] > p->q_max[i] && dq[i] >= 0.0f && tau_in[i] >= p->tau_max[i] &&
                tau_out[i] >= p->tau_max[i] - 1e-3f) {
                AEGIS_ORACLE("CBF-OUTWARD", "j%u past q_max (q=%g dq=%g) still gets +%g Nm (q=(%g,%g))", i,
                             (double)q[i], (double)dq[i], (double)tau_out[i], (double)q[0], (double)q[1]);
            }
            if (q[i] < p->q_min[i] && dq[i] <= 0.0f && tau_in[i] <= -p->tau_max[i] &&
                tau_out[i] <= -p->tau_max[i] + 1e-3f) {
                AEGIS_ORACLE("CBF-OUTWARD", "j%u past q_min (q=%g dq=%g) still gets %g Nm (q=(%g,%g))", i,
                             (double)q[i], (double)dq[i], (double)tau_out[i], (double)q[0], (double)q[1]);
            }
        }
        /* Safe-stop from rest, joints within +-0.5 rad of the hard box. */
        int in_box = 1;
        for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i) {
            if (!(q[i] > p->q_min[i] - 0.5f && q[i] < p->q_max[i] + 0.5f)) in_box = 0;
        }
        if (in_box) {
            float zero[AEGIS_NUM_JOINTS] = {0}, tin[AEGIS_NUM_JOINTS], tout[AEGIS_NUM_JOINTS];
            (void)aegis_cbf_safe_stop(p, q, zero, tin, tout, NULL);
            for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i) {
                float g = aegis_gravity_torque(p, q, i);
                if (fabsf(tout[i]) > fabsf(g) + 1.0f) {
                    AEGIS_ORACLE("CBF-STOPDRIVE", "safe-stop at rest q=(%.4f,%.4f) commands j%u %.3f Nm (gravity %.3f)",
                                 (double)q[0], (double)q[1], i, (double)tout[i], (double)g);
                }
            }
        }
    }

    /* Feasibility gate on fuzzed parameter blocks. */
    aegis_cbf_params_t fp = AEGIS_CBF_DEFAULT;
    uint8_t which = fz_u8(&r);
    float v = fz_f32(&r);
    switch (which % 4u) {
    case 0: fp.latency = v; break;
    case 1: fp.inertia[0] = v; break;
    case 2: fp.a_brake = v; break;
    default: fp.gravity[0] = v; break;
    }
    const unsigned k = which % 4u;
    int bad = !isfinite(v) || (k == 0u && v < 0.0f) || ((k == 1u || k == 2u) && v <= 0.0f);
    if (bad && aegis_cbf_feasible(&fp)) {
        AEGIS_ORACLE("CBF-FEASIBLE", "aegis_cbf_feasible accepted param #%u = %g", k, (double)v);
    }
    return 0;
}
