/*
 * Self-test of the v2 reference (TEST DOUBLE, contract §10.3) used as the fuzz oracle:
 *   - SHA-256: FIPS 180-4 "abc", empty, 448-bit message
 *   - HMAC-SHA256: RFC 4231 test cases 1-4, 6, 7 (+ case 5 truncated to 128 bits)
 *   - CONTRACT §3.10 golden frames (files from tools/gen_v2_vectors.py): tag + sha256 match,
 *     and the reference receive verdict for each frame is printed (a non-"ok" verdict on a golden
 *     frame is a contract inconsistency, reported, not hidden).
 * Usage: v2_golden_check <seed_dir>     exit 0 only if every crypto vector and tag matches.
 */
#include <dirent.h>
#include <stdio.h>
#include <stdlib.h>
#include "../v2/ref/aegis_v2_ref.h"

static int g_fail = 0;

static void hex(const uint8_t *b, size_t n, char *out) {
    for (size_t i = 0; i < n; ++i) sprintf(out + 2 * i, "%02x", b[i]);
}
static void unhex(const char *h, uint8_t *out, size_t *n) {
    size_t k = 0;
    for (; h[2 * k] && h[2 * k + 1]; ++k) { unsigned v; sscanf(h + 2 * k, "%2x", &v); out[k] = (uint8_t)v; }
    *n = k;
}
static void expect(const char *name, const char *got, const char *want) {
    int ok = strcmp(got, want) == 0;
    printf("%-34s %s\n", name, ok ? "PASS" : "FAIL");
    if (!ok) { printf("   got  %s\n   want %s\n", got, want); g_fail++; }
}

static void sha_case(const char *name, const void *m, size_t n, const char *want) {
    uint8_t d[32]; char h[65];
    ref_sha256(m, n, d); hex(d, 32, h); expect(name, h, want);
}

static void hmac_case(const char *name, const char *keyhex, const char *datahex, size_t trunc, const char *want) {
    uint8_t key[256], data[256], tag[32]; size_t kl, dl; char h[65];
    unhex(keyhex, key, &kl); unhex(datahex, data, &dl);
    ref_hmac_sha256(key, kl, data, dl, tag); hex(tag, trunc, h); expect(name, h, want);
}

static void rep(char *s, size_t n, const char *unit) { s[0] = 0; for (size_t i = 0; i < n; ++i) strcat(s, unit); }

int main(int argc, char **argv) {
    sha_case("SHA-256 FIPS abc", "abc", 3, "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
    sha_case("SHA-256 FIPS empty", "", 0, "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
    sha_case("SHA-256 FIPS 448-bit", "abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq", 56,
             "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1");
    static char k20[64], kaa[600], dcd[200], ddd[200], k131[300];
    rep(k20, 20, "0b"); rep(kaa, 20, "aa"); rep(ddd, 50, "dd"); rep(dcd, 50, "cd"); rep(k131, 131, "aa");
    hmac_case("HMAC RFC4231 #1", k20, "4869205468657265", 32,
              "b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7");
    hmac_case("HMAC RFC4231 #2", "4a656665", "7768617420646f2079612077616e7420666f72206e6f7468696e673f", 32,
              "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843");
    hmac_case("HMAC RFC4231 #3", kaa, ddd, 32, "773ea91e36800e46854db8ebd09181a72959098b3ef8c122d9635514ced565fe");
    hmac_case("HMAC RFC4231 #4", "0102030405060708090a0b0c0d0e0f10111213141516171819", dcd, 32,
              "82558a389a443c0ea4cc819899f2083a85f0faa3e578f8077a2e3ff46729665b");
    static char k5[64]; rep(k5, 20, "0c");
    hmac_case("HMAC RFC4231 #5 (128-bit)", k5, "546573742057697468205472756e636174696f6e", 16,
              "a3b6167473100ee06e0c796c2955552b");
    hmac_case("HMAC RFC4231 #6", k131,
              "54657374205573696e67204c6172676572205468616e20426c6f636b2d53697a65204b6579202d2048617368204b6579204669727374",
              32, "60e431591ee0b67f0d8a26aacbf5b77f8e0bc6213728c5140546040f0ee37f54");
    hmac_case("HMAC RFC4231 #7", k131,
              "5468697320697320612074657374207573696e672061206c6172676572207468616e20626c6f636b2d73697a65206b657920616e642061206c6172676572207468616e20626c6f636b2d73697a6520646174612e20546865206b6579206e6565647320746f20626520686173686564206265666f7265206265696e6720757365642062792074686520484d414320616c676f726974686d2e",
              32, "9b09ffa71b942fcb27635fbcd5b0e944bfdc63644f0713938a7f51535c3a35e2");

    if (argc > 1) {
        static const struct { const char *file; const char *tag; const char *sha; int key; } G[] = {
            {"golden_PLANT_STATE.bin", "2c4e7ac198c9380adfa75e4ef1b74478", "86da2ee6afc19b1e7cdc5bf5576ab26c620f71204ea72087afb110c263be9a1c", 1},
            {"golden_SAFE_CMD.bin", "5ebf991183a7631f67c8dea8be06c6a5", "58b5d8ca43de2663e5e71de5932acf6ace6402ae6d101c47d5dc064c5a2e6e4f", 3},
            {"golden_ESTOP_LATCH.bin", "9ba7b4ec7809f6e1ddf78bb26f297514", "78baa8cf6ab7f5db2501c838e8ecb0acd6ddc0409c5e8b82a0592d65b27a2c7b", 4},
            {"golden_OBS.bin", "95b74860110e3aabd06fddc18aca662d", "904437a7c376cd5fad5af4238c6c6138d2a1e2d4ae0e1c0f3d06e53fcce5c94f", 5},
            {"golden_POLICY_REPLY.bin", "dc526b597eb1d7adbb43c450532e6abd", "1471e755ca185d080822ecb782121e54408d874d871d7cc1e5a4bc86f100b533", 6},
        };
        for (size_t g = 0; g < sizeof(G) / sizeof(G[0]); ++g) {
            char path[1024];
            snprintf(path, sizeof(path), "%s/%s", argv[1], G[g].file);
            FILE *f = fopen(path, "rb");
            if (!f) { printf("%-34s FAIL (missing %s)\n", G[g].file, path); g_fail++; continue; }
            uint8_t buf[2048];
            size_t n = fread(buf, 1, sizeof(buf), f);
            fclose(f);
            const uint8_t *fr = buf + 1; size_t len = n - 1;
            uint8_t key[32], tag[16], d[32];
            for (int j = 0; j < 32; ++j) key[j] = (uint8_t)((32 * G[g].key + j) & 0xff);
            ref_v2_mac(key, fr, len, tag);
            char h[65];
            hex(tag, 16, h); expect(G[g].file, h, G[g].tag);
            ref_sha256(fr, len, d); hex(d, 32, h); expect("  sha256", h, G[g].sha);
            ref_reason_t r = ref_v2_open(buf[0], key, fr, len, 7, 2);
            printf("  reference receive verdict: %s\n", ref_reason_name(r));
        }
    }
    printf("%s (%d failure(s))\n", g_fail ? "FAIL" : "ALL PASS", g_fail);
    return g_fail ? 1 : 0;
}
