/*
 * SHA-256 / HMAC-SHA256 known-answer tests and the v2 golden vectors (contract §3.2, §3.10).
 *
 *   test_crypto                 run all checks
 *   test_crypto --write FILE    also write shared/vectors/v2_vectors.json from the C builders
 *
 * The golden frames are built here field-by-field from the C structs (Appendix A values) and must
 * reproduce the contract table's tags and sha256s byte for byte.
 */
#include <stdio.h>
#include <string.h>

#include "aegis_wire.h"
#include "tcheck.h"

static void hexs(const uint8_t *b, size_t n, char *out) { aegis_hex(b, n, out); }

static int hex_eq(const uint8_t *b, size_t n, const char *want) {
    char tmp[2 * 1024 + 1];
    hexs(b, n, tmp);
    return strcmp(tmp, want) == 0;
}

static void test_sha256(void) {
    uint8_t d[32];
    aegis_sha256("abc", 3, d);
    CHECK(hex_eq(d, 32, "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"), "sha256(abc)");
    aegis_sha256("", 0, d);
    CHECK(hex_eq(d, 32, "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"), "sha256(empty)");
    const char *m448 = "abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq";
    aegis_sha256(m448, strlen(m448), d);
    CHECK(hex_eq(d, 32, "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1"), "sha256(448-bit)");
    aegis_sha256_t s;
    aegis_sha256_init(&s);
    static uint8_t chunk[1000];
    memset(chunk, 'a', sizeof(chunk));
    for (int i = 0; i < 1000; ++i) {
        aegis_sha256_update(&s, chunk, sizeof(chunk));
    }
    aegis_sha256_final(&s, d);
    CHECK(hex_eq(d, 32, "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0"), "sha256(1e6 x a)");
}

static void test_hmac(void) {
    struct { uint8_t key[131]; size_t klen; const char *data; size_t dlen; const char *want; size_t tlen; } c[7];
    memset(c, 0, sizeof(c));
    memset(c[0].key, 0x0b, 20); c[0].klen = 20; c[0].data = "Hi There"; c[0].dlen = 8;
    c[0].want = "b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7"; c[0].tlen = 32;
    memcpy(c[1].key, "Jefe", 4); c[1].klen = 4; c[1].data = "what do ya want for nothing?"; c[1].dlen = 28;
    c[1].want = "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"; c[1].tlen = 32;
    static char dd[50], cd[50];
    memset(dd, 0xdd, 50); memset(cd, 0xcd, 50);
    memset(c[2].key, 0xaa, 20); c[2].klen = 20; c[2].data = dd; c[2].dlen = 50;
    c[2].want = "773ea91e36800e46854db8ebd09181a72959098b3ef8c122d9635514ced565fe"; c[2].tlen = 32;
    for (int i = 0; i < 25; ++i) c[3].key[i] = (uint8_t)(i + 1);
    c[3].klen = 25; c[3].data = cd; c[3].dlen = 50;
    c[3].want = "82558a389a443c0ea4cc819899f2083a85f0faa3e578f8077a2e3ff46729665b"; c[3].tlen = 32;
    memset(c[4].key, 0x0c, 20); c[4].klen = 20; c[4].data = "Test With Truncation"; c[4].dlen = 20;
    c[4].want = "a3b6167473100ee06e0c796c2955552b"; c[4].tlen = 16;   /* RFC 4231 case 5: 128-bit truncation */
    memset(c[5].key, 0xaa, 131); c[5].klen = 131;
    c[5].data = "Test Using Larger Than Block-Size Key - Hash Key First"; c[5].dlen = 54;
    c[5].want = "60e431591ee0b67f0d8a26aacbf5b77f8e0bc6213728c5140546040f0ee37f54"; c[5].tlen = 32;
    memset(c[6].key, 0xaa, 131); c[6].klen = 131;
    c[6].data = "This is a test using a larger than block-size key and a larger than block-size data. "
                "The key needs to be hashed before being used by the HMAC algorithm.";
    c[6].dlen = strlen(c[6].data);
    c[6].want = "9b09ffa71b942fcb27635fbcd5b0e944bfdc63644f0713938a7f51535c3a35e2"; c[6].tlen = 32;
    for (int i = 0; i < 7; ++i) {
        uint8_t out[32];
        aegis_hmac_sha256(c[i].key, c[i].klen, c[i].data, c[i].dlen, out);
        CHECK(hex_eq(out, c[i].tlen, c[i].want), "RFC 4231 case %d", i + 1);
    }
    uint8_t a[16], b[16];
    memset(a, 7, 16); memcpy(b, a, 16);
    CHECK(aegis_ct_equal(a, b, 16), "ct equal");
    b[15] ^= 1;
    CHECK(!aegis_ct_equal(a, b, 16), "ct differ last byte");
}

