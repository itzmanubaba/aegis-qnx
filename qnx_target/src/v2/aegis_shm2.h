/*
 * v2 shared memory (contract §4.9): created O_CREAT|O_EXCL mode 0600 by the first of resmgr/primary, verified by
 * everyone else (size, version, owner uid, no group/other bits), magic written last. A fresh segment starts
 * with ESTOP latched (source BOOT).
 *
 * Snapshot: two slots + atomic index flip. The writer fills the slot the index does NOT point at, bracketed by
 * seq_begin/seq_end, then flips the index. A writer killed at any instruction leaves the published slot intact,
 * so readers are never blocked (L-03). Readers retry a bounded number of times and report failure explicitly.
 *
 * Ownership word (64-bit CAS): role<<56 | epoch<<24 | pid24. The full pid is kept next to it (QNX pids exceed
 * 2^24). Takeover increments the epoch; SAFE_CMD carries it (fencing, L-05).
 *
 * Event rings: one single-writer ring per controller slot; the resmgr is the only reader (audit node).
 * Keys are never stored here (the rx state is published with key bytes zeroed).
 */
#ifndef AEGIS_SHM2_H
#define AEGIS_SHM2_H

#include <errno.h>
#include <fcntl.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "aegis_rx.h"
#include "aegis_shield.h"

#define AEGIS_SHM2_MAGIC    0xAE615348u
#define AEGIS_SHM2_VERSION  2u
#define AEGIS_SHM2_DEFAULT  "/aegis_state"

#define AEGIS_SLOT_PRIMARY  0   /* aegis_primary binary */
#define AEGIS_SLOT_SHADOW   1   /* aegis_shadow binary */

#define AEGIS_CTL_NONE      0u
#define AEGIS_CTL_ACTIVE    1u
#define AEGIS_CTL_STANDBY   2u

#define AEGIS_HIST_EDGES_US { 10, 25, 50, 100, 250, 500, 1000 }
#define AEGIS_ESTOP_SRC_NONE      0u
#define AEGIS_ESTOP_SRC_BOOT      1u
#define AEGIS_ESTOP_SRC_DEV       2u   /* /dev/aegis/estop */
#define AEGIS_ESTOP_SRC_UDP       3u   /* ESTOP_LATCH datagram */
#define AEGIS_ESTOP_SRC_CTRL      4u   /* controller escalation (e.g. lockstep / redundancy) */

#define AEGIS_LVL_INFO      0u
#define AEGIS_LVL_WARN      1u
#define AEGIS_LVL_CRITICAL  2u

static inline const char *aegis_estop_src_name(unsigned s) {
    static const char *n[] = { "NONE", "BOOT", "DEV", "UDP", "CONTROLLER" };
    return s < 5 ? n[s] : "UNKNOWN";
}

/* ---------- ownership word ---------- */
static inline uint64_t aegis_owner_make(unsigned role, uint32_t epoch, int pid) {
    return ((uint64_t)(role & 0xFFu) << 56) | ((uint64_t)epoch << 24) | ((uint64_t)pid & 0xFFFFFFu);
}
static inline unsigned aegis_owner_role(uint64_t w) { return (unsigned)(w >> 56); }
static inline uint32_t aegis_owner_epoch(uint64_t w) { return (uint32_t)((w >> 24) & 0xFFFFFFFFu); }
static inline uint32_t aegis_owner_pid24(uint64_t w) { return (uint32_t)(w & 0xFFFFFFu); }

/* ---------- snapshot (published by the active controller every tick) ---------- */
typedef struct {
    uint64_t t_ns;
    uint64_t tick;
    uint32_t epoch;
    int32_t  pid;
    uint8_t  role;          /* AEGIS_V2_ROLE_* of the publishing controller */
    uint8_t  promoted;
    uint8_t  robot_id;
    uint8_t  n;
    uint32_t replies;
    aegis_shield_t     shield_pre;
    aegis_shield_t     shield_post;
    aegis_shield_in_t  in;
    aegis_shield_out_t out;
    aegis_rx_t         rx;          /* key bytes zeroed */
    double   payload_kg;
    uint64_t replies64;
    uint64_t deadline_misses;
    uint64_t max_jitter_us;
    uint64_t overruns;
    uint64_t send_errors;
    char     params_hash[17];
    char     peer[31];
    char     key_fp[4][9];      /* plant, policy, cmd, estop fingerprints */
    uint8_t  bypass;            /* mock --shield bypass (NC-2): no filter */
    char     pad[3];
    aegis_params_block_t params;  /* the active controller's canonical params (hash source) */
    /* per-tick timing histograms (Tier B), bucket upper edges AEGIS_HIST_EDGES_US, last bucket open-ended */
    uint64_t lat_hist[8];         /* release lateness of the 2 ms pulse vs the expected period */
    uint64_t exec_hist[8];        /* pulse receipt -> snapshot published */
    uint64_t exec_max_us;
} aegis_snap2_t;

