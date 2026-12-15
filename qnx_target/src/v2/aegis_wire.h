/*
 * AEGIS v2 frame sealing and structural/MAC validation (contract §3.2, §3.3, §3.9).
 *
 * aegis_v2_seal(): writes the 16-byte truncated HMAC-SHA256 tag into the last 16 bytes.
 * aegis_v2_check(): applies the receive rules that do not need session state, in the
 * normative order: len -> magic -> version -> msg_type -> n_joints/robot -> flags -> MAC
 * -> padding. Returns AEGIS_REJ_OK or the first failing AEGIS_REJ_* cause.
 */
#ifndef AEGIS_WIRE_H
#define AEGIS_WIRE_H

#include <math.h>
#include <stdint.h>
#include <string.h>

#include "aegis_proto_v2.h"
#include "aegis_sha256.h"

static inline void aegis_v2_mac(const uint8_t key[AEGIS_V2_KEY_LEN], const void *frame, size_t len,
                                uint8_t tag[AEGIS_V2_MAC_LEN]) {
    uint8_t full[32];
    aegis_hmac_sha256(key, AEGIS_V2_KEY_LEN, frame, len - AEGIS_V2_MAC_LEN, full);
    memcpy(tag, full, AEGIS_V2_MAC_LEN);
}

/* Returns 0 on success, -1 if len does not match msg_type. */
static inline int aegis_v2_seal(unsigned msg_type, const uint8_t key[AEGIS_V2_KEY_LEN], void *buf, size_t len) {
    if (len != aegis_v2_frame_len(msg_type) && !(msg_type == 0 && len == AEGIS_V2_LEN_POLICY_RECORD)) {
        return -1;
    }
    uint8_t *b = (uint8_t *)buf;
    aegis_v2_mac(key, b, len, b + len - AEGIS_V2_MAC_LEN);
    return 0;
}

/* Seal a 112-byte policy record (its own MAC; k2 for P, k6 for U). */
static inline void aegis_v2_seal_record(const uint8_t key[AEGIS_V2_KEY_LEN], aegis_v2_policy_record_t *r) {
    aegis_v2_mac(key, r, sizeof(*r), r->mac);
}

static inline int aegis_v2_mac_ok(const uint8_t key[AEGIS_V2_KEY_LEN], const void *frame, size_t len) {
    uint8_t tag[AEGIS_V2_MAC_LEN];
    aegis_v2_mac(key, frame, len, tag);
    return aegis_ct_equal(tag, (const uint8_t *)frame + len - AEGIS_V2_MAC_LEN, AEGIS_V2_MAC_LEN);
}

static inline int aegis_v2_bytes_zero(const void *p, size_t n) {
    const uint8_t *b = (const uint8_t *)p;
    uint8_t acc = 0;
    for (size_t i = 0; i < n; ++i) {
        acc |= b[i];
    }
    return acc == 0;
}

static inline uint32_t aegis_v2_known_flags(unsigned msg_type) {
    switch (msg_type) {
    case AEGIS_V2_MSG_PLANT_STATE: return AEGIS_V2_PSF_KNOWN;
    case AEGIS_V2_MSG_OBS:         return AEGIS_V2_OBSF_KNOWN;
    default:                       return 0u;
    }
}

