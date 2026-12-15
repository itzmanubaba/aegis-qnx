/*
 * TEST DOUBLE (contract §10.3) -- fuzz stream only; never include outside qnx_target/fuzz/.
 *
 * A contract-exact *reference* of the AEGIS wire protocol v2 receive side (CONTRACT §3.3-§3.9):
 * SHA-256 (FIPS 180-4), HMAC-SHA256/128 (RFC 2104/4231), the stateless frame checks in the
 * normative order, and the stateful PLANT_STATE rules (session pinning, replay, seq_jump,
 * finiteness, plausibility). It exists so the fuzzers have an oracle to diff qnx-core's real
 * aegis_v2_open() / rx path against once that lands; on its own it proves nothing about the
 * shield. Golden vectors of §3.10 are checked by tools/v2_golden_check.c.
 *
 * Interpretation choices where the contract is silent are marked "INTERP:".
 */
#ifndef AEGIS_V2_REF_H
#define AEGIS_V2_REF_H

#include <math.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

/* ---------------- SHA-256 ---------------- */
typedef struct { uint32_t h[8]; uint64_t len; uint8_t buf[64]; size_t n; } ref_sha256_t;

static const uint32_t REF_K256[64] = {
    0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
    0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
    0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
    0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
    0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
    0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
    0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
    0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2};

#define REF_ROR(x, n) (((x) >> (n)) | ((x) << (32 - (n))))