typedef struct {
    _Atomic uint64_t seq_begin;
    _Atomic uint64_t seq_end;
    aegis_snap2_t    data;
} aegis_snap_slot_t;

/* ---------- per-controller block ---------- */
typedef struct {
    _Atomic int32_t  pid;
    _Atomic uint32_t role;          /* AEGIS_CTL_* */
    _Atomic uint64_t tick_hb_ns;    /* every loop iteration */
    _Atomic uint64_t drive_hb_ns;   /* only after a tick that SENT a SAFE_CMD (liveness = driving, L-04) */
    _Atomic uint64_t last_rx_ns;    /* last datagram of any kind seen by the active */
    _Atomic uint64_t ticks;
    _Atomic uint32_t bound;         /* the active owns the UDP socket */
    _Atomic uint32_t cpu;
    _Atomic int32_t  prio;
    _Atomic uint32_t policy;        /* scheduling policy actually in effect */
    _Atomic uint64_t start_ns;
    char             binary_sha256[65];
    char             pad[7];
} aegis_ctl_t;

/* ---------- event ring ---------- */
#define AEGIS_RING2_N 256
typedef struct {
    _Atomic uint64_t seq;    /* 0 = empty; else 1-based sequence number, written last */
    uint64_t t_ns;
    uint32_t level;
    uint32_t code;
    int32_t  pid;
    uint32_t pad;
    char     text[96];
} aegis_ev2_t;

typedef struct {
    _Atomic uint64_t head;   /* number of events ever written */
    aegis_ev2_t      e[AEGIS_RING2_N];
} aegis_ring2_t;

typedef struct {
    uint32_t magic_pending;          /* layout guard; real magic below written last */
    uint32_t version;
    uint32_t size;
    uint32_t robot_id;
    _Atomic uint64_t owner;
    _Atomic int32_t  owner_pid;      /* full pid of the owner */
    _Atomic uint32_t epoch;          /* highest epoch ever issued */
    _Atomic uint32_t estop_latched;
    _Atomic uint32_t estop_source;
    _Atomic uint64_t estop_events;
    _Atomic uint32_t reset_armed;
    _Atomic uint32_t pad0;
    _Atomic uint64_t reset_armed_ns;
    _Atomic uint64_t failover_count;
    _Atomic uint64_t respawns;
    _Atomic uint64_t lockstep_checks;
    _Atomic uint64_t lockstep_mismatch;
    _Atomic uint32_t handback_req;
    _Atomic uint32_t handback_done;   /* last handback_req value consumed (by whoever was active) */
    _Atomic uint32_t respawn_req;
    _Atomic uint32_t reset_counters_seq;
    _Atomic uint32_t log_level;
    _Atomic uint64_t payload_bits;   /* declared payload kg (double bits) */
    _Atomic uint32_t payload_seq;
    _Atomic uint32_t mark_seq;
    char             mark[40];
    aegis_ctl_t      ctl[2];
    _Atomic uint64_t snap_seq;
    _Atomic uint32_t snap_idx;
    _Atomic uint32_t pad1;
    aegis_snap_slot_t slot[2];
    aegis_ring2_t     ring[2];
    _Atomic uint32_t magic;          /* written last by the creator */
    uint32_t         pad2;
} aegis_shm2_t;

static inline uint64_t aegis_now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static inline const char *aegis_shm2_name(void) {
    const char *n = getenv("AEGIS_SHM_NAME");
    return (n && n[0] == '/' && strlen(n) < 64) ? n : AEGIS_SHM2_DEFAULT;
}

