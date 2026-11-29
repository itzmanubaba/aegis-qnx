/*
 * AEGIS-QNX shared wire protocol + shared-memory layout.
 *
 * WIRE STRUCTS ARE FROZEN: both packets are packed, little-endian, 56 bytes,
 * and mirrored by host_sim/aegis_proto.py (PLANT_FMT / CMD_FMT). The layout is
 * cross-checked by host_sim/tests/test_protocol_sync.py and by the C unit tests.
 */
#ifndef AEGIS_PROTOCOL_H
#define AEGIS_PROTOCOL_H

#include <stdint.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

#define AEGIS_MAGIC            0xAE615800u
#define AEGIS_PROTO_VERSION    1u
#define AEGIS_NUM_JOINTS       2u
#define AEGIS_SHM_NAME         "/aegis_state"
#define AEGIS_SHM_MAGIC        0xAE615EEDu
#define AEGIS_SHM_LAYOUT       2u

#define AEGIS_UDP_CTRL_PORT    5555u
#define AEGIS_UDP_TELEM_PORT   5556u

/* Plant packet flags */
#define AEGIS_FLAG_POLICY_VALID   0x0001u  /* tau_ai is a fresh AI policy output       */
#define AEGIS_FLAG_FAULT_INJECTED 0x0002u  /* host-side fault injector is active        */

/* QNX Pulse Codes */
#define AEGIS_PULSE_TICK       (_PULSE_CODE_MINAVAIL + 1)
#define AEGIS_PULSE_HEARTBEAT  (_PULSE_CODE_MINAVAIL + 2)
#define AEGIS_PULSE_ESTOP      (_PULSE_CODE_MINAVAIL + 3)

/* Safety State Machine */
typedef enum {
    AEGIS_STATE_INIT        = 0,
    AEGIS_STATE_NOMINAL     = 1,
    AEGIS_STATE_CBF_CLAMPED = 2,
    AEGIS_STATE_WATCHDOG    = 3,
    AEGIS_STATE_FAILOVER    = 4,
    AEGIS_STATE_ESTOP       = 5
} aegis_state_t;

/* Controller Role */
typedef enum {
    AEGIS_ROLE_NONE    = 0,
    AEGIS_ROLE_PRIMARY = 1,
    AEGIS_ROLE_SHADOW  = 2
} aegis_role_t;

/* Host -> QNX: Current physics state + untrusted AI policy torque command (56 bytes) */
typedef struct __attribute__((packed)) {
    uint32_t magic;
    uint16_t version;
    uint16_t flags;                      /* AEGIS_FLAG_* */
    uint64_t seq;
    uint64_t host_timestamp_ns;
    float    q[AEGIS_NUM_JOINTS];        /* Joint positions (rad) */
    float    dq[AEGIS_NUM_JOINTS];       /* Joint velocities (rad/s) */
    float    tau_ai[AEGIS_NUM_JOINTS];   /* Untrusted AI torque command (Nm) */
    uint32_t crc32;                      /* CRC-32 (zlib) over bytes [0, offsetof(crc32)) */
    uint32_t reserved;
} aegis_plant_packet_t;

/* QNX -> Host: Safety-filtered torque command + supervisor telemetry (56 bytes) */
typedef struct __attribute__((packed)) {
    uint32_t magic;
    uint16_t version;
    uint16_t state;                      /* aegis_state_t */
    uint64_t seq;                        /* echo of the plant packet seq this answers */
    uint64_t qnx_tick_count;
    float    tau_safe[AEGIS_NUM_JOINTS]; /* Filtered safe torque (Nm) */
    float    cbf_margin[AEGIS_NUM_JOINTS]; /* Braking-distance barrier h(q,dq) (rad) */
    uint32_t active_role;                /* aegis_role_t */
    uint32_t clamp_events;               /* CBF intervention episodes */
    uint32_t failover_count;
    uint32_t crc32;                      /* CRC-32 (zlib) over bytes [0, offsetof(crc32)) */
} aegis_cmd_packet_t;

#if defined(__STDC_VERSION__) && __STDC_VERSION__ >= 201112L
_Static_assert(sizeof(aegis_plant_packet_t) == 56, "aegis_plant_packet_t must be 56 bytes");
_Static_assert(sizeof(aegis_cmd_packet_t) == 56, "aegis_cmd_packet_t must be 56 bytes");
_Static_assert(offsetof(aegis_plant_packet_t, crc32) == 48, "plant crc32 offset");
_Static_assert(offsetof(aegis_cmd_packet_t, crc32) == 52, "cmd crc32 offset");
#endif

/*
 * Seqlock-protected control snapshot. Single writer: whichever controller
 * currently owns the UDP control port (shm->port_owner).
 */
typedef struct {
    uint64_t tick_count;
    uint64_t last_seq;
    uint64_t t_ns;                           /* CLOCK_MONOTONIC of this snapshot */
    float    q[AEGIS_NUM_JOINTS];
    float    dq[AEGIS_NUM_JOINTS];
    float    tau_ai[AEGIS_NUM_JOINTS];       /* untrusted policy command as received */
    float    tau_in[AEGIS_NUM_JOINTS];       /* actual filter input (policy or safe-stop) */
    float    tau_safe[AEGIS_NUM_JOINTS];     /* filter output sent to the plant */
    float    cbf_margin[AEGIS_NUM_JOINTS];
    uint32_t state;                          /* aegis_state_t */
    uint32_t active_role;                    /* aegis_role_t */
    uint32_t clamp_mask;                     /* AEGIS_CBF_* bits of the last tick */
    uint32_t clamp_events;                   /* CBF intervention episodes */
    uint32_t clamp_ticks;                    /* ticks with an active intervention */
    uint32_t watchdog_events;
    uint32_t estop_events;
    uint32_t failover_count;
    uint32_t crc_rejects;
    uint32_t limit_violations;               /* ticks with q outside [q_min, q_max] */
    uint32_t peer_ip;                        /* network byte order */
    uint16_t peer_port;                      /* network byte order */
    uint16_t has_peer;
} aegis_snapshot_t;