/* Per-type padding / reserved / unused-slot rules. */
static inline int aegis_v2_padding_ok(unsigned msg_type, const uint8_t *buf) {
    switch (msg_type) {
    case AEGIS_V2_MSG_PLANT_STATE: {
        aegis_v2_plant_state_t ps;
        memcpy(&ps, buf, sizeof(ps));
        unsigned n = ps.hdr.n_joints;
        if (n > AEGIS_V2_MAX_JOINTS) {
            return 0;
        }
        for (unsigned j = n; j < AEGIS_V2_MAX_JOINTS; ++j) {
            if (!aegis_v2_bytes_zero(&ps.q[j], 4) || !aegis_v2_bytes_zero(&ps.dq[j], 4) ||
                !aegis_v2_bytes_zero(&ps.tau_applied[j], 4)) {
                return 0;
            }
        }
        if (ps.reserved0 != 0 || ps.n_spheres > AEGIS_V2_MAX_HSPHERES ||
            (ps.sensor_ok & ~AEGIS_V2_SENSOR_KNOWN) != 0) {
            return 0;
        }
        for (unsigned k = 0; k < AEGIS_V2_MAX_HSPHERES; ++k) {
            if (k >= ps.n_spheres) {
                if (!aegis_v2_bytes_zero(&ps.spheres[k], sizeof(ps.spheres[k]))) {
                    return 0;
                }
            } else if (ps.spheres[k].reserved != 0 || ps.spheres[k].kind < AEGIS_V2_HK_STAFF ||
                       ps.spheres[k].kind > AEGIS_V2_HK_PATIENT_CONTACT_OK) {
                return 0;
            }
        }
        if (!(ps.hdr.flags & AEGIS_V2_PSF_HAS_POLICY_RECORD)) {
            if (!aegis_v2_bytes_zero(&ps.record, sizeof(ps.record))) {
                return 0;
            }
        } else if (ps.record.reserved != 0 || (ps.record.rflags & ~AEGIS_V2_RF_KNOWN) != 0) {
            return 0;
        } else {
            for (unsigned j = n; j < AEGIS_V2_MAX_JOINTS; ++j) {
                if (!aegis_v2_bytes_zero(&ps.record.tau_ai[j], 4)) {
                    return 0;
                }
            }
        }
        return 1;
    }
    case AEGIS_V2_MSG_SAFE_CMD: {
        aegis_v2_safe_cmd_t sc;
        memcpy(&sc, buf, sizeof(sc));
        unsigned n = sc.hdr.n_joints;
        for (unsigned j = n; j < AEGIS_V2_MAX_JOINTS && j < AEGIS_V2_MAX_JOINTS; ++j) {
            if (!aegis_v2_bytes_zero(&sc.tau_safe[j], 4) || !aegis_v2_bytes_zero(&sc.tau_ai_seen[j], 4) ||
                !aegis_v2_bytes_zero(&sc.h_joint[j], 4) || sc.clamp[j] != 0) {
                return 0;
            }
        }
        return 1;
    }
    case AEGIS_V2_MSG_ESTOP_LATCH: {
        aegis_v2_estop_latch_t es;
        memcpy(&es, buf, sizeof(es));
        /* §3.7: only action 1 (LATCH) is valid; reason is 1 OPERATOR .. 4 TEST (integrator: found by the fuzz V2-DIFF
         * differential and proto-py Q-3.4 once qnx-core merged). */
        return es.action == AEGIS_V2_ESTOP_ACTION_LATCH && es.reason >= 1u && es.reason <= 4u;
    }
    case AEGIS_V2_MSG_OBS: {
        aegis_v2_obs_t ob;
        memcpy(&ob, buf, sizeof(ob));
        if (ob.reserved != 0 || ob.obs_dim > AEGIS_V2_OBS_MAX) {
            return 0;
        }
        for (unsigned i = ob.obs_dim; i < AEGIS_V2_OBS_MAX; ++i) {
            if (!aegis_v2_bytes_zero(&ob.obs[i], 4)) {
                return 0;
            }
        }
        return 1;
    }
    default:
        return 1;
    }
}

/*
 * Structural + MAC check. expect_n / expect_robot == 0 means "don't check".
 * The ESTOP_LATCH MAC failure is reported as AEGIS_REJ_ESTOP_MAC.
 */
static inline int aegis_v2_check(unsigned msg_type, const uint8_t key[AEGIS_V2_KEY_LEN], const void *frame,
                                 size_t len, unsigned expect_n, unsigned expect_robot) {
    const uint8_t *b = (const uint8_t *)frame;
    if (len != aegis_v2_frame_len(msg_type) || len < AEGIS_V2_LEN_HEADER) {
        return AEGIS_REJ_LEN;
    }
    aegis_v2_header_t h;
    memcpy(&h, b, sizeof(h));
    if (h.magic != AEGIS_V2_MAGIC) {
        return AEGIS_REJ_MAGIC;
    }
    if (h.version != AEGIS_V2_VERSION) {
        return AEGIS_REJ_VERSION;
    }
    if (h.msg_type != msg_type) {
        return AEGIS_REJ_TYPE;
    }
    if (h.n_joints < 1 || h.n_joints > AEGIS_V2_MAX_JOINTS || (expect_n && h.n_joints != expect_n)) {
        return AEGIS_REJ_NJOINTS;
    }
    if (expect_robot && h.robot_id != expect_robot) {
        return AEGIS_REJ_ROBOT;
    }
    if ((h.flags & ~aegis_v2_known_flags(msg_type)) != 0) {
        return AEGIS_REJ_FLAGS;
    }
    if (!aegis_v2_mac_ok(key, b, len)) {
        return msg_type == AEGIS_V2_MSG_ESTOP_LATCH ? AEGIS_REJ_ESTOP_MAC : AEGIS_REJ_MAC;
    }
    if (!aegis_v2_padding_ok(msg_type, b)) {
        return AEGIS_REJ_PADDING;
    }
    return AEGIS_REJ_OK;
}

#endif /* AEGIS_WIRE_H */
