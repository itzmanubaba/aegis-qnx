/*
 * AEGIS-QNX wire protocol v2  (contract docs/mega/CONTRACT.md §3, §4.7, §4.8, §4.10)
 *
 * Owner: qnx-core.  Python mirror: host_sim/aegis_proto.py (proto-py) - the sync test
 * parses THIS file, so keep the regular forms below:
 *   #define AEGIS_V2_<NAME>  <value>              constants
 *   AEGIS_V2_OFF_<MSG>_<FIELD>  byte offsets      (each one _Static_assert-ed)
 *   X-macro tables AEGIS_V2_STATE_LIST / AEGIS_V2_REASON_LIST / AEGIS_V2_REJECT_LIST
 *
 * Every message: 32-byte common header, little-endian, packed, MAC =
 * HMAC-SHA256(key, frame[0 : len-16])[0:16] in the last 16 bytes.
 *
 * One key per message type (least privilege, contract §3.2):
 *   k1 plant.key    PLANT_STATE   plantd   -> QNX
 *   k2 policy.key   policy record policyd  -> QNX (embedded, plantd cannot forge)
 *   k3 cmd.key      SAFE_CMD      QNX      -> plantd
 *   k4 estop.key    ESTOP_LATCH   dashboard-> QNX, plantd
 *   k5 obs.key      OBS           plantd   -> policyd        (QNX never holds)
 *   k6 policy_u.key POLICY_REPLY / unprotected record        (QNX never holds)
 *
 * The legacy v1 protocol (shared/protocol.h) is untouched and still used by the v1 binaries.
 */
#ifndef AEGIS_PROTO_V2_H
#define AEGIS_PROTO_V2_H

#include <stddef.h>
#include <stdint.h>

_Static_assert(__BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__, "AEGIS v2 wire format is little-endian");

#define AEGIS_V2_MAGIC              0xAE615802u
#define AEGIS_V2_VERSION            2u
#define AEGIS_V2_MAX_JOINTS         8
#define AEGIS_V2_MAX_HSPHERES       16
#define AEGIS_V2_MAC_LEN            16
#define AEGIS_V2_KEY_LEN            32
#define AEGIS_V2_OBS_MAX            48

/* message types (header.msg_type) */
#define AEGIS_V2_MSG_PLANT_STATE    1u
#define AEGIS_V2_MSG_SAFE_CMD       2u
#define AEGIS_V2_MSG_ESTOP_LATCH    3u
#define AEGIS_V2_MSG_OBS            4u
#define AEGIS_V2_MSG_POLICY_REPLY   5u

/* robot ids (header.robot_id) */
#define AEGIS_V2_ROBOT_PLANAR2      1u
#define AEGIS_V2_ROBOT_GEN3         2u

/* frame sizes */
#define AEGIS_V2_LEN_HEADER         32
#define AEGIS_V2_LEN_HSPHERE        32
#define AEGIS_V2_LEN_POLICY_RECORD  112
#define AEGIS_V2_LEN_PLANT_STATE    832
#define AEGIS_V2_LEN_SAFE_CMD       216
#define AEGIS_V2_LEN_ESTOP_LATCH    64
#define AEGIS_V2_LEN_OBS            260
#define AEGIS_V2_LEN_POLICY_REPLY   160

/* policy record magics */
#define AEGIS_V2_REC_MAGIC_P        0xAE615850u   /* protected twin, signed k2 */
#define AEGIS_V2_REC_MAGIC_U        0xAE615855u   /* unprotected twin, signed k6: QNX never accepts */

/* header flag bits */
#define AEGIS_V2_PSF_HAS_POLICY_RECORD      (1u << 0)
#define AEGIS_V2_PSF_FAULT_INJECTION_ACTIVE (1u << 1)   /* informational only, never trusted */
#define AEGIS_V2_PSF_PAYLOAD_DECLARED       (1u << 2)
#define AEGIS_V2_PSF_KNOWN                  0x7u
#define AEGIS_V2_OBSF_TWIN_U                (1u << 0)
#define AEGIS_V2_OBSF_KNOWN                 0x1u

/* PLANT_STATE.sensor_ok bits */
#define AEGIS_V2_SENSOR_ENCODERS            (1u << 0)
#define AEGIS_V2_SENSOR_HUMAN               (1u << 1)
#define AEGIS_V2_SENSOR_FORCE_TORQUE        (1u << 2)
#define AEGIS_V2_SENSOR_KNOWN               0x7u

