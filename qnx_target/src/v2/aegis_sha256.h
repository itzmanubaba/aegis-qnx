/*
 * SHA-256 (FIPS 180-4) and HMAC-SHA256 (RFC 2104), heap-free, no OpenSSL.
 * The QNX guest has no crypto library we may rely on, so the shield carries its own.
 * Verified by tests/v2/test_crypto.c against FIPS 180-4 examples and RFC 4231 cases 1-7.
 */
#ifndef AEGIS_SHA256_H
#define AEGIS_SHA256_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>

typedef struct {
    uint32_t h[8];
    uint64_t nbits;
    uint8_t  buf[64];
    size_t   blen;
} aegis_sha256_t;

static const uint32_t aegis_sha256_k[64] = {
    0x428a2f98u, 0x71374491u, 0xb5c0fbcfu, 0xe9b5dba5u, 0x3956c25bu, 0x59f111f1u, 0x923f82a4u, 0xab1c5ed5u,
    0xd807aa98u, 0x12835b01u, 0x243185beu, 0x550c7dc3u, 0x72be5d74u, 0x80deb1feu, 0x9bdc06a7u, 0xc19bf174u,
    0xe49b69c1u, 0xefbe4786u, 0x0fc19dc6u, 0x240ca1ccu, 0x2de92c6fu, 0x4a7484aau, 0x5cb0a9dcu, 0x76f988dau,
    0x983e5152u, 0xa831c66du, 0xb00327c8u, 0xbf597fc7u, 0xc6e00bf3u, 0xd5a79147u, 0x06ca6351u, 0x14292967u,
    0x27b70a85u, 0x2e1b2138u, 0x4d2c6dfcu, 0x53380d13u, 0x650a7354u, 0x766a0abbu, 0x81c2c92eu, 0x92722c85u,
    0xa2bfe8a1u, 0xa81a664bu, 0xc24b8b70u, 0xc76c51a3u, 0xd192e819u, 0xd6990624u, 0xf40e3585u, 0x106aa070u,
    0x19a4c116u, 0x1e376c08u, 0x2748774cu, 0x34b0bcb5u, 0x391c0cb3u, 0x4ed8aa4au, 0x5b9cca4fu, 0x682e6ff3u,
    0x748f82eeu, 0x78a5636fu, 0x84c87814u, 0x8cc70208u, 0x90befffau, 0xa4506cebu, 0xbef9a3f7u, 0xc67178f2u
};

static inline uint32_t aegis_ror32(uint32_t x, unsigned n) { return (x >> n) | (x << (32u - n)); }

