/*
 * Bounded JSON writer: never overflows, never emits NaN/Inf (writes null and sets data_invalid),
 * escapes strings. Truncation is detected (j->overflow) so callers can emit an error object instead.
 */
#ifndef AEGIS_JSON_H
#define AEGIS_JSON_H

#include <math.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef struct {
    char  *buf;
    size_t cap;
    size_t len;
    int    overflow;
    int    data_invalid;
    int    need_comma;
} aegis_json_t;

static inline void aegis_json_init(aegis_json_t *j, char *buf, size_t cap) {
    j->buf = buf;
    j->cap = cap;
    j->len = 0;
    j->overflow = 0;
    j->data_invalid = 0;
    j->need_comma = 0;
    if (cap) buf[0] = 0;
}

static inline void aegis_json_raw(aegis_json_t *j, const char *s, size_t n) {
    if (j->overflow) return;
    if (j->len + n + 1 > j->cap) {
        j->overflow = 1;
        return;
    }
    memcpy(j->buf + j->len, s, n);
    j->len += n;
    j->buf[j->len] = 0;
}
static inline void aegis_json_s(aegis_json_t *j, const char *s) { aegis_json_raw(j, s, strlen(s)); }

__attribute__((format(printf, 2, 3))) static inline void aegis_json_f(aegis_json_t *j, const char *fmt, ...) {
    char tmp[256];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(tmp, sizeof(tmp), fmt, ap);
    va_end(ap);
    if (n < 0 || (size_t)n >= sizeof(tmp)) {
        j->overflow = 1;
        return;
    }
    aegis_json_raw(j, tmp, (size_t)n);
}

static inline void aegis_json_sep(aegis_json_t *j) {
    if (j->need_comma) aegis_json_s(j, ",");
    j->need_comma = 1;
}

static inline void aegis_json_str(aegis_json_t *j, const char *s) {
    aegis_json_s(j, "\"");
    for (const unsigned char *p = (const unsigned char *)s; *p; ++p) {
        if (*p == '"' || *p == '\\') {
            char e[3] = { '\\', (char)*p, 0 };
            aegis_json_s(j, e);
        } else if (*p < 0x20 || *p >= 0x7f) {
            aegis_json_f(j, "\\u%04x", *p);
        } else {
            aegis_json_raw(j, (const char *)p, 1);
        }
    }
    aegis_json_s(j, "\"");
}

static inline void aegis_json_key(aegis_json_t *j, const char *k) {
    aegis_json_sep(j);
    aegis_json_str(j, k);
    aegis_json_s(j, ":");
    j->need_comma = 0;
}
static inline void aegis_json_obj(aegis_json_t *j, const char *k) {
    if (k) aegis_json_key(j, k);
    else aegis_json_sep(j);
    aegis_json_s(j, "{");
    j->need_comma = 0;
}
static inline void aegis_json_arr(aegis_json_t *j, const char *k) {
    if (k) aegis_json_key(j, k);
    else aegis_json_sep(j);
    aegis_json_s(j, "[");
    j->need_comma = 0;
}
static inline void aegis_json_end_obj(aegis_json_t *j) {
    aegis_json_s(j, "}");
    j->need_comma = 1;
}
static inline void aegis_json_end_arr(aegis_json_t *j) {
    aegis_json_s(j, "]");
    j->need_comma = 1;
}

static inline void aegis_json_dbl_v(aegis_json_t *j, double v, int prec) {
    if (!isfinite(v)) {
        aegis_json_s(j, "null");
        j->data_invalid = 1;
        return;
    }
    if (v == 0.0) v = 0.0; /* no "-0" */
    aegis_json_f(j, "%.*g", prec, v);
}
static inline void aegis_json_kdbl(aegis_json_t *j, const char *k, double v, int prec) {
    aegis_json_key(j, k);
    aegis_json_dbl_v(j, v, prec);
    j->need_comma = 1;
}
static inline void aegis_json_ku64(aegis_json_t *j, const char *k, uint64_t v) {
    aegis_json_key(j, k);
    aegis_json_f(j, "%llu", (unsigned long long)v);
    j->need_comma = 1;
}
static inline void aegis_json_ki64(aegis_json_t *j, const char *k, int64_t v) {
    aegis_json_key(j, k);
    aegis_json_f(j, "%lld", (long long)v);
    j->need_comma = 1;
}
static inline void aegis_json_kstr(aegis_json_t *j, const char *k, const char *v) {
    aegis_json_key(j, k);
    aegis_json_str(j, v);
    j->need_comma = 1;
}
static inline void aegis_json_kbool(aegis_json_t *j, const char *k, int v) {
    aegis_json_key(j, k);
    aegis_json_s(j, v ? "true" : "false");
    j->need_comma = 1;
}
static inline void aegis_json_adbl(aegis_json_t *j, double v, int prec) {
    aegis_json_sep(j);
    aegis_json_dbl_v(j, v, prec);
}
static inline void aegis_json_astr(aegis_json_t *j, const char *v) {
    aegis_json_sep(j);
    aegis_json_str(j, v);
}
static inline void aegis_json_au64(aegis_json_t *j, uint64_t v) {
    aegis_json_sep(j);
    aegis_json_f(j, "%llu", (unsigned long long)v);
}

#endif /* AEGIS_JSON_H */
