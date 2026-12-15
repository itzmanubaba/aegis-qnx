/*
 * Receive-rule tests (contract §3.9): every reject cause, pin/peer/session switch, replay, seq jump,
 * non-finite on every float field class and every joint, plausibility, embedded policy record rules,
 * ESTOP_LATCH from any source, sensor-fault conditions.
 */
#include <stdio.h>
#include <string.h>

#include "aegis_rx.h"
#include "robot_gen3.h"
#include "tcheck.h"

static uint8_t K1[32], K2[32], K4[32], K6[32];
static const uint64_t SESS = 0x1122334455667788ull, PSESS = 0x99AA99AA99AA99AAull;

static void build(aegis_v2_plant_state_t *ps, uint64_t seq, uint64_t t_ns, int with_rec, uint64_t pseq) {
    const aegis_robot_t *rb = &aegis_robot_gen3;
    memset(ps, 0, sizeof(*ps));
    ps->hdr.magic = AEGIS_V2_MAGIC;
    ps->hdr.version = 2;
    ps->hdr.msg_type = AEGIS_V2_MSG_PLANT_STATE;
    ps->hdr.n_joints = 7;
    ps->hdr.robot_id = AEGIS_V2_ROBOT_GEN3;
    ps->hdr.session_id = SESS;
    ps->hdr.seq = seq;
    ps->t_plant_ns = t_ns;
    ps->plant_step = seq;
    for (int j = 0; j < 7; ++j) ps->q[j] = (float)rb->home_q[j];
    ps->sensor_ok = 7;
    ps->skin_normal_b[2] = 1.0f;
    if (with_rec) {
        ps->hdr.flags = AEGIS_V2_PSF_HAS_POLICY_RECORD;
        aegis_v2_policy_record_t *r = &ps->record;
        r->rec_magic = AEGIS_V2_REC_MAGIC_P;
        r->version = 2;
        r->n_joints = 7;
        r->rflags = AEGIS_V2_RF_VALID;
        r->policy_session = PSESS;
        r->policy_seq = pseq;
        r->plant_session = SESS;
        r->obs_seq = seq > 2 ? seq - 2 : seq;
        for (int j = 0; j < 7; ++j) r->tau_ai[j] = 1.0f + (float)j;
        aegis_v2_seal_record(K2, r);
    }
    aegis_v2_seal(AEGIS_V2_MSG_PLANT_STATE, K1, ps, sizeof(*ps));
}

static aegis_peer_t P(uint32_t a, uint16_t p) {
    aegis_peer_t x = { a, p, 0 };
    return x;
}

