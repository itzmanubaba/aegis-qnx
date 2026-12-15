/*
 * resmgr node semantics without a transport: strict write parsers (embedded NUL, oversize, partial tokens,
 * numbers), ESTOP latch / RESET+ENABLE window, command application, status JSON (§4.10) incl. non-finite -> null +
 * data_invalid, size bound, snapshot-unavailable error object, audit store (CRITICAL never evicted).
 */
#include <stdio.h>
#include <stdlib.h>

#include "aegis_status2.h"
#include "robot_gen3.h"
#include "tcheck.h"

static int W(int (*fn)(const char *, size_t), const char *s) { return fn(s, strlen(s)); }

int main(void) {
    /* ---- estop ---- */
    CHECK(W(aegis_parse_estop, "1") == 0 && W(aegis_parse_estop, "1\n") == 0 && W(aegis_parse_estop, "LATCH\n") == 0,
          "estop accepts 1 / LATCH");
    const char *bad_estop[] = { "0", "0\n", "RESET", "11", "1 ", " 1", "latch", "1\n\n", "", "\n", "STOP" };
    for (unsigned i = 0; i < sizeof(bad_estop) / sizeof(bad_estop[0]); ++i)
        CHECK(W(aegis_parse_estop, bad_estop[i]) == -EINVAL, "estop rejects '%s'", bad_estop[i]);
    CHECK(aegis_parse_estop("1\0garbage", 9) == -EINVAL, "estop rejects embedded NUL");
    char big[300];
    memset(big, '1', sizeof(big));
    CHECK(aegis_parse_estop(big, sizeof(big)) == -EINVAL, "estop rejects > 128 bytes");
    /* ---- estop_reset ---- */
    CHECK(W(aegis_parse_estop_reset, "RESET\n") == 1 && W(aegis_parse_estop_reset, "ENABLE") == 2, "reset tokens");
    CHECK(W(aegis_parse_estop_reset, "RESETX") == -EINVAL && W(aegis_parse_estop_reset, "RESET ENABLE") == -EINVAL &&
          W(aegis_parse_estop_reset, "0") == -EINVAL, "reset partial tokens rejected");
    /* ---- cmd ---- */
    aegis_cmd_t c;
    CHECK(aegis_parse_cmd("RESPAWN\n", 8, &c) == 0 && c.kind == AEGIS_CMD_RESPAWN, "RESPAWN");
    CHECK(aegis_parse_cmd("HANDBACK", 8, &c) == 0 && c.kind == AEGIS_CMD_HANDBACK, "HANDBACK");
    CHECK(aegis_parse_cmd("RESET_COUNTERS", 14, &c) == 0, "RESET_COUNTERS");
    CHECK(aegis_parse_cmd("MARK take_01-A", 14, &c) == 0 && strcmp(c.tok, "take_01-A") == 0, "MARK token");
    const char *bad_cmd[] = { "MARK ", "MARK a b", "MARK a;rm", "MARK 012345678901234567890123456789012", "PAYLOAD -1",
                              "PAYLOAD 2.1", "PAYLOAD 1e0", "PAYLOAD nan", "PAYLOAD inf", "PAYLOAD 0x1", "PAYLOAD .5",
                              "PAYLOAD 5.", "PAYLOAD ", "LOG_LEVEL 4", "LOG_LEVEL 01", "LOG_LEVEL -1", "respawn",
                              "RESPAWN now", "RESPAWNX", "SHUTDOWN", "PAYLOAD 1.0000000001" };
    for (unsigned i = 0; i < sizeof(bad_cmd) / sizeof(bad_cmd[0]); ++i)
        CHECK(aegis_parse_cmd(bad_cmd[i], strlen(bad_cmd[i]), &c) == -EINVAL, "cmd rejects '%s'", bad_cmd[i]);
    CHECK(aegis_parse_cmd("PAYLOAD 0.25\n", 13, &c) == 0 && c.kind == AEGIS_CMD_PAYLOAD && fabs(c.kg - 0.25) < 1e-12,
          "PAYLOAD 0.25");
    CHECK(aegis_parse_cmd("PAYLOAD 2", 9, &c) == 0 && c.kg == 2.0, "PAYLOAD 2 (upper bound inclusive)");
    CHECK(aegis_parse_cmd("LOG_LEVEL 3", 11, &c) == 0 && c.level == 3, "LOG_LEVEL 3");
    CHECK(aegis_parse_cmd("RESPAWN\0X", 9, &c) == -EINVAL, "cmd embedded NUL rejected");

    /* ---- shm-backed apply ---- */
    char name[64], err[200];
    snprintf(name, sizeof(name), "/aegis_tstat_%d", (int)getpid());
    shm_unlink(name);
    int created;
    aegis_shm2_t *s = aegis_shm2_open(name, 2, &created, err, sizeof(err));
    CHECK(s != NULL, "shm: %s", s ? "ok" : err);
    if (!s) return 1;
    const uint64_t t0 = 5000000000ull;
    CHECK(atomic_load(&s->estop_latched) == 1, "boot latched");
    CHECK(aegis_apply_estop_reset(s, 2, t0) == -EINVAL, "ENABLE without RESET refused");
    CHECK(aegis_apply_estop_reset(s, 1, t0) == 0, "RESET arms");
    CHECK(aegis_apply_estop_reset(s, 2, t0 + 10001000000ull) == -ETIMEDOUT && atomic_load(&s->estop_latched) == 1,
          "ENABLE after 10 s window refused");
    CHECK(aegis_apply_estop_reset(s, 1, t0) == 0 && aegis_apply_estop_reset(s, 2, t0 + 500000000ull) == 0 &&
          atomic_load(&s->estop_latched) == 0, "RESET then ENABLE within 10 s clears");
    CHECK(aegis_apply_estop_reset(s, 1, t0) == -EINVAL, "RESET when not latched refused");
    aegis_apply_estop(s, AEGIS_ESTOP_SRC_DEV);
    CHECK(atomic_load(&s->estop_latched) == 1 && atomic_load(&s->estop_source) == AEGIS_ESTOP_SRC_DEV &&
          atomic_load(&s->estop_events) == 1, "latch via dev");
    aegis_parse_cmd("PAYLOAD 0.75", 12, &c);
    aegis_apply_cmd(s, &c);
    CHECK(fabs(aegis_shm2_payload(s) - 0.75) < 1e-12 && atomic_load(&s->payload_seq) == 1, "payload applied");

    /* ---- status ---- */
    static char buf[AEGIS_STATUS_MAX];
    aegis_status_ctx_t cx = { "linux-mock", "0123456789abcdef", 42 };
    size_t n = aegis_status_render(buf, sizeof(buf), &cx, s);
    CHECK(n > 0 && strstr(buf, "\"error\":\"no_snapshot\"") != NULL, "no snapshot -> error object: %s", buf);
    static aegis_snap2_t sn;
    memset(&sn, 0, sizeof(sn));
    sn.robot_id = 2;
    sn.n = 7;
    sn.pid = 1234;
    sn.role = AEGIS_V2_ROLE_PRIMARY;
    sn.tick = 99;
    sn.out.state = AEGIS_ST_CBF_CLAMPED;
    sn.out.reasons = AEGIS_RB(CLAMP_JOINT_POS) | AEGIS_RB(TORQUE_SAT);
    for (int j = 0; j < 7; ++j) {
        sn.in.q[j] = 0.1 * j;
        sn.out.tau[j] = -1.5 * j;
        sn.out.h_joint[j] = 0.5;
    }
    sn.out.speed_scale = 1.0;
    snprintf(sn.params_hash, sizeof(sn.params_hash), "0123456789abcdef");
    aegis_snap2_publish(s, &sn);
    n = aegis_status_render(buf, sizeof(buf), &cx, s);
    CHECK(n > 0 && n <= AEGIS_STATUS_MAX && buf[n - 1] == '\n', "status rendered (%zu bytes)", n);
    CHECK(strstr(buf, "\"state\":\"CBF_CLAMPED\"") && strstr(buf, "\"reasons\":[\"CLAMP_JOINT_POS\",\"TORQUE_SAT\"]"),
          "state + reason names");
    CHECK(strstr(buf, "\"data_invalid\":false") != NULL, "data_invalid false");
    sn.in.q[3] = NAN;
    sn.out.tau[2] = INFINITY;
    aegis_snap2_publish(s, &sn);
    n = aegis_status_render(buf, sizeof(buf), &cx, s);
    CHECK(strstr(buf, "null") && strstr(buf, "\"data_invalid\":true") && !strstr(buf, ",nan") && !strstr(buf, "[nan") &&
              !strstr(buf, ",inf") && !strstr(buf, "[inf") && !strstr(buf, "-inf"),
          "non-finite -> null + data_invalid:true");
    FILE *f = fopen(getenv("AEGIS_STATUS_DUMP") ? getenv("AEGIS_STATUS_DUMP") : "/dev/null", "w");
    if (f) {
        fwrite(buf, 1, n, f);
        fclose(f);
    }
    /* params */
    aegis_shield_cfg_t cfg;
    aegis_shield_cfg_default(&cfg, 8, 25);
    aegis_params_block_t pb;
    aegis_params_fill(&pb, &aegis_robot_gen3, &cfg, 0.0);
    char h1[17], h2[17];
    aegis_params_hash(&pb, h1);
    pb.payload_declared_kg = 0.5;
    aegis_params_hash(&pb, h2);
    CHECK(strlen(h1) == 16 && strcmp(h1, h2) != 0, "params_hash 16 hex, changes with payload (%s/%s)", h1, h2);
    static char pbuf[16384];
    CHECK(aegis_params_render(pbuf, sizeof(pbuf), &pb) > 0 && strstr(pbuf, h2), "params JSON carries its hash");
    printf("params_hash(gen3, L=8, W=25, payload 0) = %s\n", h1);
    /* audit: CRITICAL never evicted */
    static aegis_audit_t a;
    memset(&a, 0, sizeof(a));
    aegis_audit_add(&a, 2, AEGIS_LVL_CRITICAL, 1, 1, 1, "first critical");
    for (int i = 0; i < 5000; ++i) aegis_audit_add(&a, 0, AEGIS_LVL_INFO, 2, 1, (uint64_t)i, "flood");
    static char abuf[1 << 16];
    aegis_audit_render(&a, abuf, sizeof(abuf));
    CHECK(strstr(abuf, "first critical") != NULL, "CRITICAL survives a 5000-entry flood");
    shm_unlink(name);
    TDONE("test_status");
}
