/*
 * AEGIS-QNX fuzz support (host only, test only; never built for QNX).
 *
 *  - AEGIS_ORACLE(id, ...): a *property* violation. Prints one greppable line
 *    "AEGIS-ORACLE <id>: <msg>" and abort()s, so libFuzzer records it as a crash.
 *    An oracle can be muted for exploration runs with AEGIS_FUZZ_MUTE=id1,id2
 *    (run.sh mutes known, already-filed oracles in the "explore" pass so the
 *    fuzzer keeps digging; the "regress" pass and the replay tests never mute).
 *  - fz_reader_t: a bounded byte cursor over the fuzzer input (never reads past end).
 *  - Memory-safety findings come from ASan/UBSan, not from oracles.
 */
#ifndef AEGIS_FUZZ_COMMON_H
#define AEGIS_FUZZ_COMMON_H

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static inline int fz_muted(const char *id) {
    const char *m = getenv("AEGIS_FUZZ_MUTE");
    if (!m || !*m) return 0;
    size_t n = strlen(id);
    for (const char *p = m; *p;) {
        const char *e = strchr(p, ',');
        size_t l = e ? (size_t)(e - p) : strlen(p);
        if (l == n && strncmp(p, id, n) == 0) return 1;
        if (!e) break;
        p = e + 1;
    }
    return 0;
}

#define AEGIS_ORACLE(id, ...)                                                   \
    do {                                                                        \
        if (!fz_muted(id)) {                                                    \
            fprintf(stderr, "AEGIS-ORACLE %s: ", id);                           \
            fprintf(stderr, __VA_ARGS__);                                       \
            fprintf(stderr, "\n");                                              \
            fflush(stderr);                                                     \
            abort();                                                            \
        }                                                                       \
    } while (0)

typedef struct {
    const uint8_t *d;
    size_t n, i;
} fz_reader_t;

static inline uint8_t fz_u8(fz_reader_t *r) { return r->i < r->n ? r->d[r->i++] : 0; }
static inline uint16_t fz_u16(fz_reader_t *r) { uint16_t v = fz_u8(r); return (uint16_t)(v | (fz_u8(r) << 8)); }
static inline uint32_t fz_u32(fz_reader_t *r) { uint32_t v = fz_u16(r); return v | ((uint32_t)fz_u16(r) << 16); }
static inline uint64_t fz_u64(fz_reader_t *r) { uint64_t v = fz_u32(r); return v | ((uint64_t)fz_u32(r) << 32); }
static inline float fz_f32(fz_reader_t *r) { uint32_t u = fz_u32(r); float f; memcpy(&f, &u, 4); return f; }
static inline size_t fz_left(const fz_reader_t *r) { return r->n - r->i; }
/* Copies up to want bytes (fewer at end of input); returns how many were copied. */
static inline size_t fz_bytes(fz_reader_t *r, void *dst, size_t want) {
    size_t k = want < fz_left(r) ? want : fz_left(r);
    memcpy(dst, r->d + r->i, k);
    r->i += k;
    return k;
}

/*
 * "Interesting" float: half the time a raw bit pattern (NaN, Inf, denormals, huge),
 * half the time a value scaled into a plausible physical range [-lim, lim].
 */
static inline float fz_float_mix(fz_reader_t *r, float lim) {
    uint8_t sel = fz_u8(r);
    float raw = fz_f32(r);
    if (sel & 1u) return raw;
    uint32_t u; memcpy(&u, &raw, 4);
    return lim * (2.0f * ((float)(u & 0xffffffu) / 16777215.0f) - 1.0f);
}

#endif /* AEGIS_FUZZ_COMMON_H */
