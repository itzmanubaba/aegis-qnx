/*
 * libFuzzer harness: the real v1 receive + control step (aegis_ctrl_drain / aegis_ctrl_step,
 * the code the QNX primary and shadow run every 1 ms tick), driven through a real datagram
 * socket (AF_UNIX socketpair: same recvfrom()/truncation semantics as UDP, no port bound).
 *
 * Input = a sequence of records:  ctl:u8  len:u16  payload[len % 1501]
 *   ctl bit0     end the tick after this datagram (run aegis_ctrl_step)
 *   ctl bit1     "attacker knows the public protocol": fix magic/version and recompute CRC-32
 *                over the first 48 bytes (CRC is not authentication, L-01)
 *   ctl bit2     toggle the ESTOP latch in shared memory before the tick
 *   ctl bits3-7  clock advance in ms before the tick (0..31)
 * At most 16 datagrams per tick (AEGIS_CTRL_MAX_DRAIN), so every datagram sent is drained.
 *
 * Oracles:
 *   RX-LEN        a datagram whose length != 56 bytes was accepted (truncated by recvfrom) (NET1-04)
 *   RX-NONFINITE  a packet with non-finite q/dq was accepted and the arm is driven with AI torque
 *                 (state NOMINAL / CBF_CLAMPED / FAILOVER)                                 (L-02)
 *   RX-REPLAY     a packet whose seq <= the last accepted seq was accepted (replay/reorder) (L-11)
 *   RX-TAU        published tau_safe non-finite or above tau_max
 *   RX-ESTOP      ESTOP latched in shm but the published state is not ESTOP (has peer)
 *   RX-WATCHDOG   policy stale > 25 ms and not ESTOP, but state is not WATCHDOG
 */
#include <sys/socket.h>
#include "aegis_ctrl.h"
#include "../common/fuzz_common.h"

static int g_sv[2] = { -1, -1 };

static void setup_once(void) {
    if (g_sv[0] >= 0) return;
    if (socketpair(AF_UNIX, SOCK_DGRAM, 0, g_sv) != 0) abort();
    int fl = fcntl(g_sv[0], F_GETFL, 0);
    fcntl(g_sv[0], F_SETFL, fl | O_NONBLOCK);
    int big = 1 << 20;
    setsockopt(g_sv[0], SOL_SOCKET, SO_RCVBUF, &big, sizeof(big));
    setsockopt(g_sv[1], SOL_SOCKET, SO_SNDBUF, &big, sizeof(big));
}

static void drain_all(int fd) {
    char b[2048];
    /* >= 0: a zero-length datagram returns 0 and must not stop the drain (it did in the first
     * campaign: leftover datagrams leaked into the next input -> non-reproducible "crashes"). */
    while (recv(fd, b, sizeof(b), MSG_DONTWAIT) >= 0) {}
}