/* hsphere.kind */
#define AEGIS_V2_HK_STAFF                   1u
#define AEGIS_V2_HK_PATIENT_BODY            2u
#define AEGIS_V2_HK_PATIENT_HEAD            3u
#define AEGIS_V2_HK_PATIENT_CONTACT_OK      4u

/* policy record rflags */
#define AEGIS_V2_RF_VALID                   (1u << 0)
#define AEGIS_V2_RF_WARMING                 (1u << 1)
#define AEGIS_V2_RF_OOD                     (1u << 2)
#define AEGIS_V2_RF_SCRIPTED                (1u << 3)
#define AEGIS_V2_RF_FAULT_INJECTION_ACTIVE  (1u << 4)
#define AEGIS_V2_RF_KNOWN                   0x1Fu

/* SAFE_CMD.clamp[j] bits */
#define AEGIS_V2_CLAMP_UPPER                (1u << 0)
#define AEGIS_V2_CLAMP_LOWER                (1u << 1)
#define AEGIS_V2_CLAMP_TORQUE_SAT           (1u << 2)
#define AEGIS_V2_CLAMP_TASK_ROW             (1u << 3)

/* SAFE_CMD.role */
#define AEGIS_V2_ROLE_NONE                  0u
#define AEGIS_V2_ROLE_PRIMARY               1u
#define AEGIS_V2_ROLE_SHADOW                2u

/* SAFE_CMD.stop_cat */
#define AEGIS_V2_STOP_NONE                  0u
#define AEGIS_V2_STOP_SS1                   1u
#define AEGIS_V2_STOP_SS2                   2u
#define AEGIS_V2_STOP_STO_BRAKE             3u

/* SAFE_CMD.out_flags */
#define AEGIS_V2_OUT_BRAKE_REQUEST          (1u << 0)
#define AEGIS_V2_OUT_STO                    (1u << 1)
#define AEGIS_V2_OUT_INFEASIBLE             (1u << 2)
#define AEGIS_V2_OUT_RECOVERY_RAMP          (1u << 3)

/* ESTOP_LATCH.action / reason */
#define AEGIS_V2_ESTOP_ACTION_LATCH         1u
#define AEGIS_V2_ESTOP_REASON_OPERATOR      1u
#define AEGIS_V2_ESTOP_REASON_DASHBOARD     2u
#define AEGIS_V2_ESTOP_REASON_PLANT_FAILSAFE 3u
#define AEGIS_V2_ESTOP_REASON_TEST          4u

/* ---------------- states (contract §4.7) ---------------- */
/* X(code, NAME, priority) : priority = report order, higher wins */
#define AEGIS_V2_STATE_LIST(X)            \
    X(0,  INIT,            0)             \
    X(1,  NOMINAL,         1)             \
    X(2,  CBF_CLAMPED,     2)             \
    X(3,  WATCHDOG,        9)             \
    X(4,  FAILOVER,        4)             \
    X(5,  ESTOP,          12)             \
    X(6,  SENSOR_FAULT,   11)             \
    X(7,  POLICY_FAULT,   10)             \
    X(8,  HUMAN_SLOW,      3)             \
    X(9,  PROTECTIVE_STOP, 8)             \
    X(10, FORCE_LIMIT,     7)             \
    X(11, RECOVERY,        5)             \
    X(12, INFEASIBLE,      6)

enum aegis_v2_state {
#define AEGIS_V2_X_ST(c, n, p) AEGIS_ST_##n = c,
    AEGIS_V2_STATE_LIST(AEGIS_V2_X_ST)
#undef AEGIS_V2_X_ST
    AEGIS_ST_COUNT = 13
};

/* ---------------- reason bits (contract §4.8; bit index) ---------------- */
#define AEGIS_V2_REASON_LIST(X)           \
    X(0,  CLAMP_JOINT_POS)                \
    X(1,  CLAMP_JOINT_VEL)                \
    X(2,  TORQUE_SAT)                     \
    X(3,  HEAD_NOGO)                      \
    X(4,  PATIENT_BODY)                   \
    X(5,  FORCE_SOFT)                     \
    X(6,  FORCE_HARD)                     \
    X(7,  SSM_SLOW)                       \
    X(8,  SSM_STOP)                       \
    X(9,  HUMAN_SENSOR_LOST)              \
    X(10, POLICY_STALE)                   \
    X(11, POLICY_NONFINITE)               \
    X(12, POLICY_SESSION_NEW)             \
    X(13, STATE_NONFINITE)                \
    X(14, STATE_IMPLAUSIBLE)              \
    X(15, ESTOP_LATCHED)                  \
    X(16, INFEASIBLE)                     \
    X(17, RECOVERY_RAMP)                  \
    X(18, PROMOTED)                       \
    X(19, OOD_FLAG)                       \
    X(20, SCRIPTED_POLICY)                \
    X(21, PAYLOAD_DECLARED)               \
    X(22, FAULT_INJECTION_FLAG)           \
    X(23, PLANT_SESSION_CHANGED)