/* ---------------- golden vectors (Appendix A) ---------------- */
static void vkey(int i, uint8_t k[32]) {
    for (int j = 0; j < 32; ++j) k[j] = (uint8_t)((32 * i + j) & 0xff);
}
static const uint64_t S_ = 0x0123456789ABCDEFull, PS_ = 0x1111222233334444ull;
static const float VQ[8] = { .1f, -.2f, .3f, -.4f, .5f, -.6f, .7f, 0 };
static const float VDQ[8] = { .01f, .02f, .03f, .04f, .05f, .06f, .07f, 0 };
static const float VT[8] = { 1.5f, -2.5f, 3.5f, -4.5f, .5f, -.25f, .125f, 0 };

static void hdr(aegis_v2_header_t *h, unsigned type, unsigned flags, unsigned epoch, uint64_t sess, uint64_t seq) {
    h->magic = AEGIS_V2_MAGIC; h->version = 2; h->msg_type = (uint8_t)type; h->n_joints = 7;
    h->robot_id = AEGIS_V2_ROBOT_GEN3; h->flags = flags; h->epoch = epoch; h->session_id = sess; h->seq = seq;
}

static void build_rec(aegis_v2_policy_record_t *r, uint32_t magic, int keyi, float scale) {
    memset(r, 0, sizeof(*r));
    r->rec_magic = magic; r->version = 2; r->n_joints = 7; r->rflags = 0x0001;
    r->policy_session = PS_; r->policy_seq = 7; r->plant_session = S_; r->obs_seq = 40;
    r->t_obs_plant_ns = 996000000ull; r->model_hash32 = 0xDEADBEEFu; r->infer_us = 250;
    for (int j = 0; j < 8; ++j) r->tau_ai[j] = VT[j] * scale;
    r->ood_score = 0.5f;
    uint8_t k[32];
    vkey(keyi, k);
    aegis_v2_seal_record(k, r);
}

typedef struct { const char *name; int keyi; const uint8_t *frame; size_t len; const char *tag; const char *sha; } vec_t;