static inline void aegis_shm2_init_fresh(aegis_shm2_t *s, uint32_t robot_id) {
    memset(s, 0, sizeof(*s));
    s->magic_pending = AEGIS_SHM2_MAGIC;
    s->version = AEGIS_SHM2_VERSION;
    s->size = (uint32_t)sizeof(*s);
    s->robot_id = robot_id;
    atomic_store(&s->estop_latched, 1u);              /* fresh segment starts latched (RESMGR1-01) */
    atomic_store(&s->estop_source, AEGIS_ESTOP_SRC_BOOT);
    atomic_store(&s->log_level, 1u);
}

/*
 * Open or create. err receives a short reason on failure. created = 1 if this call created the segment.
 * robot_id 0 = accept whatever the creator set (resmgr).
 */
static inline aegis_shm2_t *aegis_shm2_open(const char *name, uint32_t robot_id, int *created, char *err, size_t errlen) {
    *created = 0;
    int fd = shm_open(name, O_RDWR | O_CREAT | O_EXCL, 0600);
    if (fd >= 0) {
        if (fchmod(fd, 0600) != 0 || ftruncate(fd, (off_t)sizeof(aegis_shm2_t)) != 0) {
            snprintf(err, errlen, "init %s: %s", name, strerror(errno));
            close(fd);
            shm_unlink(name);
            return NULL;
        }
        aegis_shm2_t *s = (aegis_shm2_t *)mmap(NULL, sizeof(aegis_shm2_t), PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
        close(fd);
        if (s == MAP_FAILED) {
            snprintf(err, errlen, "mmap %s: %s", name, strerror(errno));
            shm_unlink(name);
            return NULL;
        }
        aegis_shm2_init_fresh(s, robot_id);
        atomic_store_explicit(&s->magic, AEGIS_SHM2_MAGIC, memory_order_release);
        *created = 1;
        return s;
    }
    if (errno != EEXIST) {
        snprintf(err, errlen, "shm_open %s: %s", name, strerror(errno));
        return NULL;
    }
    fd = shm_open(name, O_RDWR, 0);
    if (fd < 0) {
        snprintf(err, errlen, "shm_open %s: %s", name, strerror(errno));
        return NULL;
    }
    struct stat st;
    if (fstat(fd, &st) != 0) {
        snprintf(err, errlen, "fstat %s: %s", name, strerror(errno));
        close(fd);
        return NULL;
    }
    if ((st.st_mode & 077) != 0 || st.st_uid != geteuid()) {
        snprintf(err, errlen, "%s: refusing segment with mode %03o uid %d (need 0600, uid %d)", name,
                 (unsigned)(st.st_mode & 0777), (int)st.st_uid, (int)geteuid());
        close(fd);
        return NULL;
    }
    /* creator may still be sizing it */
    for (int i = 0; i < 100 && st.st_size < (off_t)sizeof(aegis_shm2_t); ++i) {
        struct timespec d = { 0, 10000000 };
        nanosleep(&d, NULL);
        fstat(fd, &st);
    }
    if (st.st_size != (off_t)sizeof(aegis_shm2_t)) {
        snprintf(err, errlen, "%s: size %lld != %zu (stale layout? remove it)", name, (long long)st.st_size,
                 sizeof(aegis_shm2_t));
        close(fd);
        return NULL;
    }
    aegis_shm2_t *s = (aegis_shm2_t *)mmap(NULL, sizeof(aegis_shm2_t), PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (s == MAP_FAILED) {
        snprintf(err, errlen, "mmap %s: %s", name, strerror(errno));
        return NULL;
    }
    for (int i = 0; i < 100 && atomic_load_explicit(&s->magic, memory_order_acquire) != AEGIS_SHM2_MAGIC; ++i) {
        struct timespec d = { 0, 10000000 };
        nanosleep(&d, NULL);
    }
    if (atomic_load_explicit(&s->magic, memory_order_acquire) != AEGIS_SHM2_MAGIC || s->version != AEGIS_SHM2_VERSION ||
        s->size != sizeof(aegis_shm2_t)) {
        snprintf(err, errlen, "%s: bad magic/version/size", name);
        munmap(s, sizeof(*s));
        return NULL;
    }
    if (robot_id && s->robot_id && s->robot_id != robot_id) {
        snprintf(err, errlen, "%s: segment is for robot %u, not %u", name, s->robot_id, robot_id);
        munmap(s, sizeof(*s));
        return NULL;
    }
    if (robot_id && !s->robot_id) s->robot_id = robot_id;
    return s;
}

/* ---------- snapshot publish / read ---------- */
static inline void aegis_snap2_publish(aegis_shm2_t *s, const aegis_snap2_t *d) {
    const uint32_t cur = atomic_load_explicit(&s->snap_idx, memory_order_acquire) & 1u;
    const uint32_t w = cur ^ 1u;
    const uint64_t seq = atomic_fetch_add_explicit(&s->snap_seq, 1, memory_order_relaxed) + 1;
    aegis_snap_slot_t *sl = &s->slot[w];
    atomic_store_explicit(&sl->seq_begin, seq, memory_order_relaxed);
    atomic_thread_fence(memory_order_release);
    memcpy(&sl->data, d, sizeof(*d));
    atomic_thread_fence(memory_order_release);
    atomic_store_explicit(&sl->seq_end, seq, memory_order_release);
    atomic_store_explicit(&s->snap_idx, w, memory_order_release);
}

/* returns 1 on a consistent copy; 0 if nothing published yet or retries exhausted */
static inline int aegis_snap2_read(const aegis_shm2_t *s, aegis_snap2_t *out, int retries) {
    aegis_shm2_t *m = (aegis_shm2_t *)s;
    for (int i = 0; i < retries; ++i) {
        const uint32_t idx = atomic_load_explicit(&m->snap_idx, memory_order_acquire) & 1u;
        aegis_snap_slot_t *sl = &m->slot[idx];
        const uint64_t e = atomic_load_explicit(&sl->seq_end, memory_order_acquire);
        if (e == 0) return 0;
        memcpy(out, &sl->data, sizeof(*out));
        atomic_thread_fence(memory_order_acquire);
        const uint64_t b = atomic_load_explicit(&sl->seq_begin, memory_order_relaxed);
        if (b == e) return 1;
    }
    return 0;
}

/* ---------- events ---------- */
static inline void aegis_ev2_push(aegis_shm2_t *s, int slot, uint32_t level, uint32_t code, const char *text) {
    aegis_ring2_t *r = &s->ring[slot & 1];
    const uint64_t h = atomic_load_explicit(&r->head, memory_order_relaxed);
    aegis_ev2_t *e = &r->e[h % AEGIS_RING2_N];
    atomic_store_explicit(&e->seq, 0, memory_order_relaxed);
    atomic_thread_fence(memory_order_release);
    e->t_ns = aegis_now_ns();
    e->level = level;
    e->code = code;
    e->pid = (int32_t)getpid();
    snprintf(e->text, sizeof(e->text), "%s", text);
    atomic_store_explicit(&e->seq, h + 1, memory_order_release);
    atomic_store_explicit(&r->head, h + 1, memory_order_release);
}

/* read event number k (1-based) from a ring; 1 = ok, 0 = overwritten / not yet written */
static inline int aegis_ev2_get(const aegis_shm2_t *s, int slot, uint64_t k, aegis_ev2_t *out) {
    aegis_ring2_t *r = (aegis_ring2_t *)&s->ring[slot & 1];
    aegis_ev2_t *e = &r->e[(k - 1) % AEGIS_RING2_N];
    if (atomic_load_explicit(&e->seq, memory_order_acquire) != k) return 0;
    out->t_ns = e->t_ns;
    out->level = e->level;
    out->code = e->code;
    out->pid = e->pid;
    memcpy(out->text, e->text, sizeof(out->text));
    out->text[sizeof(out->text) - 1] = 0;
    atomic_thread_fence(memory_order_acquire);
    return atomic_load_explicit(&e->seq, memory_order_relaxed) == k;
}

static inline double aegis_shm2_payload(const aegis_shm2_t *s) {
    uint64_t b = atomic_load(&((aegis_shm2_t *)s)->payload_bits);
    double d;
    memcpy(&d, &b, sizeof(d));
    return (d >= 0.0 && d <= 2.0) ? d : 0.0;
}

#endif /* AEGIS_SHM2_H */