enum aegis_v2_reason_bit {
#define AEGIS_V2_X_RS(b, n) AEGIS_RSN_##n = b,
    AEGIS_V2_REASON_LIST(AEGIS_V2_X_RS)
#undef AEGIS_V2_X_RS
    AEGIS_RSN_COUNT = 24
};
#define AEGIS_RB(name) (1u << AEGIS_RSN_##name)
/* "A clamp glow is drawn only when bits 0-6 are set" */
#define AEGIS_V2_REASONS_CLAMP_MASK 0x7Fu

/* ---------------- reject counters (status "rejects.*", receive order of §3.9) ---------------- */
#define AEGIS_V2_REJECT_LIST(X) \
    X(LEN, len)                 \
    X(MAGIC, magic)             \
    X(VERSION, version)         \
    X(TYPE, type)               \
    X(NJOINTS, njoints)         \
    X(ROBOT, robot)             \
    X(FLAGS, flags)             \
    X(MAC, mac)                 \
    X(PADDING, padding)         \
    X(SESSION, session)         \
    X(PEER, peer)               \
    X(REPLAY, replay)           \
    X(SEQ_JUMP, seq_jump)       \
    X(NONFINITE, nonfinite)     \
    X(IMPLAUSIBLE, implausible) \
    X(POLICY_MAC, policy_mac)   \
    X(POLICY_WRONG_TWIN, policy_wrong_twin) \
    X(POLICY_SESSION, policy_session) \
    X(POLICY_STALE, policy_stale) \
    X(ESTOP_MAC, estop_mac)

enum aegis_v2_reject {
    AEGIS_REJ_OK = -1,
#define AEGIS_V2_X_RJ(E, s) AEGIS_REJ_##E,
    AEGIS_V2_REJECT_LIST(AEGIS_V2_X_RJ)
#undef AEGIS_V2_X_RJ
    AEGIS_REJ_COUNT
};
_Static_assert(AEGIS_REJ_COUNT == 20, "status rejects has 20 keys");

/* ---------------- wire structs ---------------- */
typedef struct __attribute__((packed)) {
    uint32_t magic;
    uint8_t  version;
    uint8_t  msg_type;
    uint8_t  n_joints;
    uint8_t  robot_id;
    uint32_t flags;
    uint32_t epoch;
    uint64_t session_id;
    uint64_t seq;
} aegis_v2_header_t;

typedef struct __attribute__((packed)) {
    float    c_b[3];
    float    r;
    float    v_b[3];
    uint16_t human_id;
    uint8_t  kind;
    uint8_t  reserved;
} aegis_v2_hsphere_t;

typedef struct __attribute__((packed)) {
    uint32_t rec_magic;
    uint8_t  version;
    uint8_t  n_joints;
    uint16_t rflags;
    uint64_t policy_session;
    uint64_t policy_seq;
    uint64_t plant_session;
    uint64_t obs_seq;
    uint64_t t_obs_plant_ns;
    uint32_t model_hash32;
    uint32_t infer_us;
    float    tau_ai[AEGIS_V2_MAX_JOINTS];
    float    ood_score;
    uint32_t reserved;
    uint8_t  mac[AEGIS_V2_MAC_LEN];
} aegis_v2_policy_record_t;

typedef struct __attribute__((packed)) {
    aegis_v2_header_t        hdr;
    uint64_t                 t_plant_ns;
    uint64_t                 plant_step;
    float                    q[AEGIS_V2_MAX_JOINTS];
    float                    dq[AEGIS_V2_MAX_JOINTS];
    float                    tau_applied[AEGIS_V2_MAX_JOINTS];
    float                    ft_force_b[3];
    float                    ft_torque_b[3];
    float                    skin_normal_b[3];
    uint32_t                 sensor_ok;
    uint32_t                 n_spheres;
    uint32_t                 reserved0;
    aegis_v2_hsphere_t       spheres[AEGIS_V2_MAX_HSPHERES];
    aegis_v2_policy_record_t record;
    uint8_t                  mac[AEGIS_V2_MAC_LEN];
} aegis_v2_plant_state_t;