int main(int argc, char **argv) {
    test_sha256();
    test_hmac();

    uint8_t k[7][32];
    for (int i = 1; i <= 6; ++i) vkey(i, k[i]);

    aegis_v2_policy_record_t rp, ru;
    build_rec(&rp, AEGIS_V2_REC_MAGIC_P, 2, 1.0f);
    build_rec(&ru, AEGIS_V2_REC_MAGIC_U, 6, 2.0f);

    aegis_v2_plant_state_t ps;
    memset(&ps, 0, sizeof(ps));
    hdr(&ps.hdr, AEGIS_V2_MSG_PLANT_STATE, 0, 1, S_, 42);
    ps.t_plant_ns = 1000000000ull; ps.plant_step = 1000;
    memcpy(ps.q, VQ, sizeof(VQ)); memcpy(ps.dq, VDQ, sizeof(VDQ)); memcpy(ps.tau_applied, VT, sizeof(VT));
    ps.ft_force_b[2] = -8.0f; ps.skin_normal_b[2] = 1.0f;
    ps.sensor_ok = 7; ps.n_spheres = 1;
    ps.spheres[0].c_b[0] = 0.5f; ps.spheres[0].c_b[1] = -0.25f; ps.spheres[0].c_b[2] = 0.3f; ps.spheres[0].r = 0.12f;
    ps.spheres[0].v_b[0] = -0.5f; ps.spheres[0].human_id = 1; ps.spheres[0].kind = 1;
    ps.record = rp;
    aegis_v2_seal(AEGIS_V2_MSG_PLANT_STATE, k[1], &ps, sizeof(ps));

    aegis_v2_safe_cmd_t sc;
    memset(&sc, 0, sizeof(sc));
    hdr(&sc.hdr, AEGIS_V2_MSG_SAFE_CMD, 0, 1, 0xA5A5A5A5A5A5A5A5ull, 99);
    sc.ack_plant_seq = 42; sc.t_plant_ns_echo = 1000000000ull; sc.policy_seq_applied = 7; sc.tick = 123456;
    for (int j = 0; j < 8; ++j) { sc.tau_safe[j] = VT[j] / 2; sc.tau_ai_seen[j] = VT[j]; sc.h_joint[j] = j < 7 ? 0.25f : 0; }
    sc.speed_scale = 1.0f; sc.h_min_staff_m = 0.37f; sc.h_min_head_m = 0.62f; sc.force_limit_n = 20.0f;
    sc.task_residual = 0.0f; sc.reasons = 1; sc.clamp[0] = 1; sc.state = 2; sc.role = 1; sc.controller_pid = 4242;
    aegis_v2_seal(AEGIS_V2_MSG_SAFE_CMD, k[3], &sc, sizeof(sc));

    aegis_v2_estop_latch_t es;
    memset(&es, 0, sizeof(es));
    hdr(&es.hdr, AEGIS_V2_MSG_ESTOP_LATCH, 0, 0, 0x0BADC0DEull, 1);
    es.action = 1; es.reason = 2; es.t_wall_ns = 1700000000000000000ull;
    aegis_v2_seal(AEGIS_V2_MSG_ESTOP_LATCH, k[4], &es, sizeof(es));

    aegis_v2_obs_t ob;
    memset(&ob, 0, sizeof(ob));
    hdr(&ob.hdr, AEGIS_V2_MSG_OBS, 0, 0, S_, 42);
    ob.t_plant_ns = 1000000000ull; ob.plant_step = 1000; ob.obs_dim = 40; ob.qnx_state = 1;
    for (int i = 0; i < 40; ++i) ob.obs[i] = (float)(i / 100.0);
    aegis_v2_seal(AEGIS_V2_MSG_OBS, k[5], &ob, sizeof(ob));

    aegis_v2_policy_reply_t pr;
    memset(&pr, 0, sizeof(pr));
    hdr(&pr.hdr, AEGIS_V2_MSG_POLICY_REPLY, 0, 0, PS_, 7);
    pr.record = rp;
    aegis_v2_seal(AEGIS_V2_MSG_POLICY_REPLY, k[6], &pr, sizeof(pr));

    const vec_t vecs[] = {
        { "PLANT_STATE", 1, (const uint8_t *)&ps, sizeof(ps), "2c4e7ac198c9380adfa75e4ef1b74478",
          "86da2ee6afc19b1e7cdc5bf5576ab26c620f71204ea72087afb110c263be9a1c" },
        { "SAFE_CMD", 3, (const uint8_t *)&sc, sizeof(sc), "5ebf991183a7631f67c8dea8be06c6a5",
          "58b5d8ca43de2663e5e71de5932acf6ace6402ae6d101c47d5dc064c5a2e6e4f" },
        { "ESTOP_LATCH", 4, (const uint8_t *)&es, sizeof(es), "9ba7b4ec7809f6e1ddf78bb26f297514",
          "78baa8cf6ab7f5db2501c838e8ecb0acd6ddc0409c5e8b82a0592d65b27a2c7b" },
        { "OBS", 5, (const uint8_t *)&ob, sizeof(ob), "95b74860110e3aabd06fddc18aca662d",
          "904437a7c376cd5fad5af4238c6c6138d2a1e2d4ae0e1c0f3d06e53fcce5c94f" },
        { "POLICY_REPLY", 6, (const uint8_t *)&pr, sizeof(pr), "dc526b597eb1d7adbb43c450532e6abd",
          "1471e755ca185d080822ecb782121e54408d874d871d7cc1e5a4bc86f100b533" },
        { "POLICY_RECORD_P", 2, (const uint8_t *)&rp, sizeof(rp), "c945399c5073ef5e119b779d5a43aafd",
          "dce3617ff65b2aa6767da645b5387fad2208f79c858ffc4111896e6b633e495a" },
        { "POLICY_RECORD_U", 6, (const uint8_t *)&ru, sizeof(ru), "001daf549d5be649516ef40a8c6d4b9e",
          "3c27238c802230d03ffb2c097a06ad6ac9f8f0e2ea71f38d688986073a7b414d" },
    };
    const int nv = (int)(sizeof(vecs) / sizeof(vecs[0]));
    for (int i = 0; i < nv; ++i) {
        uint8_t d[32];
        aegis_sha256(vecs[i].frame, vecs[i].len, d);
        CHECK(hex_eq(vecs[i].frame + vecs[i].len - 16, 16, vecs[i].tag), "%s tag", vecs[i].name);
        CHECK(hex_eq(d, 32, vecs[i].sha), "%s sha256", vecs[i].name);
        CHECK(aegis_v2_mac_ok(k[vecs[i].keyi], vecs[i].frame, vecs[i].len), "%s mac verifies", vecs[i].name);
    }
    CHECK(hex_eq((const uint8_t *)&es, sizeof(es),
                 "025861ae020307020000000000000000dec0ad0b000000000100000000000000010000000200000000002a36fe"
                 "9c97179ba7b4ec7809f6e1ddf78bb26f297514"), "full ESTOP frame");

    /* key fingerprints of the vector keys */
    const char *fps[7] = { "", "72dbb733", "ca2a4fe7", "4d8d274f", "82d86408", "00e98867", "ec071e0a" };
    for (int i = 1; i <= 6; ++i) {
        char fp[9];
        aegis_key_fp(k[i], 32, fp);
        CHECK(strcmp(fp, fps[i]) == 0, "fp key %d = %s", i, fp);
    }

    /* structural check API: a correct SAFE_CMD passes, the wrong key is a MAC reject, one flipped bit too */
    CHECK(aegis_v2_check(AEGIS_V2_MSG_SAFE_CMD, k[3], &sc, sizeof(sc), 7, 2) == AEGIS_REJ_OK, "SAFE_CMD check ok");
    CHECK(aegis_v2_check(AEGIS_V2_MSG_SAFE_CMD, k[1], &sc, sizeof(sc), 7, 2) == AEGIS_REJ_MAC, "wrong key -> mac");
    CHECK(aegis_v2_check(AEGIS_V2_MSG_ESTOP_LATCH, k[1], &es, sizeof(es), 0, 0) == AEGIS_REJ_ESTOP_MAC, "estop mac");
    CHECK(aegis_v2_check(AEGIS_V2_MSG_ESTOP_LATCH, k[4], &es, sizeof(es), 0, 0) == AEGIS_REJ_OK, "estop ok");
    aegis_v2_safe_cmd_t bad = sc;
    ((uint8_t *)&bad)[70] ^= 0x10;
    CHECK(aegis_v2_check(AEGIS_V2_MSG_SAFE_CMD, k[3], &bad, sizeof(bad), 7, 2) == AEGIS_REJ_MAC, "bitflip -> mac");
    CHECK(aegis_v2_check(AEGIS_V2_MSG_SAFE_CMD, k[3], &sc, sizeof(sc) - 1, 7, 2) == AEGIS_REJ_LEN, "len");
    /* The Appendix-A PLANT_STATE carries a policy record while header.flags lacks HAS_POLICY_RECORD:
     * it is MAC-valid but violates the padding rule (documented in docs/mega/requests/qnx-core.md). */
    CHECK(aegis_v2_check(AEGIS_V2_MSG_PLANT_STATE, k[1], &ps, sizeof(ps), 7, 2) == AEGIS_REJ_PADDING,
          "golden PLANT_STATE: record without HAS_POLICY_RECORD flag -> padding");

    if (argc == 3 && strcmp(argv[1], "--write") == 0) {
        FILE *f = fopen(argv[2], "w");
        if (!f) { perror(argv[2]); return 2; }
        fprintf(f, "{\n  \"_generator\": \"qnx_target/tests/v2/test_crypto.c (C builders, contract Appendix A values)\",\n");
        for (int i = 0; i < nv; ++i) {
            static char kh[65], fh[2 * 1024 + 1];
            hexs(k[vecs[i].keyi], 32, kh);
            hexs(vecs[i].frame, vecs[i].len, fh);
            fprintf(f, "  \"%s\": {\"key_hex\": \"%s\", \"frame_hex\": \"%s\"}%s\n", vecs[i].name, kh, fh,
                    i + 1 < nv ? "," : "");
        }
        fprintf(f, "}\n");
        fclose(f);
        printf("wrote %s\n", argv[2]);
    }
    TDONE("test_crypto");
}
