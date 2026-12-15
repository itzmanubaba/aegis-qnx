/*
 * AEGIS-QNX v2 shield parameters (contract §4). Owner: qnx-core. Python mirror: host_sim/aegis_params.py.
 *
 * Every value marked DV is a DESIGN VALUE from the contract (not a standard limit, not certified);
 * campaign/robot streams measure or replace them. Robot-specific values (limits, a_brake, e_tau, ...)
 * come from the generated robot table, never from here.
 *
 * params_hash (status "params_hash", contract §4.10) = first 16 hex chars of sha256 over the bytes of
 * aegis_params_block_t below (packed, little-endian, doubles IEEE-754, joint slots >= n are 0.0).
 * Field order IS the canonical order - proto-py's sync test parses this struct:
 */
#ifndef AEGIS_PARAMS_V2_H
#define AEGIS_PARAMS_V2_H

#include <stdint.h>

#include "aegis_proto_v2.h"

/* ---------- timing ---------- */
#define AEGIS_P2_DT_S                 0.002    /* control period 2 ms (500 Hz)                       */
#define AEGIS_P2_LATENCY_MS_DEFAULT   8u       /* L, DV (campaign measures the real envelope)        */
#define AEGIS_P2_LATENCY_MS_MIN       1u       /* -L outside [1,80] is refused (CBF1-05)             */
#define AEGIS_P2_LATENCY_MS_MAX       80u
#define AEGIS_P2_T_EFF_DT_FACTOR      2.0      /* T_eff = max(2 dt, 1.5 L)                           */
#define AEGIS_P2_T_EFF_L_FACTOR       1.5
#define AEGIS_P2_WATCHDOG_MS_DEFAULT  25u      /* new policy_seq freshness, DV                       */
#define AEGIS_P2_WATCHDOG_MS_MIN      5u
#define AEGIS_P2_WATCHDOG_MS_MAX      200u
#define AEGIS_P2_LIE_FF               1        /* CBF2-01: include dv_bound/dt in the box (1 = on)    */

/* ---------- task rows (§4.3), DV ---------- */
#define AEGIS_P2_T_T_S                0.15
#define AEGIS_P2_D_MIN_HEAD_M         0.10
#define AEGIS_P2_D_MIN_BODY_M         0.08
#define AEGIS_P2_D_MIN_PROBE_OK_M     (-0.02)  /* indentation allowance, probe vs PATIENT_CONTACT_OK */
#define AEGIS_P2_MAX_ROWS             6
#define AEGIS_P2_ROW_HORIZON_M        1.0      /* rows are only formed for pairs closer than this     */

/* ---------- SSM (§4.4), DV ---------- */
#define AEGIS_P2_D_STOP_M             0.20
#define AEGIS_P2_D_SLOW_M             0.70
#define AEGIS_P2_T_STOP_S             0.25
#define AEGIS_P2_SSM_RESUME_MARGIN_M  0.05
#define AEGIS_P2_SSM_RESUME_MS        300u

/* ---------- probe force (§4.5), DV ---------- */
#define AEGIS_P2_F_SOFT_N             20.0
#define AEGIS_P2_F_HARD_N             35.0
#define AEGIS_P2_F_HARD_MS            10u
#define AEGIS_P2_K_F                  0.05     /* m/s^2 per N                                         */
#define AEGIS_P2_F_CLEAR_N            5.0
#define AEGIS_P2_F_CLEAR_MS           200u
#define AEGIS_P2_FORCE_RETRACT_M      0.01

/* ---------- stops / recovery (§4.6), DV ---------- */
#define AEGIS_P2_T_S_S                0.15     /* SS1 deceleration time constant                       */
#define AEGIS_P2_SS1_DONE_DQ          0.05     /* SS1 -> SS2 when max|dq| below this ...                */
#define AEGIS_P2_SS1_MAX_MS           500u     /* ... or after this long                               */
#define AEGIS_P2_ESTOP_STO_DQ         0.02
#define AEGIS_P2_ESTOP_STO_MS         500u
#define AEGIS_P2_RECOVERY_FRESH       5u
#define AEGIS_P2_RECOVERY_RAMP_MS     300u
#define AEGIS_P2_POLICY_FAULT_CLEAR_MS 1000u
#define AEGIS_P2_RESET_ENABLE_WINDOW_MS 10000u
#define AEGIS_P2_SENSOR_BAD_STREAK    3u
#define AEGIS_P2_SENSOR_NOSTATE_MS    10u
#define AEGIS_P2_SENSOR_CLEAR_MS      100u     /* good states needed before SENSOR_FAULT can clear      */
/* SS2 hold gains per joint index (7-DOF pattern; 2-DOF robots use the first two), DV */
#define AEGIS_P2_KP_INIT { 60, 60, 60, 60, 20, 20, 20, 20 }
#define AEGIS_P2_KD_INIT { 8, 8, 8, 8, 2, 2, 2, 2 }

/* ---------- receive rules (§3.9) ---------- */
#define AEGIS_P2_SESSION_SWITCH_MS    500u
#define AEGIS_P2_SEQ_JUMP_MAX         100000ull
#define AEGIS_P2_POLICY_STALE_SEQ     15ull
#define AEGIS_P2_Q_HARD_MARGIN        0.2
#define AEGIS_P2_DQ_FACTOR            3.0
#define AEGIS_P2_DQ_JUMP_EXTRA        0.01
#define AEGIS_P2_MAX_DRAIN            64

/* ---------- redundancy (§4.9) ---------- */
#define AEGIS_P2_HANG_MS_DEFAULT      20u      /* DV */
#define AEGIS_P2_BIND_DEADLINE_MS     50u      /* cannot bind/send for this long -> CRITICAL + exit    */
#define AEGIS_P2_DEADLINE_MISS_US     500u     /* tick later than period + 0.5 ms                       */
#define AEGIS_P2_LOCKSTEP_TOL_NM      1e-4

/* canonical params block (hashed) */
typedef struct __attribute__((packed)) {
    uint32_t schema;              /* 2 */
    uint8_t  robot_id;
    uint8_t  n;
    uint8_t  lie_ff;
    uint8_t  reserved;
    double   dt_s;
    double   latency_s;
    double   t_eff_s;
    double   watchdog_s;
    double   delta;
    double   payload_declared_kg;
    double   q_min[AEGIS_V2_MAX_JOINTS];
    double   q_max[AEGIS_V2_MAX_JOINTS];
    double   dq_max[AEGIS_V2_MAX_JOINTS];
    double   tau_max[AEGIS_V2_MAX_JOINTS];
    double   a_brake[AEGIS_V2_MAX_JOINTS];
    double   e_tau[AEGIS_V2_MAX_JOINTS];
    double   kp[AEGIS_V2_MAX_JOINTS];
    double   kd[AEGIS_V2_MAX_JOINTS];
    double   t_t_s;
    double   d_min_head_m;
    double   d_min_body_m;
    double   d_min_probe_ok_m;
    double   d_stop_m;
    double   d_slow_m;
    double   t_stop_s;
    double   f_soft_n;
    double   f_hard_n;
    double   k_f;
    double   t_s_s;
    double   recovery_ramp_s;
} aegis_params_block_t;

_Static_assert(sizeof(aegis_params_block_t) == 8 + 8 * 6 + 8 * 8 * 8 + 8 * 12, "params block size (664 bytes)");

#endif /* AEGIS_PARAMS_V2_H */