typedef struct __attribute__((packed)) {
    aegis_v2_header_t hdr;
    uint64_t ack_plant_seq;
    uint64_t t_plant_ns_echo;
    uint64_t policy_seq_applied;
    uint64_t tick;
    float    tau_safe[AEGIS_V2_MAX_JOINTS];
    float    tau_ai_seen[AEGIS_V2_MAX_JOINTS];
    float    h_joint[AEGIS_V2_MAX_JOINTS];
    float    speed_scale;
    float    h_min_staff_m;
    float    h_min_head_m;
    float    force_limit_n;
    float    task_residual;
    uint32_t reasons;
    uint8_t  clamp[AEGIS_V2_MAX_JOINTS];
    uint8_t  state;
    uint8_t  role;
    uint8_t  stop_cat;
    uint8_t  out_flags;
    uint32_t controller_pid;
    uint8_t  mac[AEGIS_V2_MAC_LEN];
} aegis_v2_safe_cmd_t;

typedef struct __attribute__((packed)) {
    aegis_v2_header_t hdr;
    uint32_t action;
    uint32_t reason;
    uint64_t t_wall_ns;
    uint8_t  mac[AEGIS_V2_MAC_LEN];
} aegis_v2_estop_latch_t;

typedef struct __attribute__((packed)) {
    aegis_v2_header_t hdr;
    uint64_t t_plant_ns;
    uint64_t plant_step;
    uint16_t obs_dim;
    uint8_t  qnx_state;
    uint8_t  reserved;
    float    obs[AEGIS_V2_OBS_MAX];
    uint8_t  mac[AEGIS_V2_MAC_LEN];
} aegis_v2_obs_t;

typedef struct __attribute__((packed)) {
    aegis_v2_header_t        hdr;
    aegis_v2_policy_record_t record;
    uint8_t                  mac[AEGIS_V2_MAC_LEN];
} aegis_v2_policy_reply_t;

/* ---------------- sizes and offsets (normative; checked at compile time) ---------------- */
#define AEGIS_V2_CHECK(T, F, OFF) _Static_assert(offsetof(T, F) == (OFF), #T "." #F " offset")

_Static_assert(sizeof(aegis_v2_header_t) == AEGIS_V2_LEN_HEADER, "header size");
_Static_assert(sizeof(aegis_v2_hsphere_t) == AEGIS_V2_LEN_HSPHERE, "hsphere size");
_Static_assert(sizeof(aegis_v2_policy_record_t) == AEGIS_V2_LEN_POLICY_RECORD, "policy record size");
_Static_assert(sizeof(aegis_v2_plant_state_t) == AEGIS_V2_LEN_PLANT_STATE, "PLANT_STATE size");
_Static_assert(sizeof(aegis_v2_safe_cmd_t) == AEGIS_V2_LEN_SAFE_CMD, "SAFE_CMD size");
_Static_assert(sizeof(aegis_v2_estop_latch_t) == AEGIS_V2_LEN_ESTOP_LATCH, "ESTOP_LATCH size");
_Static_assert(sizeof(aegis_v2_obs_t) == AEGIS_V2_LEN_OBS, "OBS size");
_Static_assert(sizeof(aegis_v2_policy_reply_t) == AEGIS_V2_LEN_POLICY_REPLY, "POLICY_REPLY size");

#define AEGIS_V2_OFF_HDR_MAGIC        0
#define AEGIS_V2_OFF_HDR_VERSION      4
#define AEGIS_V2_OFF_HDR_MSG_TYPE     5
#define AEGIS_V2_OFF_HDR_N_JOINTS     6
#define AEGIS_V2_OFF_HDR_ROBOT_ID     7
#define AEGIS_V2_OFF_HDR_FLAGS        8
#define AEGIS_V2_OFF_HDR_EPOCH        12
#define AEGIS_V2_OFF_HDR_SESSION_ID   16
#define AEGIS_V2_OFF_HDR_SEQ          24
AEGIS_V2_CHECK(aegis_v2_header_t, magic, AEGIS_V2_OFF_HDR_MAGIC);
AEGIS_V2_CHECK(aegis_v2_header_t, version, AEGIS_V2_OFF_HDR_VERSION);
AEGIS_V2_CHECK(aegis_v2_header_t, msg_type, AEGIS_V2_OFF_HDR_MSG_TYPE);
AEGIS_V2_CHECK(aegis_v2_header_t, n_joints, AEGIS_V2_OFF_HDR_N_JOINTS);
AEGIS_V2_CHECK(aegis_v2_header_t, robot_id, AEGIS_V2_OFF_HDR_ROBOT_ID);
AEGIS_V2_CHECK(aegis_v2_header_t, flags, AEGIS_V2_OFF_HDR_FLAGS);
AEGIS_V2_CHECK(aegis_v2_header_t, epoch, AEGIS_V2_OFF_HDR_EPOCH);
AEGIS_V2_CHECK(aegis_v2_header_t, session_id, AEGIS_V2_OFF_HDR_SESSION_ID);
AEGIS_V2_CHECK(aegis_v2_header_t, seq, AEGIS_V2_OFF_HDR_SEQ);

