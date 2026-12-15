/*
 * Shared-memory tests (contract §4.9, L-03, L-06, RESMGR1-01):
 *   - created 0600 + O_EXCL, fresh segment starts with ESTOP latched, magic last;
 *   - a segment with group/other permission bits is refused;
 *   - writer SIGKILLed at random points (1000 rounds): readers always get a consistent snapshot afterwards,
 *     and the next writer's first publish is readable at once;
 *   - concurrent reader during continuous writes never accepts a torn snapshot;
 *   - ownership word packing, event ring single-writer read-back.
 */
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/wait.h>

#include "aegis_shm2.h"
#include "tcheck.h"

static void fill(aegis_snap2_t *d, uint64_t k) {
    memset(d, 0, sizeof(*d));
    d->tick = k;
    for (int j = 0; j < AEGIS_MAX_N; ++j) {
        d->in.q[j] = (double)k;
        d->out.tau[j] = (double)k;
    }
    d->shield_post.ticks = k;
    d->replies64 = k;
}

static int consistent(const aegis_snap2_t *d) {
    const uint64_t k = d->tick;
    for (int j = 0; j < AEGIS_MAX_N; ++j)
        if (d->in.q[j] != (double)k || d->out.tau[j] != (double)k) return 0;
    return d->shield_post.ticks == k && d->replies64 == k;
}

static void writer_loop(aegis_shm2_t *s, uint64_t base) {
    aegis_snap2_t d;
    for (uint64_t k = base;; ++k) {
        fill(&d, k);
        aegis_snap2_publish(s, &d);
    }
}

int main(void) {
    char name[64], err[200];
    snprintf(name, sizeof(name), "/aegis_test_%d", (int)getpid());
    shm_unlink(name);
    int created = 0;
    aegis_shm2_t *s = aegis_shm2_open(name, 2, &created, err, sizeof(err));
    CHECK(s && created, "create: %s", s ? "ok" : err);
    if (!s) return 1;
    int fd = shm_open(name, O_RDONLY, 0);
    struct stat st;
    fstat(fd, &st);
    CHECK((st.st_mode & 0777) == 0600, "mode 0600 (got %03o)", (unsigned)(st.st_mode & 0777));
    CHECK(atomic_load(&s->estop_latched) == 1 && atomic_load(&s->estop_source) == AEGIS_ESTOP_SRC_BOOT,
          "fresh segment: ESTOP latched, source BOOT");
    int c2 = 0;
    aegis_shm2_t *s2 = aegis_shm2_open(name, 2, &c2, err, sizeof(err));
    CHECK(s2 && !c2, "second open verifies and maps (no create)");
    int c3 = 0;
    CHECK(aegis_shm2_open(name, 1, &c3, err, sizeof(err)) == NULL, "robot mismatch refused: %s", err);
    fchmod(fd, 0644);
    CHECK(aegis_shm2_open(name, 2, &c3, err, sizeof(err)) == NULL, "0644 segment refused: %s", err);
    fchmod(fd, 0600);
    close(fd);

    aegis_snap2_t d;
    CHECK(aegis_snap2_read(s, &d, 3) == 0, "nothing published -> read fails explicitly");

    /* writer killed at random points */
    srand(12345);
    int ok_rounds = 0, bad = 0;
    const int rounds = 1000;
    for (int r = 0; r < rounds; ++r) {
        pid_t p = fork();
        if (p == 0) {
            writer_loop(s2, (uint64_t)r * 1000000ull + 1);
            _exit(0);
        }
        struct timespec ts = { 0, (long)(rand() % 300) * 1000 };   /* 0-300 us */
        nanosleep(&ts, NULL);
        kill(p, SIGKILL);
        waitpid(p, NULL, 0);
        if (aegis_snap2_read(s, &d, 3)) {
            if (consistent(&d)) ok_rounds++;
            else bad++;
        } else if (r > 0) {
            bad++;
        }
        /* next writer's first publish is visible immediately (no parity corruption, unlike v1) */
        fill(&d, 0xABCD00000000ull + (uint64_t)r);
        aegis_snap2_publish(s, &d);
        aegis_snap2_t e;
        if (!(aegis_snap2_read(s, &e, 1) && e.tick == d.tick && consistent(&e))) bad++;
    }
    CHECK(bad == 0, "writer SIGKILLed %d times: %d bad reads (consistent %d)", rounds, bad, ok_rounds);

    /* concurrent reader vs continuous writer: no torn copy accepted */
    pid_t w = fork();
    if (w == 0) {
        writer_loop(s2, 1);
        _exit(0);
    }
    long reads = 0, torn = 0, fails = 0;
    const uint64_t t_end = aegis_now_ns() + 700000000ull;
    while (aegis_now_ns() < t_end) {
        if (aegis_snap2_read(s, &d, 4)) {
            reads++;
            if (!consistent(&d)) torn++;
        } else {
            fails++;
        }
    }
    kill(w, SIGKILL);
    waitpid(w, NULL, 0);
    CHECK(torn == 0 && reads > 1000, "concurrent: %ld consistent reads, %ld torn accepted, %ld retry-exhausted", reads,
          torn, fails);
    printf("seqlock: %d kill rounds, concurrent reads=%ld torn=%ld retry_exhausted=%ld\n", rounds, reads, torn, fails);

    /* ownership word */
    const uint64_t ow = aegis_owner_make(AEGIS_V2_ROLE_SHADOW, 0x12345678u, 0x7ABCDEF1);
    CHECK(aegis_owner_role(ow) == AEGIS_V2_ROLE_SHADOW && aegis_owner_epoch(ow) == 0x12345678u &&
          aegis_owner_pid24(ow) == (0x7ABCDEF1 & 0xFFFFFF), "owner word pack/unpack");

    /* event ring */
    for (int i = 0; i < 300; ++i) {
        char t[32];
        snprintf(t, sizeof(t), "ev%d", i);
        aegis_ev2_push(s, 1, i == 5 ? AEGIS_LVL_CRITICAL : AEGIS_LVL_INFO, (uint32_t)i, t);
    }
    aegis_ev2_t ev;
    CHECK(atomic_load(&s->ring[1].head) == 300, "ring head");
    CHECK(aegis_ev2_get(s, 1, 300, &ev) && strcmp(ev.text, "ev299") == 0, "latest event readable");
    CHECK(!aegis_ev2_get(s, 1, 6, &ev), "overwritten event reported as lost (resmgr copies CRITICAL out early)");

    munmap(s, sizeof(*s));
    munmap(s2, sizeof(*s2));
    shm_unlink(name);
    TDONE("test_shm2");
}