/* Shared Memory State Mirror between ResMgr, Primary, and N+1 Shadow */
typedef struct {
    uint32_t magic;                          /* AEGIS_SHM_MAGIC once initialised */
    uint32_t layout;                         /* AEGIS_SHM_LAYOUT */

    /* ---- seqlock snapshot (writer: port owner) ---- */
    volatile uint64_t seqlock;               /* Even = stable, Odd = write in progress */
    aegis_snapshot_t  snap;

    /* ---- primary-owned ---- */
    volatile int32_t  primary_pid;
    volatile uint32_t handover_req;          /* 1 = respawned primary wants the port back */
    volatile uint64_t primary_hb_ns;         /* heartbeat, every tick */

    /* ---- shadow-owned ---- */
    volatile int32_t  shadow_pid;
    volatile uint32_t shadow_active;         /* 1 = shadow is driving the plant */
    volatile uint64_t shadow_hb_ns;
    volatile uint64_t lockstep_checks;       /* standby re-evaluations of primary output */
    volatile uint64_t lockstep_mismatch;     /* must stay 0: same law, same inputs */
    volatile uint32_t respawn_count;
    volatile uint32_t reserved0;

    /* ---- resmgr-owned (operator commands) ---- */
    volatile int32_t  resmgr_pid;
    volatile uint32_t estop_latched;
    volatile uint32_t cmd_respawn_seq;       /* bumped by "RESPAWN" on /dev/aegis/cmd */
    volatile uint32_t cmd_reset_seq;         /* bumped by "RESET_COUNTERS" */

    /* ---- arbitration (CAS) ---- */
    volatile uint32_t port_owner;            /* aegis_role_t currently bound to UDP :5555 */
    volatile uint32_t reserved1;
} aegis_shared_state_t;

#define AEGIS_LOAD(x)      __atomic_load_n(&(x), __ATOMIC_ACQUIRE)
#define AEGIS_STORE(x, v)  __atomic_store_n(&(x), (v), __ATOMIC_RELEASE)
#define AEGIS_INC(x)       __atomic_add_fetch(&(x), 1, __ATOMIC_ACQ_REL)

/* Seqlock writer: caller must be the single snapshot owner. Lock-free, O(1). */
static inline void aegis_snapshot_publish(aegis_shared_state_t *shm, const aegis_snapshot_t *s) {
    __atomic_add_fetch(&shm->seqlock, 1, __ATOMIC_ACQ_REL);   /* -> odd */
    __atomic_thread_fence(__ATOMIC_RELEASE);
    shm->snap = *s;
    __atomic_thread_fence(__ATOMIC_RELEASE);
    __atomic_add_fetch(&shm->seqlock, 1, __ATOMIC_ACQ_REL);   /* -> even */
}

/* Seqlock reader: bounded retries keep it deterministic. Returns 1 on a consistent copy. */
static inline int aegis_snapshot_read(const aegis_shared_state_t *shm, aegis_snapshot_t *out) {
    for (int attempt = 0; attempt < 64; ++attempt) {
        uint64_t s1 = __atomic_load_n(&shm->seqlock, __ATOMIC_ACQUIRE);
        if (s1 & 1u) {
            continue;
        }
        *out = *(const aegis_snapshot_t *)&shm->snap;
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        uint64_t s2 = __atomic_load_n(&shm->seqlock, __ATOMIC_ACQUIRE);
        if (s1 == s2) {
            return 1;
        }
    }
    return 0;
}

static inline const char *aegis_state_name(uint32_t s) {
    switch (s) {
    case AEGIS_STATE_INIT:        return "INIT";
    case AEGIS_STATE_NOMINAL:     return "NOMINAL";
    case AEGIS_STATE_CBF_CLAMPED: return "CBF_CLAMPED";
    case AEGIS_STATE_WATCHDOG:    return "WATCHDOG";
    case AEGIS_STATE_FAILOVER:    return "FAILOVER";
    case AEGIS_STATE_ESTOP:       return "ESTOP";
    default:                      return "UNKNOWN";
    }
}

static inline const char *aegis_role_name(uint32_t r) {
    switch (r) {
    case AEGIS_ROLE_PRIMARY: return "PRIMARY";
    case AEGIS_ROLE_SHADOW:  return "SHADOW";
    default:                 return "NONE";
    }
}

/* CRC-32 (IEEE 802.3, reflected 0xEDB88320) -- bit-identical to Python zlib.crc32 */
static inline uint32_t aegis_crc32(const void *data, size_t len) {
    const uint8_t *p = (const uint8_t *)data;
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; ++i) {
        crc ^= p[i];
        for (int b = 0; b < 8; ++b) {
            crc = (crc >> 1) ^ (0xEDB88320u & (-(crc & 1u)));
        }
    }
    return ~crc;
}

#ifdef __cplusplus
}
#endif

#endif /* AEGIS_PROTOCOL_H */