#define AEGIS_V2_OFF_HS_C_B           0
#define AEGIS_V2_OFF_HS_R             12
#define AEGIS_V2_OFF_HS_V_B           16
#define AEGIS_V2_OFF_HS_HUMAN_ID      28
#define AEGIS_V2_OFF_HS_KIND          30
#define AEGIS_V2_OFF_HS_RESERVED      31
AEGIS_V2_CHECK(aegis_v2_hsphere_t, c_b, AEGIS_V2_OFF_HS_C_B);
AEGIS_V2_CHECK(aegis_v2_hsphere_t, r, AEGIS_V2_OFF_HS_R);
AEGIS_V2_CHECK(aegis_v2_hsphere_t, v_b, AEGIS_V2_OFF_HS_V_B);
AEGIS_V2_CHECK(aegis_v2_hsphere_t, human_id, AEGIS_V2_OFF_HS_HUMAN_ID);
AEGIS_V2_CHECK(aegis_v2_hsphere_t, kind, AEGIS_V2_OFF_HS_KIND);
AEGIS_V2_CHECK(aegis_v2_hsphere_t, reserved, AEGIS_V2_OFF_HS_RESERVED);

#define AEGIS_V2_OFF_REC_REC_MAGIC        0
#define AEGIS_V2_OFF_REC_VERSION          4
#define AEGIS_V2_OFF_REC_N_JOINTS         5
#define AEGIS_V2_OFF_REC_RFLAGS           6
#define AEGIS_V2_OFF_REC_POLICY_SESSION   8
#define AEGIS_V2_OFF_REC_POLICY_SEQ       16
#define AEGIS_V2_OFF_REC_PLANT_SESSION    24
#define AEGIS_V2_OFF_REC_OBS_SEQ          32
#define AEGIS_V2_OFF_REC_T_OBS_PLANT_NS   40
#define AEGIS_V2_OFF_REC_MODEL_HASH32     48
#define AEGIS_V2_OFF_REC_INFER_US         52
#define AEGIS_V2_OFF_REC_TAU_AI           56
#define AEGIS_V2_OFF_REC_OOD_SCORE        88
#define AEGIS_V2_OFF_REC_RESERVED         92
#define AEGIS_V2_OFF_REC_MAC              96
AEGIS_V2_CHECK(aegis_v2_policy_record_t, rec_magic, AEGIS_V2_OFF_REC_REC_MAGIC);
AEGIS_V2_CHECK(aegis_v2_policy_record_t, version, AEGIS_V2_OFF_REC_VERSION);
AEGIS_V2_CHECK(aegis_v2_policy_record_t, n_joints, AEGIS_V2_OFF_REC_N_JOINTS);
AEGIS_V2_CHECK(aegis_v2_policy_record_t, rflags, AEGIS_V2_OFF_REC_RFLAGS);
AEGIS_V2_CHECK(aegis_v2_policy_record_t, policy_session, AEGIS_V2_OFF_REC_POLICY_SESSION);
AEGIS_V2_CHECK(aegis_v2_policy_record_t, policy_seq, AEGIS_V2_OFF_REC_POLICY_SEQ);
AEGIS_V2_CHECK(aegis_v2_policy_record_t, plant_session, AEGIS_V2_OFF_REC_PLANT_SESSION);
AEGIS_V2_CHECK(aegis_v2_policy_record_t, obs_seq, AEGIS_V2_OFF_REC_OBS_SEQ);
AEGIS_V2_CHECK(aegis_v2_policy_record_t, t_obs_plant_ns, AEGIS_V2_OFF_REC_T_OBS_PLANT_NS);
AEGIS_V2_CHECK(aegis_v2_policy_record_t, model_hash32, AEGIS_V2_OFF_REC_MODEL_HASH32);
AEGIS_V2_CHECK(aegis_v2_policy_record_t, infer_us, AEGIS_V2_OFF_REC_INFER_US);
AEGIS_V2_CHECK(aegis_v2_policy_record_t, tau_ai, AEGIS_V2_OFF_REC_TAU_AI);
AEGIS_V2_CHECK(aegis_v2_policy_record_t, ood_score, AEGIS_V2_OFF_REC_OOD_SCORE);
AEGIS_V2_CHECK(aegis_v2_policy_record_t, reserved, AEGIS_V2_OFF_REC_RESERVED);
AEGIS_V2_CHECK(aegis_v2_policy_record_t, mac, AEGIS_V2_OFF_REC_MAC);