int main(void) {
    for (int j = 0; j < 32; ++j) {
        K1[j] = (uint8_t)(j + 1);
        K2[j] = (uint8_t)(j + 2);
        K4[j] = (uint8_t)(j + 4);
        K6[j] = (uint8_t)(j + 6);
    }
    aegis_rx_t r;
    aegis_rx_init(&r, &aegis_robot_gen3, K1, K2, K4);
    aegis_v2_plant_state_t ps;
    const aegis_peer_t A = P(0x0100007f, 4000), B = P(0x0200007f, 4001);
    uint64_t now = 5000000000ull;

    build(&ps, 1, 1000000, 1, 1);
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now) == AEGIS_REJ_OK, "first packet accepted");
    CHECK(r.pinned && r.session == SESS && r.pol_new && r.pol_seq == 1, "pinned + policy accepted");
    aegis_shield_in_t in;
    aegis_rx_take(&r, now, 0, 0, 0.0, &in);
    CHECK(in.have_state && in.state_new && in.pol_new && in.tau_ai[6] == 7.0, "take(): state + policy");

    /* length / truncation */
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps) - 1, 0, A, now) == AEGIS_REJ_LEN, "short -> len");
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 1, A, now) == AEGIS_REJ_LEN, "MSG_TRUNC -> len");
    uint8_t junk[64] = { 0 };
    CHECK(aegis_rx_datagram(&r, junk, 10, 0, A, now) == AEGIS_REJ_LEN, "tiny -> len");
    /* magic / version / type */
    build(&ps, 2, 2000000, 0, 0);
    ps.hdr.magic ^= 1;
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now) == AEGIS_REJ_MAGIC, "magic");
    build(&ps, 2, 2000000, 0, 0);
    ps.hdr.version = 1;
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now) == AEGIS_REJ_VERSION, "version");
    build(&ps, 2, 2000000, 0, 0);
    ps.hdr.msg_type = AEGIS_V2_MSG_SAFE_CMD;
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now) == AEGIS_REJ_TYPE, "type");
    build(&ps, 2, 2000000, 0, 0);
    ps.hdr.n_joints = 2;
    aegis_v2_seal(1, K1, &ps, sizeof(ps));
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now) == AEGIS_REJ_NJOINTS, "njoints");
    build(&ps, 2, 2000000, 0, 0);
    ps.hdr.robot_id = 1;
    aegis_v2_seal(1, K1, &ps, sizeof(ps));
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now) == AEGIS_REJ_ROBOT, "robot");
    build(&ps, 2, 2000000, 0, 0);
    ps.hdr.flags = 0x80;
    aegis_v2_seal(1, K1, &ps, sizeof(ps));
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now) == AEGIS_REJ_FLAGS, "flags");
    /* L-01: integrity-valid but wrong key / forged MAC */
    build(&ps, 2, 2000000, 0, 0);
    aegis_v2_seal(1, K6, &ps, sizeof(ps));
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now) == AEGIS_REJ_MAC, "wrong key -> mac");
    build(&ps, 2, 2000000, 0, 0);
    ps.mac[0] ^= 0x01;
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now) == AEGIS_REJ_MAC, "flipped MAC bit -> mac");
    build(&ps, 2, 2000000, 0, 0);
    ps.q[0] = 0.5f; /* tampered after sealing */
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now) == AEGIS_REJ_MAC, "tampered body -> mac");
    /* padding */
    build(&ps, 2, 2000000, 0, 0);
    ps.q[7] = 1.0f;
    aegis_v2_seal(1, K1, &ps, sizeof(ps));
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now) == AEGIS_REJ_PADDING, "unused joint slot -> padding");
    CHECK(r.last_seq == 1, "no reject advanced last_seq");

    /* peer / session pin: within 500 ms a different peer or session is rejected */
    build(&ps, 2, 2000000, 0, 0);
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, B, now + 1000000) == AEGIS_REJ_PEER, "other peer -> peer");
    build(&ps, 2, 2000000, 0, 0);
    ps.hdr.session_id = 77;
    aegis_v2_seal(1, K1, &ps, sizeof(ps));
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now + 1000000) == AEGIS_REJ_SESSION, "other session -> session");
    /* replay + seq jump */
    build(&ps, 1, 1000000, 0, 0);
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now + 1000000) == AEGIS_REJ_REPLAY, "replay");
    build(&ps, 1 + 100001, 2000000, 0, 0);
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now + 1000000) == AEGIS_REJ_SEQ_JUMP, "seq jump");
    build(&ps, UINT64_MAX, 2000000, 0, 0);
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now + 1000000) == AEGIS_REJ_SEQ_JUMP, "seq max -> seq_jump");

    /* non-finite on every joint (q, dq, tau_applied) and on sphere / ft fields */
    const float bad[3] = { NAN, INFINITY, -INFINITY };
    uint64_t seq = 2;
    for (int j = 0; j < 7; ++j) {
        for (int b = 0; b < 3; ++b) {
            for (int f = 0; f < 3; ++f) {
                build(&ps, seq, 2000000, 0, 0);
                if (f == 0) ps.q[j] = bad[b];
                if (f == 1) ps.dq[j] = bad[b];
                if (f == 2) ps.tau_applied[j] = bad[b];
                aegis_v2_seal(1, K1, &ps, sizeof(ps));
                CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now + 1000000) == AEGIS_REJ_NONFINITE,
                      "j%d field%d bad%d -> nonfinite", j, f, b);
            }
        }
    }
    build(&ps, seq, 2000000, 0, 0);
    ps.n_spheres = 1;
    ps.spheres[0].kind = 1;
    ps.spheres[0].r = NAN;
    aegis_v2_seal(1, K1, &ps, sizeof(ps));
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now + 1000000) == AEGIS_REJ_NONFINITE, "sphere r NaN");
    CHECK(r.bad_streak >= 3, "bad streak counted (%u)", r.bad_streak);
    aegis_rx_take(&r, now + 1000000, 0, 0, 0.0, &in);
    CHECK(in.sensor_fault_cond && (in.state_bad_reason & 1), "3 consecutive bad -> sensor_fault_cond");
    /* implausible: huge, beyond q_hard+0.2, velocity, jump */
    build(&ps, seq, 2000000, 0, 0);
    ps.q[3] = 1e30f;
    aegis_v2_seal(1, K1, &ps, sizeof(ps));
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now + 1000000) == AEGIS_REJ_IMPLAUSIBLE, "huge q");
    build(&ps, seq, 2000000, 0, 0);
    ps.dq[2] = (float)(3.01 * aegis_robot_gen3.dq_max[2]);
    aegis_v2_seal(1, K1, &ps, sizeof(ps));
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now + 1000000) == AEGIS_REJ_IMPLAUSIBLE, "dq > 3 dq_max");
    build(&ps, seq, 2000000, 0, 0);
    ps.q[0] += 0.05f; /* 1 ms later: allowed 3*1.39*0.001+0.01 = 0.014 */
    aegis_v2_seal(1, K1, &ps, sizeof(ps));
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now + 1000000) == AEGIS_REJ_IMPLAUSIBLE, "jump in q");
    /* a good packet clears the streak */
    build(&ps, seq, 2000000, 0, 0);
    ps.q[0] += 0.005f;
    aegis_v2_seal(1, K1, &ps, sizeof(ps));
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now + 1000000) == AEGIS_REJ_OK, "small move accepted");
    CHECK(r.bad_streak == 0, "streak cleared");
    ++seq;

    /* policy record rules */
    build(&ps, seq, 3000000, 1, 1);  /* same policy_seq as the first -> no news */
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now + 2000000) == AEGIS_REJ_OK, "state ok");
    CHECK(!r.pol_new, "same policy_seq = no news");
    ++seq;
    build(&ps, seq, 4000000, 1, 2);
    ps.record.rec_magic = AEGIS_V2_REC_MAGIC_U;
    aegis_v2_seal_record(K6, &ps.record);
    aegis_v2_seal(1, K1, &ps, sizeof(ps));
    uint64_t wt = r.rejects[AEGIS_REJ_POLICY_WRONG_TWIN];
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now + 3000000) == AEGIS_REJ_OK && !r.pol_new &&
          r.rejects[AEGIS_REJ_POLICY_WRONG_TWIN] == wt + 1, "unprotected-twin record -> policy_wrong_twin");
    ++seq;
    build(&ps, seq, 5000000, 1, 2);
    ps.record.tau_ai[0] = 105.0f; /* plantd tampering with the record: k2 MAC fails */
    aegis_v2_seal(1, K1, &ps, sizeof(ps));
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now + 4000000) == AEGIS_REJ_OK && !r.pol_new &&
          r.rejects[AEGIS_REJ_POLICY_MAC] == 1, "tampered record -> policy_mac");
    ++seq;
    build(&ps, seq, 6000000, 1, 2);
    ps.record.plant_session = 5;
    aegis_v2_seal_record(K2, &ps.record);
    aegis_v2_seal(1, K1, &ps, sizeof(ps));
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now + 5000000) == AEGIS_REJ_OK &&
          r.rejects[AEGIS_REJ_POLICY_SESSION] == 1, "record for another plant session -> policy_session");
    ++seq;
    build(&ps, seq, 7000000, 1, 2);
    ps.record.obs_seq = seq - 16;
    aegis_v2_seal_record(K2, &ps.record);
    aegis_v2_seal(1, K1, &ps, sizeof(ps));
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now + 6000000) == AEGIS_REJ_OK &&
          r.rejects[AEGIS_REJ_POLICY_STALE] == 1, "obs_seq 16 behind -> policy_stale");
    ++seq;
    build(&ps, seq, 8000000, 1, 3);
    ps.record.tau_ai[4] = NAN;
    aegis_v2_seal_record(K2, &ps.record);
    aegis_v2_seal(1, K1, &ps, sizeof(ps));
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now + 7000000) == AEGIS_REJ_OK && r.pol_new &&
          r.pol_nonfinite, "NaN tau_ai with valid MAC -> accepted as POLICY_FAULT input, never as 0");
    aegis_rx_take(&r, now + 7000000, 0, 0, 0.0, &in);
    CHECK(in.pol_nonfinite && !r.pol_nonfinite, "take() moves and clears policy latches");
    ++seq;
    build(&ps, seq, 9000000, 1, 1);
    ps.record.policy_session = PSESS + 1;
    aegis_v2_seal_record(K2, &ps.record);
    aegis_v2_seal(1, K1, &ps, sizeof(ps));
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, A, now + 8000000) == AEGIS_REJ_OK && r.pol_session_new,
          "new policy_session flagged");
    ++seq;

    /* ESTOP_LATCH: any source, latch-only, MAC k4 */
    aegis_v2_estop_latch_t es;
    memset(&es, 0, sizeof(es));
    es.hdr.magic = AEGIS_V2_MAGIC;
    es.hdr.version = 2;
    es.hdr.msg_type = AEGIS_V2_MSG_ESTOP_LATCH;
    es.hdr.n_joints = 7;
    es.hdr.robot_id = 2;
    es.hdr.seq = 1;
    es.action = 1;
    es.reason = 2;
    aegis_v2_seal(AEGIS_V2_MSG_ESTOP_LATCH, K1, &es, sizeof(es));
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&es, sizeof(es), 0, B, now) == AEGIS_REJ_ESTOP_MAC, "estop wrong key");
    aegis_v2_seal(AEGIS_V2_MSG_ESTOP_LATCH, K4, &es, sizeof(es));
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&es, sizeof(es), 0, B, now) == AEGIS_REJ_OK && r.estop_rx,
          "estop from another peer latches");
    es.action = 0;
    aegis_v2_seal(AEGIS_V2_MSG_ESTOP_LATCH, K4, &es, sizeof(es));
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&es, sizeof(es), 0, B, now) == AEGIS_REJ_PADDING, "estop action != 1 rejected (no reset over UDP)");

    /* session switch after 500 ms of silence from the pinned peer */
    const uint64_t later = r.last_valid_ns + 501000000ull;
    build(&ps, 1, 1000000, 1, 1);
    ps.hdr.session_id = 0xBEEF;
    ps.record.plant_session = 0xBEEF;
    aegis_v2_seal_record(K2, &ps.record);
    aegis_v2_seal(1, K1, &ps, sizeof(ps));
    CHECK(aegis_rx_datagram(&r, (uint8_t *)&ps, sizeof(ps), 0, B, later) == AEGIS_REJ_OK, "switch after 500 ms");
    CHECK(r.session == 0xBEEF && r.peer.addr == B.addr && r.session_changes == 1, "re-pinned, session_changes=1");
    aegis_rx_take(&r, later, 0, 0, 0.0, &in);
    CHECK(in.plant_session_changed, "PLANT_SESSION_CHANGED flagged");
    /* no accepted state for > 10 ms -> sensor fault condition */
    aegis_rx_take(&r, later + 11000000ull, 0, 0, 0.0, &in);
    CHECK(in.sensor_fault_cond, "no state for 11 ms -> sensor_fault_cond");

    printf("rejects:");
    for (int k = 0; k < AEGIS_REJ_COUNT; ++k) printf(" %s=%llu", aegis_v2_reject_name(k), (unsigned long long)r.rejects[k]);
    printf("\n");
    TDONE("test_rx");
}