/* Reference: what an exact-length v1 validator would accept. */
static int ref_valid(const uint8_t *b, size_t n) {
    if (n != sizeof(aegis_plant_packet_t)) return 0;
    aegis_plant_packet_t p;
    memcpy(&p, b, sizeof(p));
    return aegis_ctrl_validate(&p);
}

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size) {
    setup_once();
    drain_all(g_sv[0]);
    drain_all(g_sv[1]);
    fz_reader_t r = { data, size, 0 };

    static aegis_shared_state_t shm;
    memset(&shm, 0, sizeof(shm));
    aegis_ctrl_t c;
    aegis_ctrl_init(&c, &shm, NULL, (fz_u8(&r) & 1u) ? AEGIS_ROLE_SHADOW : AEGIS_ROLE_PRIMARY);
    c.sock = g_sv[0];

    uint64_t now = 1000000000ULL;
    uint64_t last_valid_policy_ns = 0;   /* reference watchdog clock */
    int have_policy = 0;
    uint64_t last_acc_seq = 0;
    int have_acc = 0;
    int pending = 0;
    int pending_nonfinite = 0, pending_policy = 0;
    int ticks = 0;

    while (fz_left(&r) >= 3 && ticks < 200) {
        uint8_t ctl = fz_u8(&r);
        size_t len = fz_u16(&r) % 1501u;
        uint8_t pkt[1500];
        memset(pkt, 0, sizeof(pkt));
        size_t got = fz_bytes(&r, pkt, len);
        len = got;
        if ((ctl & 2u) && len >= sizeof(aegis_plant_packet_t)) {
            aegis_plant_packet_t p;
            memcpy(&p, pkt, sizeof(p));
            p.magic = AEGIS_MAGIC;
            p.version = AEGIS_PROTO_VERSION;
            p.crc32 = aegis_crc32(&p, offsetof(aegis_plant_packet_t, crc32));
            memcpy(pkt, &p, sizeof(p));
        }
        if (send(g_sv[1], pkt, len, 0) == (ssize_t)len) {
            int rv = ref_valid(pkt, len);
            aegis_plant_packet_t p;
            memcpy(&p, pkt, sizeof(p));   /* pkt is zero-padded to 1500 bytes */
            /* v1 receives into a 56-byte buffer: what it validates is the truncated prefix */
            int v1_ok = len >= sizeof(aegis_plant_packet_t) && aegis_ctrl_validate(&p);
            if (v1_ok) {
                for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i)
                    if (!isfinite(p.q[i]) || !isfinite(p.dq[i])) pending_nonfinite = 1;
                if (p.flags & AEGIS_FLAG_POLICY_VALID) pending_policy = 1;
                if (!rv) {
                    AEGIS_ORACLE("RX-LEN", "%zu-byte datagram passes the v1 validator after truncation to 56 bytes", len);
                }
                /* replay check against every earlier accepted packet in send order */
                if (have_acc && p.seq <= last_acc_seq) {
                    AEGIS_ORACLE("RX-REPLAY", "packet seq=%llu accepted after seq=%llu", (unsigned long long)p.seq,
                                 (unsigned long long)last_acc_seq);
                }
                last_acc_seq = p.seq;
                have_acc = 1;
            }
            pending++;
        }
        if ((ctl & 1u) || pending >= AEGIS_CTRL_MAX_DRAIN) {
            if (ctl & 4u) shm.estop_latched ^= 1u;
            now += (uint64_t)(ctl >> 3) * 1000000ULL + 1000000ULL;
            aegis_ctrl_step(&c, now);
            ticks++;
            if (pending_policy) { last_valid_policy_ns = now; have_policy = 1; }
            const aegis_snapshot_t *s = &c.snap;
            for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i) {
                if (!isfinite(s->tau_safe[i]) || fabsf(s->tau_safe[i]) > c.params->tau_max[i] + 1e-4f) {
                    AEGIS_ORACLE("RX-TAU", "published tau_safe[%u]=%g", i, (double)s->tau_safe[i]);
                }
            }
            if (c.has_peer) {
                if (shm.estop_latched && s->state != AEGIS_STATE_ESTOP) {
                    AEGIS_ORACLE("RX-ESTOP", "ESTOP latched but state=%s", aegis_state_name(s->state));
                }
                uint64_t ref_age = have_policy ? now - last_valid_policy_ns : now;
                if (!shm.estop_latched && ref_age > AEGIS_WATCHDOG_NS && s->state != AEGIS_STATE_WATCHDOG) {
                    AEGIS_ORACLE("RX-WATCHDOG", "policy stale %llu ns but state=%s",
                                 (unsigned long long)ref_age, aegis_state_name(s->state));
                }
                int driving = s->state == AEGIS_STATE_NOMINAL || s->state == AEGIS_STATE_CBF_CLAMPED ||
                              s->state == AEGIS_STATE_FAILOVER;
                int latest_nonfinite = 0;
                for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i)
                    if (!isfinite(c.latest.q[i]) || !isfinite(c.latest.dq[i])) latest_nonfinite = 1;
                if (pending_nonfinite && latest_nonfinite && driving) {
                    AEGIS_ORACLE("RX-NONFINITE", "non-finite plant state q=(%g,%g) dq=(%g,%g) accepted; state=%s tau_safe=(%g,%g)",
                                 (double)c.latest.q[0], (double)c.latest.q[1], (double)c.latest.dq[0],
                                 (double)c.latest.dq[1], aegis_state_name(s->state), (double)s->tau_safe[0],
                                 (double)s->tau_safe[1]);
                }
            }
            pending = 0;
            pending_nonfinite = 0;
            pending_policy = 0;
        }
    }
    drain_all(g_sv[0]);
    c.sock = -1;
    return 0;
}