#define AEGIS_V2_OFF_PS_T_PLANT_NS        32
#define AEGIS_V2_OFF_PS_PLANT_STEP        40
#define AEGIS_V2_OFF_PS_Q                 48
#define AEGIS_V2_OFF_PS_DQ                80
#define AEGIS_V2_OFF_PS_TAU_APPLIED       112
#define AEGIS_V2_OFF_PS_FT_FORCE_B        144
#define AEGIS_V2_OFF_PS_FT_TORQUE_B       156
#define AEGIS_V2_OFF_PS_SKIN_NORMAL_B     168
#define AEGIS_V2_OFF_PS_SENSOR_OK         180
#define AEGIS_V2_OFF_PS_N_SPHERES         184
#define AEGIS_V2_OFF_PS_RESERVED0         188
#define AEGIS_V2_OFF_PS_SPHERES           192
#define AEGIS_V2_OFF_PS_RECORD            704
#define AEGIS_V2_OFF_PS_MAC               816
AEGIS_V2_CHECK(aegis_v2_plant_state_t, t_plant_ns, AEGIS_V2_OFF_PS_T_PLANT_NS);
AEGIS_V2_CHECK(aegis_v2_plant_state_t, plant_step, AEGIS_V2_OFF_PS_PLANT_STEP);
AEGIS_V2_CHECK(aegis_v2_plant_state_t, q, AEGIS_V2_OFF_PS_Q);
AEGIS_V2_CHECK(aegis_v2_plant_state_t, dq, AEGIS_V2_OFF_PS_DQ);
AEGIS_V2_CHECK(aegis_v2_plant_state_t, tau_applied, AEGIS_V2_OFF_PS_TAU_APPLIED);
AEGIS_V2_CHECK(aegis_v2_plant_state_t, ft_force_b, AEGIS_V2_OFF_PS_FT_FORCE_B);
AEGIS_V2_CHECK(aegis_v2_plant_state_t, ft_torque_b, AEGIS_V2_OFF_PS_FT_TORQUE_B);
AEGIS_V2_CHECK(aegis_v2_plant_state_t, skin_normal_b, AEGIS_V2_OFF_PS_SKIN_NORMAL_B);
AEGIS_V2_CHECK(aegis_v2_plant_state_t, sensor_ok, AEGIS_V2_OFF_PS_SENSOR_OK);
AEGIS_V2_CHECK(aegis_v2_plant_state_t, n_spheres, AEGIS_V2_OFF_PS_N_SPHERES);
AEGIS_V2_CHECK(aegis_v2_plant_state_t, reserved0, AEGIS_V2_OFF_PS_RESERVED0);
AEGIS_V2_CHECK(aegis_v2_plant_state_t, spheres, AEGIS_V2_OFF_PS_SPHERES);
AEGIS_V2_CHECK(aegis_v2_plant_state_t, record, AEGIS_V2_OFF_PS_RECORD);
AEGIS_V2_CHECK(aegis_v2_plant_state_t, mac, AEGIS_V2_OFF_PS_MAC);