static inline void ref_sha256_block(ref_sha256_t *c, const uint8_t *p) {
    uint32_t w[64];
    for (int i = 0; i < 16; ++i)
        w[i] = (uint32_t)p[4 * i] << 24 | (uint32_t)p[4 * i + 1] << 16 | (uint32_t)p[4 * i + 2] << 8 | p[4 * i + 3];
    for (int i = 16; i < 64; ++i) {
        uint32_t s0 = REF_ROR(w[i - 15], 7) ^ REF_ROR(w[i - 15], 18) ^ (w[i - 15] >> 3);
        uint32_t s1 = REF_ROR(w[i - 2], 17) ^ REF_ROR(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    uint32_t a = c->h[0], b = c->h[1], cc = c->h[2], d = c->h[3], e = c->h[4], f = c->h[5], g = c->h[6], h = c->h[7];
    for (int i = 0; i < 64; ++i) {
        uint32_t t1 = h + (REF_ROR(e, 6) ^ REF_ROR(e, 11) ^ REF_ROR(e, 25)) + ((e & f) ^ (~e & g)) + REF_K256[i] + w[i];
        uint32_t t2 = (REF_ROR(a, 2) ^ REF_ROR(a, 13) ^ REF_ROR(a, 22)) + ((a & b) ^ (a & cc) ^ (b & cc));
        h = g; g = f; f = e; e = d + t1; d = cc; cc = b; b = a; a = t1 + t2;
    }
    c->h[0] += a; c->h[1] += b; c->h[2] += cc; c->h[3] += d; c->h[4] += e; c->h[5] += f; c->h[6] += g; c->h[7] += h;
}

static inline void ref_sha256_init(ref_sha256_t *c) {
    static const uint32_t iv[8] = {0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19};
    memcpy(c->h, iv, sizeof(iv));
    c->len = 0;
    c->n = 0;
}

static inline void ref_sha256_update(ref_sha256_t *c, const void *data, size_t n) {
    const uint8_t *p = (const uint8_t *)data;
    c->len += n;
    while (n) {
        size_t k = 64 - c->n < n ? 64 - c->n : n;
        memcpy(c->buf + c->n, p, k);
        c->n += k; p += k; n -= k;
        if (c->n == 64) { ref_sha256_block(c, c->buf); c->n = 0; }
    }
}

static inline void ref_sha256_final(ref_sha256_t *c, uint8_t out[32]) {
    uint64_t bits = c->len * 8;
    uint8_t pad = 0x80;
    ref_sha256_update(c, &pad, 1);
    uint8_t z = 0;
    while (c->n != 56) ref_sha256_update(c, &z, 1);
    uint8_t L[8];
    for (int i = 0; i < 8; ++i) L[i] = (uint8_t)(bits >> (56 - 8 * i));
    ref_sha256_update(c, L, 8);
    for (int i = 0; i < 8; ++i) {
        out[4 * i] = (uint8_t)(c->h[i] >> 24); out[4 * i + 1] = (uint8_t)(c->h[i] >> 16);
        out[4 * i + 2] = (uint8_t)(c->h[i] >> 8); out[4 * i + 3] = (uint8_t)c->h[i];
    }
}

static inline void ref_sha256(const void *d, size_t n, uint8_t out[32]) {
    ref_sha256_t c; ref_sha256_init(&c); ref_sha256_update(&c, d, n); ref_sha256_final(&c, out);
}

/* HMAC-SHA256 with arbitrary key length; out = full 32-byte tag. */
static inline void ref_hmac_sha256(const uint8_t *key, size_t klen, const void *msg, size_t n, uint8_t out[32]) {
    uint8_t k0[64] = {0}, ipad[64], opad[64], inner[32];
    if (klen > 64) ref_sha256(key, klen, k0); else memcpy(k0, key, klen);
    for (int i = 0; i < 64; ++i) { ipad[i] = k0[i] ^ 0x36; opad[i] = k0[i] ^ 0x5c; }
    ref_sha256_t c;
    ref_sha256_init(&c); ref_sha256_update(&c, ipad, 64); ref_sha256_update(&c, msg, n); ref_sha256_final(&c, inner);
    ref_sha256_init(&c); ref_sha256_update(&c, opad, 64); ref_sha256_update(&c, inner, 32); ref_sha256_final(&c, out);
}

static inline int ref_ct_eq(const uint8_t *a, const uint8_t *b, size_t n) {
    uint8_t d = 0;
    for (size_t i = 0; i < n; ++i) d |= (uint8_t)(a[i] ^ b[i]);
    return d == 0;
}

/* ---------------- v2 layout (CONTRACT §3.3-§3.8) ---------------- */
#define REF_V2_MAGIC 0xAE615802u
#define REF_V2_REC_P 0xAE615850u
#define REF_V2_REC_U 0xAE615855u
#define REF_V2_MAXJ  8u
enum { REF_PLANT_STATE = 1, REF_SAFE_CMD = 2, REF_ESTOP_LATCH = 3, REF_OBS = 4, REF_POLICY_REPLY = 5 };

static inline size_t ref_v2_len(uint8_t type) {
    switch (type) {
    case REF_PLANT_STATE: return 832;
    case REF_SAFE_CMD: return 216;
    case REF_ESTOP_LATCH: return 64;
    case REF_OBS: return 260;
    case REF_POLICY_REPLY: return 160;
    default: return 0;
    }
}
static inline uint32_t ref_v2_known_flags(uint8_t type) {
    switch (type) {
    case REF_PLANT_STATE: return 0x7u;   /* HAS_POLICY_RECORD, FAULT_INJECTION_ACTIVE, PAYLOAD_DECLARED */
    case REF_OBS: return 0x1u;           /* TWIN_U */
    default: return 0u;
    }
}

static inline uint32_t ref_le32(const uint8_t *p) { return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24; }
static inline uint64_t ref_le64(const uint8_t *p) { return (uint64_t)ref_le32(p) | (uint64_t)ref_le32(p + 4) << 32; }
static inline float ref_lef(const uint8_t *p) { uint32_t u = ref_le32(p); float f; memcpy(&f, &u, 4); return f; }

/* Reason names == status `rejects.*` keys (§4.10). */
typedef enum {
    REF_OK = 0, REF_LEN, REF_MAGIC, REF_VERSION, REF_TYPE, REF_NJOINTS, REF_ROBOT, REF_FLAGS, REF_MAC,
    REF_PADDING, REF_SESSION, REF_PEER, REF_REPLAY, REF_SEQ_JUMP, REF_NONFINITE, REF_IMPLAUSIBLE
} ref_reason_t;

static const char *ref_reason_name(ref_reason_t r) {
    static const char *n[] = { "ok", "len", "magic", "version", "type", "njoints", "robot", "flags", "mac",
                               "padding", "session", "peer", "replay", "seq_jump", "nonfinite", "implausible" };
    return (unsigned)r < sizeof(n) / sizeof(n[0]) ? n[r] : "?";
}

/* HMAC-SHA256 truncated to 16 bytes over bytes[0 : len-16]. */
static inline void ref_v2_mac(const uint8_t key[32], const uint8_t *frame, size_t len, uint8_t tag[16]) {
    uint8_t full[32];
    ref_hmac_sha256(key, 32, frame, len - 16, full);
    memcpy(tag, full, 16);
}

static inline void ref_v2_seal(const uint8_t key[32], uint8_t *frame, size_t len) {
    ref_v2_mac(key, frame, len, frame + len - 16);
}

static inline int ref_all_zero(const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; ++i) if (p[i]) return 0;
    return 1;
}

/*
 * Stateless checks, in the §3.9 order up to and including padding/reserved.
 * expect_type: the msg_type the receiving socket expects. n_joints/robot_id: configured robot.
 */
static inline ref_reason_t ref_v2_open(uint8_t expect_type, const uint8_t key[32], const uint8_t *b, size_t len,
                                uint8_t n_joints, uint8_t robot_id) {
    size_t want = ref_v2_len(expect_type);
    if (want == 0 || len != want) return REF_LEN;
    if (ref_le32(b) != REF_V2_MAGIC) return REF_MAGIC;
    if (b[4] != 2) return REF_VERSION;
    if (b[5] != expect_type) return REF_TYPE;
    if (b[6] != n_joints || n_joints < 1 || n_joints > REF_V2_MAXJ) return REF_NJOINTS;
    if (b[7] != robot_id) return REF_ROBOT;
    uint32_t flags = ref_le32(b + 8);
    if (flags & ~ref_v2_known_flags(expect_type)) return REF_FLAGS;
    uint8_t tag[16];
    ref_v2_mac(key, b, len, tag);
    if (!ref_ct_eq(tag, b + len - 16, 16)) return REF_MAC;
    /* padding: joint slots >= n_joints must be exactly 0.0f (+0.0, bit pattern 0); reserved words 0 */
    if (expect_type == REF_PLANT_STATE) {
        for (unsigned arr = 0; arr < 3; ++arr)
            for (unsigned j = n_joints; j < REF_V2_MAXJ; ++j)
                if (ref_le32(b + 48 + 32 * arr + 4 * j) != 0) return REF_PADDING;
        uint32_t nsph = ref_le32(b + 184);
        if (nsph > 16 || ref_le32(b + 188) != 0) return REF_PADDING;
        for (unsigned k = 0; k < 16; ++k) {
            const uint8_t *s = b + 192 + 32 * k;
            if (k >= nsph ? !ref_all_zero(s, 32) : s[31] != 0) return REF_PADDING;
        }
        /* INTERP: sensor_ok unknown bits are padding too. */
        if (ref_le32(b + 180) & ~0x7u) return REF_PADDING;
        if (!(flags & 1u) && !ref_all_zero(b + 704, 112)) return REF_PADDING;
    }
    if (expect_type == REF_ESTOP_LATCH) {
        if (ref_le32(b + 32) != 1u) return REF_PADDING;  /* INTERP: only action 1 = LATCH valid */
        uint32_t why = ref_le32(b + 36);
        if (why < 1 || why > 4) return REF_PADDING;     /* INTERP */
    }
    return REF_OK;
}

/* ---------------- stateful PLANT_STATE receive (QNX side, §3.9) ---------------- */
typedef struct {
    int pinned;
    uint64_t session;
    uint32_t addr;           /* opaque peer address id */
    uint64_t last_seq;
    uint64_t last_valid_ns;  /* time of the last accepted packet from the pinned peer */
    int have_q;
    float q[REF_V2_MAXJ];
    uint64_t last_q_ns;
    float q_hard_max[REF_V2_MAXJ], q_hard_min[REF_V2_MAXJ], dq_max[REF_V2_MAXJ];
    uint8_t n_joints, robot_id;
} ref_rx_t;

static inline ref_reason_t ref_rx_plant(ref_rx_t *st, const uint8_t key[32], const uint8_t *b, size_t len, uint32_t addr,
                                 uint64_t now_ns) {
    ref_reason_t r = ref_v2_open(REF_PLANT_STATE, key, b, len, st->n_joints, st->robot_id);
    if (r != REF_OK) return r;
    uint64_t sess = ref_le64(b + 16), seq = ref_le64(b + 24);
    if (st->pinned && (sess != st->session || addr != st->addr)) {
        if (now_ns - st->last_valid_ns < 500000000ULL) return sess != st->session ? REF_SESSION : REF_PEER;
        st->pinned = 0;  /* switch allowed after 500 ms of silence */
        st->have_q = 0;
    }
    if (st->pinned) {
        if (seq <= st->last_seq) return REF_REPLAY;
        if (seq - st->last_seq > 100000ULL) return REF_SEQ_JUMP;
    }
    /* INTERP: "all floats finite" = q, dq, tau_applied (first n), ft, torque, normal, spheres. */
    for (unsigned arr = 0; arr < 3; ++arr)
        for (unsigned j = 0; j < st->n_joints; ++j)
            if (!isfinite(ref_lef(b + 48 + 32 * arr + 4 * j))) return REF_NONFINITE;
    for (unsigned k = 0; k < 9; ++k)
        if (!isfinite(ref_lef(b + 144 + 4 * k))) return REF_NONFINITE;
    uint32_t nsph = ref_le32(b + 184);
    for (unsigned k = 0; k < nsph; ++k)
        for (unsigned f = 0; f < 7; ++f)
            if (!isfinite(ref_lef(b + 192 + 32 * k + 4 * f))) return REF_NONFINITE;
    for (unsigned j = 0; j < st->n_joints; ++j) {
        float q = ref_lef(b + 48 + 4 * j), dq = ref_lef(b + 80 + 4 * j);
        if (q > st->q_hard_max[j] + 0.2f || q < st->q_hard_min[j] - 0.2f) return REF_IMPLAUSIBLE;
        if (fabsf(dq) > 3.0f * st->dq_max[j]) return REF_IMPLAUSIBLE;
        if (st->have_q) {
            float dt = (float)((double)(now_ns - st->last_q_ns) * 1e-9);
            if (fabsf(q - st->q[j]) > 3.0f * st->dq_max[j] * dt + 0.01f) return REF_IMPLAUSIBLE;
        }
    }
    if (!st->pinned) { st->pinned = 1; st->session = sess; st->addr = addr; }
    st->last_seq = seq;
    st->last_valid_ns = now_ns;
    for (unsigned j = 0; j < st->n_joints; ++j) st->q[j] = ref_lef(b + 48 + 4 * j);
    st->have_q = 1;
    st->last_q_ns = now_ns;
    return REF_OK;
}

/* ---------------- /dev/aegis write grammar (§4.9) ---------------- */
enum { REF_NODE_ESTOP = 0, REF_NODE_ESTOP_RESET = 1, REF_NODE_CMD = 2 };
enum { REF_W_EINVAL = -1, REF_W_LATCH = 1, REF_W_RESET = 2, REF_W_ENABLE = 3, REF_W_RESPAWN = 4,
       REF_W_RESET_COUNTERS = 5, REF_W_HANDBACK = 6, REF_W_MARK = 7, REF_W_PAYLOAD = 8, REF_W_LOG_LEVEL = 9,
       REF_W_EMSGSIZE = -2 };

/*
 * INTERP: a write is the token optionally followed by exactly one '\n' (what `echo` produces);
 * upper-case only; single spaces between verb and argument; PAYLOAD takes [0-9]+(\.[0-9]+)? with
 * value <= 2.0; LOG_LEVEL one digit 0..3; > 128 bytes -> EMSGSIZE.
 */
static inline int ref_dev_parse(int node, const uint8_t *w, size_t n, char mark_out[33], double *kg_out) {
    if (n > 128) return REF_W_EMSGSIZE;
    if (n && w[n - 1] == '\n') n--;
    if (n == 0) return REF_W_EINVAL;
    for (size_t i = 0; i < n; ++i) if (w[i] < 0x20 || w[i] > 0x7e) return REF_W_EINVAL;
#define REF_IS(s) (n == sizeof(s) - 1 && memcmp(w, s, n) == 0)
#define REF_PFX(s) (n > sizeof(s) - 1 && memcmp(w, s, sizeof(s) - 1) == 0)
    if (node == REF_NODE_ESTOP) return (REF_IS("1") || REF_IS("LATCH")) ? REF_W_LATCH : REF_W_EINVAL;
    if (node == REF_NODE_ESTOP_RESET) return REF_IS("RESET") ? REF_W_RESET : REF_IS("ENABLE") ? REF_W_ENABLE : REF_W_EINVAL;
    if (REF_IS("RESPAWN")) return REF_W_RESPAWN;
    if (REF_IS("RESET_COUNTERS")) return REF_W_RESET_COUNTERS;
    if (REF_IS("HANDBACK")) return REF_W_HANDBACK;
    if (REF_PFX("MARK ")) {
        size_t a = 5, k = n - a;
        if (k < 1 || k > 32) return REF_W_EINVAL;
        for (size_t i = a; i < n; ++i) {
            uint8_t c = w[i];
            if (!((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_' || c == '-'))
                return REF_W_EINVAL;
        }
        if (mark_out) { memcpy(mark_out, w + a, k); mark_out[k] = 0; }
        return REF_W_MARK;
    }
    if (REF_PFX("PAYLOAD ")) {
        size_t i = 8;
        double v = 0, scale = 1;
        size_t d0 = i;
        while (i < n && w[i] >= '0' && w[i] <= '9' && i - d0 < 6) { v = v * 10 + (w[i] - '0'); i++; }
        if (i == d0) return REF_W_EINVAL;
        if (i < n && w[i] == '.') {
            i++;
            size_t f0 = i;
            while (i < n && w[i] >= '0' && w[i] <= '9' && i - f0 < 9) { scale /= 10; v += (w[i] - '0') * scale; i++; }
            if (i == f0) return REF_W_EINVAL;
        }
        if (i != n || !(v >= 0.0 && v <= 2.0)) return REF_W_EINVAL;
        if (kg_out) *kg_out = v;
        return REF_W_PAYLOAD;
    }
    if (REF_PFX("LOG_LEVEL ")) return (n == 11 && w[10] >= '0' && w[10] <= '3') ? REF_W_LOG_LEVEL : REF_W_EINVAL;
#undef REF_IS
#undef REF_PFX
    return REF_W_EINVAL;
}

#endif /* AEGIS_V2_REF_H */
