/*
 * Strict RFC 8259 JSON validator (test only). Bounded recursion, no heap.
 * Rejects what Python's json.loads(..., parse_constant=reject) and browsers' JSON.parse reject:
 * NaN / Infinity / nan / inf tokens, trailing commas, leading zeros, control characters in
 * strings, invalid UTF-8, unescaped quotes, trailing garbage.
 *
 * json_strict_object(buf, len, &err) -> 1 if buf[0..len) is exactly one JSON object
 * optionally followed by whitespace (the status node ends with "\n").
 */
#ifndef AEGIS_JSON_STRICT_H
#define AEGIS_JSON_STRICT_H

#include <stddef.h>
#include <stdint.h>

typedef struct {
    const unsigned char *s;
    size_t n, i;
    int depth;
    const char *err;
    size_t err_at;
} jz_t;

#define JZ_MAX_DEPTH 64

static int jz_fail(jz_t *j, const char *e) {
    if (!j->err) { j->err = e; j->err_at = j->i; }
    return 0;
}
static void jz_ws(jz_t *j) {
    while (j->i < j->n && (j->s[j->i] == ' ' || j->s[j->i] == '\t' || j->s[j->i] == '\n' || j->s[j->i] == '\r'))
        j->i++;
}
static int jz_value(jz_t *j);

static int jz_utf8(jz_t *j) {
    unsigned char c = j->s[j->i];
    int need; uint32_t cp;
    if (c < 0x80) { j->i++; return 1; }
    else if ((c & 0xE0) == 0xC0) { need = 1; cp = c & 0x1F; }
    else if ((c & 0xF0) == 0xE0) { need = 2; cp = c & 0x0F; }
    else if ((c & 0xF8) == 0xF0) { need = 3; cp = c & 0x07; }
    else return jz_fail(j, "invalid UTF-8 lead byte");
    if (j->i + (size_t)need >= j->n) return jz_fail(j, "truncated UTF-8");
    for (int k = 1; k <= need; ++k) {
        unsigned char cc = j->s[j->i + (size_t)k];
        if ((cc & 0xC0) != 0x80) return jz_fail(j, "invalid UTF-8 continuation");
        cp = (cp << 6) | (cc & 0x3F);
    }
    if ((need == 1 && cp < 0x80) || (need == 2 && cp < 0x800) || (need == 3 && cp < 0x10000) ||
        cp > 0x10FFFF || (cp >= 0xD800 && cp <= 0xDFFF))
        return jz_fail(j, "overlong/invalid UTF-8 code point");
    j->i += (size_t)need + 1;
    return 1;
}

static int jz_string(jz_t *j) {
    j->i++; /* opening quote */
    while (j->i < j->n) {
        unsigned char c = j->s[j->i];
        if (c == '"') { j->i++; return 1; }
        if (c < 0x20) return jz_fail(j, "control character in string");
        if (c == '\\') {
            if (++j->i >= j->n) return jz_fail(j, "truncated escape");
            c = j->s[j->i];
            if (c == 'u') {
                for (int k = 1; k <= 4; ++k) {
                    if (j->i + (size_t)k >= j->n) return jz_fail(j, "truncated \\u");
                    unsigned char h = j->s[j->i + (size_t)k];
                    if (!((h >= '0' && h <= '9') || (h >= 'a' && h <= 'f') || (h >= 'A' && h <= 'F')))
                        return jz_fail(j, "bad \\u hex");
                }
                j->i += 5;
            } else if (c == '"' || c == '\\' || c == '/' || c == 'b' || c == 'f' || c == 'n' || c == 'r' || c == 't') {
                j->i++;
            } else {
                return jz_fail(j, "bad escape");
            }
            continue;
        }
        if (!jz_utf8(j)) return 0;
    }
    return jz_fail(j, "unterminated string");
}

static int jz_digits(jz_t *j) {
    size_t st = j->i;
    while (j->i < j->n && j->s[j->i] >= '0' && j->s[j->i] <= '9') j->i++;
    return j->i > st;
}

static int jz_number(jz_t *j) {
    if (j->s[j->i] == '-') j->i++;
    if (j->i >= j->n) return jz_fail(j, "truncated number");
    if (j->s[j->i] == '0') {
        j->i++;
    } else if (j->s[j->i] >= '1' && j->s[j->i] <= '9') {
        jz_digits(j);
    } else {
        return jz_fail(j, "not a number (NaN/Infinity/garbage?)");
    }
    if (j->i < j->n && j->s[j->i] == '.') {
        j->i++;
        if (!jz_digits(j)) return jz_fail(j, "no digits after '.'");
    }
    if (j->i < j->n && (j->s[j->i] == 'e' || j->s[j->i] == 'E')) {
        j->i++;
        if (j->i < j->n && (j->s[j->i] == '+' || j->s[j->i] == '-')) j->i++;
        if (!jz_digits(j)) return jz_fail(j, "no exponent digits");
    }
    return 1;
}

static int jz_lit(jz_t *j, const char *w) {
    size_t k = 0;
    for (; w[k]; ++k) {
        if (j->i + k >= j->n || j->s[j->i + k] != (unsigned char)w[k]) return jz_fail(j, "bad literal");
    }
    j->i += k;
    return 1;
}

static int jz_container(jz_t *j, char close) {
    if (++j->depth > JZ_MAX_DEPTH) return jz_fail(j, "too deep");
    j->i++;
    jz_ws(j);
    if (j->i < j->n && j->s[j->i] == (unsigned char)close) { j->i++; j->depth--; return 1; }
    for (;;) {
        jz_ws(j);
        if (close == '}') {
            if (j->i >= j->n || j->s[j->i] != '"') return jz_fail(j, "expected key");
            if (!jz_string(j)) return 0;
            jz_ws(j);
            if (j->i >= j->n || j->s[j->i] != ':') return jz_fail(j, "expected ':'");
            j->i++;
        }
        if (!jz_value(j)) return 0;
        jz_ws(j);
        if (j->i >= j->n) return jz_fail(j, "unterminated container");
        if (j->s[j->i] == ',') { j->i++; continue; }
        if (j->s[j->i] == (unsigned char)close) { j->i++; j->depth--; return 1; }
        return jz_fail(j, "expected ',' or close");
    }
}

static int jz_value(jz_t *j) {
    jz_ws(j);
    if (j->i >= j->n) return jz_fail(j, "expected value");
    unsigned char c = j->s[j->i];
    if (c == '{') return jz_container(j, '}');
    if (c == '[') return jz_container(j, ']');
    if (c == '"') return jz_string(j);
    if (c == 't') return jz_lit(j, "true");
    if (c == 'f') return jz_lit(j, "false");
    if (c == 'n' && j->i + 1 < j->n && j->s[j->i + 1] == 'u') return jz_lit(j, "null");
    return jz_number(j);
}

static inline int json_strict_object(const char *buf, size_t len, const char **err, size_t *err_at) {
    jz_t j = { (const unsigned char *)buf, len, 0, 0, 0, 0 };
    jz_ws(&j);
    int ok = (j.i < j.n && j.s[j.i] == '{') ? jz_value(&j) : jz_fail(&j, "not an object");
    if (ok) {
        jz_ws(&j);
        if (j.i != j.n) ok = jz_fail(&j, "trailing garbage");
    }
    if (err) *err = j.err;
    if (err_at) *err_at = j.err_at;
    return ok;
}

#endif /* AEGIS_JSON_STRICT_H */