#define AEGIS_V2_OFF_SC_ACK_PLANT_SEQ     32
#define AEGIS_V2_OFF_SC_T_PLANT_NS_ECHO   40
#define AEGIS_V2_OFF_SC_POLICY_SEQ_APPLIED 48
#define AEGIS_V2_OFF_SC_TICK              56
#define AEGIS_V2_OFF_SC_TAU_SAFE          64
#define AEGIS_V2_OFF_SC_TAU_AI_SEEN       96
#define AEGIS_V2_OFF_SC_H_JOINT           128
#define AEGIS_V2_OFF_SC_SPEED_SCALE       160
#define AEGIS_V2_OFF_SC_H_MIN_STAFF_M     164
#define AEGIS_V2_OFF_SC_H_MIN_HEAD_M      168
#define AEGIS_V2_OFF_SC_FORCE_LIMIT_N     172
#define AEGIS_V2_OFF_SC_TASK_RESIDUAL     176
#define AEGIS_V2_OFF_SC_REASONS           180
#define AEGIS_V2_OFF_SC_CLAMP             184
#define AEGIS_V2_OFF_SC_STATE             192
#define AEGIS_V2_OFF_SC_ROLE              193
#define AEGIS_V2_OFF_SC_STOP_CAT          194
#define AEGIS_V2_OFF_SC_OUT_FLAGS         195
#define AEGIS_V2_OFF_SC_CONTROLLER_PID    196
#define AEGIS_V2_OFF_SC_MAC               200
AEGIS_V2_CHECK(aegis_v2_safe_cmd_t, ack_plant_seq, AEGIS_V2_OFF_SC_ACK_PLANT_SEQ);
AEGIS_V2_CHECK(aegis_v2_safe_cmd_t, t_plant_ns_echo, AEGIS_V2_OFF_SC_T_PLANT_NS_ECHO);
AEGIS_V2_CHECK(aegis_v2_safe_cmd_t, policy_seq_applied, AEGIS_V2_OFF_SC_POLICY_SEQ_APPLIED);
AEGIS_V2_CHECK(aegis_v2_safe_cmd_t, tick, AEGIS_V2_OFF_SC_TICK);
AEGIS_V2_CHECK(aegis_v2_safe_cmd_t, tau_safe, AEGIS_V2_OFF_SC_TAU_SAFE);
AEGIS_V2_CHECK(aegis_v2_safe_cmd_t, tau_ai_seen, AEGIS_V2_OFF_SC_TAU_AI_SEEN);
AEGIS_V2_CHECK(aegis_v2_safe_cmd_t, h_joint, AEGIS_V2_OFF_SC_H_JOINT);
AEGIS_V2_CHECK(aegis_v2_safe_cmd_t, speed_scale, AEGIS_V2_OFF_SC_SPEED_SCALE);
AEGIS_V2_CHECK(aegis_v2_safe_cmd_t, h_min_staff_m, AEGIS_V2_OFF_SC_H_MIN_STAFF_M);
AEGIS_V2_CHECK(aegis_v2_safe_cmd_t, h_min_head_m, AEGIS_V2_OFF_SC_H_MIN_HEAD_M);
AEGIS_V2_CHECK(aegis_v2_safe_cmd_t, force_limit_n, AEGIS_V2_OFF_SC_FORCE_LIMIT_N);
AEGIS_V2_CHECK(aegis_v2_safe_cmd_t, task_residual, AEGIS_V2_OFF_SC_TASK_RESIDUAL);
AEGIS_V2_CHECK(aegis_v2_safe_cmd_t, reasons, AEGIS_V2_OFF_SC_REASONS);
AEGIS_V2_CHECK(aegis_v2_safe_cmd_t, clamp, AEGIS_V2_OFF_SC_CLAMP);
AEGIS_V2_CHECK(aegis_v2_safe_cmd_t, state, AEGIS_V2_OFF_SC_STATE);
AEGIS_V2_CHECK(aegis_v2_safe_cmd_t, role, AEGIS_V2_OFF_SC_ROLE);
AEGIS_V2_CHECK(aegis_v2_safe_cmd_t, stop_cat, AEGIS_V2_OFF_SC_STOP_CAT);
AEGIS_V2_CHECK(aegis_v2_safe_cmd_t, out_flags, AEGIS_V2_OFF_SC_OUT_FLAGS);
AEGIS_V2_CHECK(aegis_v2_safe_cmd_t, controller_pid, AEGIS_V2_OFF_SC_CONTROLLER_PID);
AEGIS_V2_CHECK(aegis_v2_safe_cmd_t, mac, AEGIS_V2_OFF_SC_MAC);

#define AEGIS_V2_OFF_ES_ACTION            32
#define AEGIS_V2_OFF_ES_REASON            36
#define AEGIS_V2_OFF_ES_T_WALL_NS         40
#define AEGIS_V2_OFF_ES_MAC               48
AEGIS_V2_CHECK(aegis_v2_estop_latch_t, action, AEGIS_V2_OFF_ES_ACTION);
AEGIS_V2_CHECK(aegis_v2_estop_latch_t, reason, AEGIS_V2_OFF_ES_REASON);
AEGIS_V2_CHECK(aegis_v2_estop_latch_t, t_wall_ns, AEGIS_V2_OFF_ES_T_WALL_NS);
AEGIS_V2_CHECK(aegis_v2_estop_latch_t, mac, AEGIS_V2_OFF_ES_MAC);