static inline void aegis_sha256_block(aegis_sha256_t *s, const uint8_t *p) {
    uint32_t w[64];
    for (int i = 0; i < 16; ++i) {
        w[i] = ((uint32_t)p[4 * i] << 24) | ((uint32_t)p[4 * i + 1] << 16) |
               ((uint32_t)p[4 * i + 2] << 8) | (uint32_t)p[4 * i + 3];
    }
    for (int i = 16; i < 64; ++i) {
        uint32_t s0 = aegis_ror32(w[i - 15], 7) ^ aegis_ror32(w[i - 15], 18) ^ (w[i - 15] >> 3);
        uint32_t s1 = aegis_ror32(w[i - 2], 17) ^ aegis_ror32(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    uint32_t a = s->h[0], b = s->h[1], c = s->h[2], d = s->h[3];
    uint32_t e = s->h[4], f = s->h[5], g = s->h[6], h = s->h[7];
    for (int i = 0; i < 64; ++i) {
        uint32_t S1 = aegis_ror32(e, 6) ^ aegis_ror32(e, 11) ^ aegis_ror32(e, 25);
        uint32_t ch = (e & f) ^ (~e & g);
        uint32_t t1 = h + S1 + ch + aegis_sha256_k[i] + w[i];
        uint32_t S0 = aegis_ror32(a, 2) ^ aegis_ror32(a, 13) ^ aegis_ror32(a, 22);
        uint32_t mj = (a & b) ^ (a & c) ^ (b & c);
        uint32_t t2 = S0 + mj;
        h = g; g = f; f = e; e = d + t1; d = c; c = b; b = a; a = t1 + t2;
    }
    s->h[0] += a; s->h[1] += b; s->h[2] += c; s->h[3] += d;
    s->h[4] += e; s->h[5] += f; s->h[6] += g; s->h[7] += h;
}

static inline void aegis_sha256_init(aegis_sha256_t *s) {
    static const uint32_t iv[8] = { 0x6a09e667u, 0xbb67ae85u, 0x3c6ef372u, 0xa54ff53au,
                                    0x510e527fu, 0x9b05688cu, 0x1f83d9abu, 0x5be0cd19u };
    memcpy(s->h, iv, sizeof(iv));
    s->nbits = 0;
    s->blen = 0;
}

static inline void aegis_sha256_update(aegis_sha256_t *s, const void *data, size_t len) {
    const uint8_t *p = (const uint8_t *)data;
    s->nbits += (uint64_t)len * 8u;
    while (len > 0) {
        size_t take = 64u - s->blen;
        if (take > len) {
            take = len;
        }
        memcpy(s->buf + s->blen, p, take);
        s->blen += take;
        p += take;
        len -= take;
        if (s->blen == 64u) {
            aegis_sha256_block(s, s->buf);
            s->blen = 0;
        }
    }
}

static inline void aegis_sha256_final(aegis_sha256_t *s, uint8_t out[32]) {
    uint64_t nbits = s->nbits;
    uint8_t pad = 0x80;
    uint8_t zero = 0;
    aegis_sha256_update(s, &pad, 1);
    while (s->blen != 56u) {
        aegis_sha256_update(s, &zero, 1);
    }
    uint8_t lenb[8];
    for (int i = 0; i < 8; ++i) {
        lenb[i] = (uint8_t)(nbits >> (56 - 8 * i));
    }
    aegis_sha256_update(s, lenb, 8);
    for (int i = 0; i < 8; ++i) {
        out[4 * i] = (uint8_t)(s->h[i] >> 24);
        out[4 * i + 1] = (uint8_t)(s->h[i] >> 16);
        out[4 * i + 2] = (uint8_t)(s->h[i] >> 8);
        out[4 * i + 3] = (uint8_t)s->h[i];
    }
}

static inline void aegis_sha256(const void *data, size_t len, uint8_t out[32]) {
    aegis_sha256_t s;
    aegis_sha256_init(&s);
    aegis_sha256_update(&s, data, len);
    aegis_sha256_final(&s, out);
}

/* HMAC-SHA256 (any key length; long keys are hashed first, RFC 2104). */
static inline void aegis_hmac_sha256(const uint8_t *key, size_t klen, const void *msg, size_t mlen,
                                     uint8_t out[32]) {
    uint8_t k0[64];
    memset(k0, 0, sizeof(k0));
    if (klen > 64u) {
        aegis_sha256(key, klen, k0);
    } else if (klen > 0) {
        memcpy(k0, key, klen);
    }
    uint8_t ipad[64], opad[64];
    for (int i = 0; i < 64; ++i) {
        ipad[i] = (uint8_t)(k0[i] ^ 0x36u);
        opad[i] = (uint8_t)(k0[i] ^ 0x5cu);
    }
    uint8_t inner[32];
    aegis_sha256_t s;
    aegis_sha256_init(&s);
    aegis_sha256_update(&s, ipad, 64);
    aegis_sha256_update(&s, msg, mlen);
    aegis_sha256_final(&s, inner);
    aegis_sha256_init(&s);
    aegis_sha256_update(&s, opad, 64);
    aegis_sha256_update(&s, inner, 32);
    aegis_sha256_final(&s, out);
    memset(k0, 0, sizeof(k0));
    memset(ipad, 0, sizeof(ipad));
}

/* Constant-time compare (no early exit; the result depends on every byte). */
static inline int aegis_ct_equal(const uint8_t *a, const uint8_t *b, size_t n) {
    volatile uint8_t acc = 0;
    for (size_t i = 0; i < n; ++i) {
        acc |= (uint8_t)(a[i] ^ b[i]);
    }
    return acc == 0;
}

/* fingerprint = first 8 hex chars of sha256(key) (contract §3.2) */
static inline void aegis_key_fp(const uint8_t *key, size_t len, char out[9]) {
    static const char hx[] = "0123456789abcdef";
    uint8_t d[32];
    aegis_sha256(key, len, d);
    for (int i = 0; i < 4; ++i) {
        out[2 * i] = hx[d[i] >> 4];
        out[2 * i + 1] = hx[d[i] & 15];
    }
    out[8] = '\0';
}

static inline void aegis_hex(const uint8_t *b, size_t n, char *out) {
    static const char hx[] = "0123456789abcdef";
    for (size_t i = 0; i < n; ++i) {
        out[2 * i] = hx[b[i] >> 4];
        out[2 * i + 1] = hx[b[i] & 15];
    }
    out[2 * n] = '\0';
}

#endif /* AEGIS_SHA256_H */