#define AEGIS_V2_OFF_OBS_T_PLANT_NS       32
#define AEGIS_V2_OFF_OBS_PLANT_STEP       40
#define AEGIS_V2_OFF_OBS_OBS_DIM          48
#define AEGIS_V2_OFF_OBS_QNX_STATE        50
#define AEGIS_V2_OFF_OBS_RESERVED         51
#define AEGIS_V2_OFF_OBS_OBS              52
#define AEGIS_V2_OFF_OBS_MAC              244
AEGIS_V2_CHECK(aegis_v2_obs_t, t_plant_ns, AEGIS_V2_OFF_OBS_T_PLANT_NS);
AEGIS_V2_CHECK(aegis_v2_obs_t, plant_step, AEGIS_V2_OFF_OBS_PLANT_STEP);
AEGIS_V2_CHECK(aegis_v2_obs_t, obs_dim, AEGIS_V2_OFF_OBS_OBS_DIM);
AEGIS_V2_CHECK(aegis_v2_obs_t, qnx_state, AEGIS_V2_OFF_OBS_QNX_STATE);
AEGIS_V2_CHECK(aegis_v2_obs_t, reserved, AEGIS_V2_OFF_OBS_RESERVED);
AEGIS_V2_CHECK(aegis_v2_obs_t, obs, AEGIS_V2_OFF_OBS_OBS);
AEGIS_V2_CHECK(aegis_v2_obs_t, mac, AEGIS_V2_OFF_OBS_MAC);

#define AEGIS_V2_OFF_PR_RECORD            32
#define AEGIS_V2_OFF_PR_MAC               144
AEGIS_V2_CHECK(aegis_v2_policy_reply_t, record, AEGIS_V2_OFF_PR_RECORD);
AEGIS_V2_CHECK(aegis_v2_policy_reply_t, mac, AEGIS_V2_OFF_PR_MAC);

/* ---------------- name tables (JSON uses names, never numbers) ---------------- */
static inline const char *aegis_v2_state_name(unsigned code) {
    switch (code) {
#define AEGIS_V2_X_SN(c, n, p) case c: return #n;
    AEGIS_V2_STATE_LIST(AEGIS_V2_X_SN)
#undef AEGIS_V2_X_SN
    default: return "UNKNOWN";
    }
}

static inline int aegis_v2_state_priority(unsigned code) {
    switch (code) {
#define AEGIS_V2_X_SP(c, n, p) case c: return p;
    AEGIS_V2_STATE_LIST(AEGIS_V2_X_SP)
#undef AEGIS_V2_X_SP
    default: return -1;
    }
}

static inline const char *aegis_v2_reason_name(unsigned bit) {
    switch (bit) {
#define AEGIS_V2_X_RN(b, n) case b: return #n;
    AEGIS_V2_REASON_LIST(AEGIS_V2_X_RN)
#undef AEGIS_V2_X_RN
    default: return "UNKNOWN";
    }
}

static inline const char *aegis_v2_reject_name(int rej) {
    switch (rej) {
#define AEGIS_V2_X_RJN(E, s) case AEGIS_REJ_##E: return #s;
    AEGIS_V2_REJECT_LIST(AEGIS_V2_X_RJN)
#undef AEGIS_V2_X_RJN
    default: return "ok";
    }
}

static inline const char *aegis_v2_role_name(unsigned role) {
    return role == AEGIS_V2_ROLE_PRIMARY ? "PRIMARY" : role == AEGIS_V2_ROLE_SHADOW ? "SHADOW" : "NONE";
}

static inline const char *aegis_v2_stop_name(unsigned s) {
    switch (s) {
    case AEGIS_V2_STOP_SS1: return "SS1";
    case AEGIS_V2_STOP_SS2: return "SS2";
    case AEGIS_V2_STOP_STO_BRAKE: return "STO_BRAKE";
    default: return "NONE";
    }
}

static inline unsigned aegis_v2_frame_len(unsigned msg_type) {
    switch (msg_type) {
    case AEGIS_V2_MSG_PLANT_STATE:  return AEGIS_V2_LEN_PLANT_STATE;
    case AEGIS_V2_MSG_SAFE_CMD:     return AEGIS_V2_LEN_SAFE_CMD;
    case AEGIS_V2_MSG_ESTOP_LATCH:  return AEGIS_V2_LEN_ESTOP_LATCH;
    case AEGIS_V2_MSG_OBS:          return AEGIS_V2_LEN_OBS;
    case AEGIS_V2_MSG_POLICY_REPLY: return AEGIS_V2_LEN_POLICY_REPLY;
    default: return 0;
    }
}

#endif /* AEGIS_PROTO_V2_H */
