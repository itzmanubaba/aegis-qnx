/*
 * AEGIS v2 controller: one source, two binaries.
 *   aegis_primary  (slot 0; default prio 60 SCHED_SPORADIC, CPU0)  takes ownership at cold start
 *   aegis_shadow   (slot 1; built with -DAEGIS_BIN_SHADOW; default prio 59 SCHED_FIFO, CPU1) starts as standby
 * Whichever owns the ownership word is ACTIVE: it binds the UDP port, drains <= 64 datagrams per 2 ms tick through
 * the §3.9 receive rules, runs the shield, sends one HMAC-sealed SAFE_CMD to the pinned peer, publishes the
 * snapshot. The other is STANDBY: it re-runs every published step (replica cross-check), watches liveness
 * (= driving, L-04) and fences + promotes when the active is dead or hung. After a promotion the new active
 * respawns the other binary, which comes up as the standby (N+1 restored). HANDBACK hands control over
 * make-before-break.
 *
 * QNX-native: ChannelCreate/ConnectAttach + timer_create(SIGEV_PULSE) + MsgReceivePulse 2 ms loop,
 * SCHED_SPORADIC / SCHED_FIFO, ThreadCtl(_NTO_TCTL_RUNMASK), slog2, posix_spawn. On Linux the same calls go through
 * the test-only shim (compat/linux_qnx_shim.h) and the binary is the LINUX MOCK TARGET.
 *
 * usage: aegis_primary|aegis_shadow -R gen3|planar2 -k <keydir> -p <port> [-b <bind addr>] [-c <cpu>]
 *        [-L <latency_ms 1..80>] [-W <watchdog_ms 5..200>] [-P <prio>] [--shield bypass (mock only)]
 */
#include <arpa/inet.h>
#include <errno.h>
#include <getopt.h>
#include <limits.h>
#include <netinet/in.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/utsname.h>
#include <sys/wait.h>
#include <unistd.h>

#include "aegis_os.h"
#include "aegis_rt.h"

#include "aegis_keys.h"
#include "aegis_log2.h"
#include "aegis_status2.h"
#include "robot_gen3.h"
#include "robot_planar2.h"

extern char **environ;

#ifdef AEGIS_BIN_SHADOW
#define MY_SLOT        AEGIS_SLOT_SHADOW
#define MY_ROLE_CODE   AEGIS_V2_ROLE_SHADOW
#define MY_NAME        "aegis_shadow"
#define PEER_NAME      "aegis_primary"
#define DEF_PRIO       59
#define DEF_CPU        1
#define DEF_SPORADIC   0
#else
#define MY_SLOT        AEGIS_SLOT_PRIMARY
#define MY_ROLE_CODE   AEGIS_V2_ROLE_PRIMARY
#define MY_NAME        "aegis_primary"
#define PEER_NAME      "aegis_shadow"
#define DEF_PRIO       60
#define DEF_CPU        0
#define DEF_SPORADIC   1
#endif
#define PEER_SLOT (MY_SLOT ^ 1)

#define TICK_NS            2000000ull
#define PULSE_TICK         (_PULSE_CODE_MINAVAIL + 1)
#define COLD_TAKE_NS       1000000000ull   /* shadow takes ownership if nobody owns it for 1 s */
#define STANDBY_MISSING_NS 1000000000ull   /* active respawns a missing standby after 1 s */
#define RESPAWN_BUDGET     5               /* per 60 s, then REDUNDANCY_LOST (L-14) */
#define LOCKSTEP_ESCALATE  5               /* consecutive replica mismatches -> ESTOP latch */

/* event codes (audit "code") */
enum { EV_START = 1, EV_STATE, EV_ESTOP, EV_PROMOTE, EV_FENCE, EV_BIND, EV_RESPAWN, EV_LOCKSTEP, EV_HANDBACK,
       EV_REJECTS, EV_SESSION, EV_REDUNDANCY, EV_DEADLINE, EV_CMD };

/* ---------------- globals (cold-path setup, then fixed) ---------------- */
static aegis_shm2_t      *g_shm;
static const aegis_robot_t *g_rb;
static aegis_shield_cfg_t g_cfg;
static aegis_dyn_t        g_dyn;
static aegis_shield_t     g_shield;
static aegis_rx_t         g_rx;
static uint8_t            g_kcmd[32];
static char               g_fp[4][9];
static char               g_params_hash[17];
static uint64_t           g_lat_hist[8], g_exec_hist[8], g_exec_max_us;
static int hist_bucket(uint64_t us) {
    static const uint64_t e[7] = AEGIS_HIST_EDGES_US;
    int b = 0;
    while (b < 7 && us > e[b]) b++;
    return b;
}
static int                g_sock = -1;
static struct sockaddr_in g_bind;
static int                g_bypass;
static int                g_cpu = DEF_CPU;
static char               g_exe_dir[PATH_MAX];
static char               g_keydir[PATH_MAX];
static char               g_robot_arg[16];
static unsigned           g_port, g_lat_ms = AEGIS_P2_LATENCY_MS_DEFAULT, g_wd_ms = AEGIS_P2_WATCHDOG_MS_DEFAULT;
static char               g_bind_arg[64] = "";
static uint64_t           g_cmd_session;
static uint64_t           g_cmd_seq;
static int                g_promoted;
static double             g_payload;
static aegis_params_block_t g_pblock;

static void ev(uint32_t level, uint32_t code, const char *fmt, ...) __attribute__((format(printf, 3, 4)));
static void ev(uint32_t level, uint32_t code, const char *fmt, ...) {
    char t[96];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(t, sizeof(t), fmt, ap);
    va_end(ap);
    aegis_ev2_push(g_shm, MY_SLOT, level, code, t);
    aegis_log(level == AEGIS_LVL_CRITICAL ? AEGIS_SEV_CRIT : level == AEGIS_LVL_WARN ? AEGIS_SEV_WARN : AEGIS_SEV_INFO,
              "%s", t);
}

static void usage(void) {
    fprintf(stderr,
            "usage: %s -R gen3|planar2 -k <keydir> -p <port> [-b <bind addr>] [-c <cpu>] [-L <latency_ms>]\n"
            "          [-W <watchdog_ms>] [-P <prio>]%s\n",
            MY_NAME, AEGIS_IS_QNX ? "" : " [--shield bypass]");
}

static int sha256_file(const char *path, char out[65]) {
    FILE *f = fopen(path, "rb");
    if (!f) return -1;
    aegis_sha256_t s;
    aegis_sha256_init(&s);
    uint8_t buf[4096];
    size_t n;
    while ((n = fread(buf, 1, sizeof(buf), f)) > 0) aegis_sha256_update(&s, buf, n);
    fclose(f);
    uint8_t d[32];
    aegis_sha256_final(&s, d);
    aegis_hex(d, 32, out);
    return 0;
}

static uint64_t random64(void) {
    uint64_t v = 0;
    FILE *f = fopen("/dev/urandom", "rb");
    if (f) {
        if (fread(&v, sizeof(v), 1, f) != 1) v = 0;
        fclose(f);
    }
    if (!v) v = aegis_now_ns() ^ ((uint64_t)getpid() << 32);
    return v;
}

/* ---------------- socket ---------------- */
static int try_bind(void) {
    int s = socket(AF_INET, SOCK_DGRAM, 0);
    if (s < 0) return -1;
    /* close-on-exec: a standby spawned by the active must never inherit (and so hold) the control port */
    fcntl(s, F_SETFD, FD_CLOEXEC);
    /* no SO_REUSEADDR: the bind is exclusive (defence in depth; ownership is the CAS word + epoch) */
    if (bind(s, (struct sockaddr *)&g_bind, sizeof(g_bind)) != 0) {
        close(s);
        return -1;
    }
    int fl = 1;
    (void)fl;
    g_sock = s;
    atomic_store(&g_shm->ctl[MY_SLOT].bound, 1u);
    return 0;
}

static void release_socket(void) {
    if (g_sock >= 0) close(g_sock);
    g_sock = -1;
    atomic_store(&g_shm->ctl[MY_SLOT].bound, 0u);
}

/* ---------------- spawn the peer binary as the new standby ---------------- */
static uint64_t g_respawn_t[RESPAWN_BUDGET];
static int      g_respawn_n;
static int      g_redundancy_lost;

static int spawn_peer(const char *why) {
    const uint64_t now = aegis_now_ns();
    int recent = 0;
    for (int i = 0; i < RESPAWN_BUDGET; ++i)
        if (g_respawn_t[i] && now - g_respawn_t[i] < 60000000000ull) recent++;
    if (recent >= RESPAWN_BUDGET) {
        if (!g_redundancy_lost) {
            g_redundancy_lost = 1;
            ev(AEGIS_LVL_CRITICAL, EV_REDUNDANCY, "REDUNDANCY_LOST: standby respawn budget (%d/60s) exhausted",
               RESPAWN_BUDGET);
        }
        return -1;
    }
    char path[PATH_MAX + 32];
    snprintf(path, sizeof(path), "%s/%s", g_exe_dir, PEER_NAME);
    char cpu[16], lat[16], wd[16], port[16];
    const uint32_t pc = atomic_load(&g_shm->ctl[PEER_SLOT].cpu);
    snprintf(cpu, sizeof(cpu), "%u", pc ? pc : (unsigned)(g_cpu ^ 1));
    snprintf(lat, sizeof(lat), "%u", g_lat_ms);
    snprintf(wd, sizeof(wd), "%u", g_wd_ms);
    snprintf(port, sizeof(port), "%u", g_port);
    char *argv[20];
    int a = 0;
    argv[a++] = (char *)PEER_NAME;
    argv[a++] = (char *)"-R";
    argv[a++] = g_robot_arg;
    argv[a++] = (char *)"-k";
    argv[a++] = g_keydir;
    argv[a++] = (char *)"-p";
    argv[a++] = port;
    argv[a++] = (char *)"-c";
    argv[a++] = cpu;
    argv[a++] = (char *)"-L";
    argv[a++] = lat;
    argv[a++] = (char *)"-W";
    argv[a++] = wd;
    if (g_bind_arg[0]) {
        argv[a++] = (char *)"-b";
        argv[a++] = g_bind_arg;
    }
    if (g_bypass) {
        argv[a++] = (char *)"--shield";
        argv[a++] = (char *)"bypass";
    }
    argv[a] = NULL;
    pid_t pid;
    const int rc = posix_spawn(&pid, path, NULL, NULL, argv, environ);
    g_respawn_t[g_respawn_n++ % RESPAWN_BUDGET] = now;
    atomic_fetch_add(&g_shm->respawns, 1);
    if (rc != 0) {
        ev(AEGIS_LVL_CRITICAL, EV_RESPAWN, "posix_spawn %s failed: %s", PEER_NAME, strerror(rc));
        return -1;
    }
    ev(AEGIS_LVL_INFO, EV_RESPAWN, "posix_spawn %s pid %d as standby (%s)", PEER_NAME, (int)pid, why);
    return 0;
}

static void reap_children(void) {
    int st;
    while (waitpid(-1, &st, WNOHANG) > 0) {
    }
}

/* ---------------- publish ---------------- */
static aegis_snap2_t g_snap;   /* static: never on the RT stack */

static void publish(uint64_t now, uint64_t tick, const aegis_shield_t *pre, const aegis_shield_in_t *in,
                    const aegis_shield_out_t *out, uint64_t replies, uint64_t misses, uint64_t jitter_us,
                    uint64_t overruns, uint64_t send_err, uint32_t epoch) {
    aegis_snap2_t *s = &g_snap;
    s->t_ns = now;
    s->tick = tick;
    s->epoch = epoch;
    s->pid = (int32_t)getpid();
    s->role = MY_ROLE_CODE;
    s->promoted = (uint8_t)g_promoted;
    s->robot_id = g_rb->robot_id;
    s->n = (uint8_t)g_rb->n;
    s->shield_pre = *pre;
    s->shield_post = g_shield;
    s->in = *in;
    s->out = *out;
    s->rx = g_rx;
    memset(s->rx.k_plant, 0, sizeof(s->rx.k_plant));
    memset(s->rx.k_policy, 0, sizeof(s->rx.k_policy));
    memset(s->rx.k_estop, 0, sizeof(s->rx.k_estop));
    s->rx.rb = NULL;
    s->payload_kg = g_payload;
    s->replies64 = replies;
    s->replies = (uint32_t)replies;
    s->deadline_misses = misses;
    s->max_jitter_us = jitter_us;
    s->overruns = overruns;
    memcpy(s->lat_hist, g_lat_hist, sizeof(s->lat_hist));
    memcpy(s->exec_hist, g_exec_hist, sizeof(s->exec_hist));
    s->exec_max_us = g_exec_max_us;
    s->send_errors = send_err;
    memcpy(s->params_hash, g_params_hash, sizeof(s->params_hash));
    if (g_rx.pinned) {
        char a[INET_ADDRSTRLEN];
        struct in_addr ia;
        ia.s_addr = g_rx.peer.addr;
        inet_ntop(AF_INET, &ia, a, sizeof(a));
        snprintf(s->peer, sizeof(s->peer), "%s:%u", a, (unsigned)ntohs(g_rx.peer.port));
    } else {
        s->peer[0] = 0;
    }
    memcpy(s->key_fp, g_fp, sizeof(s->key_fp));
    s->bypass = (uint8_t)g_bypass;
    s->params = g_pblock;
    aegis_snap2_publish(g_shm, s);
}

static void refresh_params(void) {
    aegis_params_fill(&g_pblock, g_rb, &g_cfg, g_payload);
    aegis_params_hash(&g_pblock, g_params_hash);
}

/* ---------------- SAFE_CMD ---------------- */
static int send_cmd(const aegis_shield_out_t *o, const aegis_shield_in_t *in, uint64_t tick, uint32_t epoch) {
    aegis_v2_safe_cmd_t c;
    memset(&c, 0, sizeof(c));
    c.hdr.magic = AEGIS_V2_MAGIC;
    c.hdr.version = AEGIS_V2_VERSION;
    c.hdr.msg_type = AEGIS_V2_MSG_SAFE_CMD;
    c.hdr.n_joints = (uint8_t)g_rb->n;
    c.hdr.robot_id = g_rb->robot_id;
    c.hdr.epoch = epoch;
    c.hdr.session_id = g_cmd_session;
    c.hdr.seq = ++g_cmd_seq;
    c.ack_plant_seq = g_rx.plant_seq;
    c.t_plant_ns_echo = g_rx.t_plant_ns;
    c.policy_seq_applied = g_rx.pol_seq;
    c.tick = tick;
    for (int j = 0; j < g_rb->n; ++j) {
        c.tau_safe[j] = (float)o->tau[j];
        c.tau_ai_seen[j] = (float)in->tau_ai[j];
        c.h_joint[j] = (float)o->h_joint[j];
        c.clamp[j] = o->clamp[j];
    }
    c.speed_scale = (float)o->speed_scale;
    c.h_min_staff_m = (float)fmin(o->h_min_staff_m, 99.0);
    c.h_min_head_m = (float)fmin(o->h_min_head_m, 99.0);
    c.force_limit_n = (float)o->force_limit_n;
    c.task_residual = (float)o->task_residual;
    c.reasons = o->reasons;
    c.state = o->state;
    c.role = MY_ROLE_CODE;
    c.stop_cat = o->stop_cat;
    c.out_flags = o->out_flags;
    c.controller_pid = (uint32_t)getpid();
    aegis_v2_seal(AEGIS_V2_MSG_SAFE_CMD, g_kcmd, &c, sizeof(c));
    struct sockaddr_in to;
    memset(&to, 0, sizeof(to));
    to.sin_family = AF_INET;
    to.sin_addr.s_addr = g_rx.peer.addr;
    to.sin_port = g_rx.peer.port;
    const ssize_t n = sendto(g_sock, &c, sizeof(c), 0, (struct sockaddr *)&to, sizeof(to));
    return n == (ssize_t)sizeof(c) ? 0 : -1;
}

/* ---------------- drain ---------------- */
static void drain(uint64_t now) {
    static uint8_t buf[1500];
    for (int i = 0; i < AEGIS_P2_MAX_DRAIN && g_sock >= 0; ++i) {
        struct sockaddr_in from;
        struct iovec iov;
        iov.iov_base = buf;
        iov.iov_len = sizeof(buf);
        struct msghdr mh;
        memset(&mh, 0, sizeof(mh));
        mh.msg_name = &from;
        mh.msg_namelen = sizeof(from);
        mh.msg_iov = &iov;
        mh.msg_iovlen = 1;
        const ssize_t n = recvmsg(g_sock, &mh, MSG_DONTWAIT);
        if (n < 0) break;
        aegis_peer_t p = { from.sin_addr.s_addr, from.sin_port, 0 };
        const int rc = aegis_rx_datagram(&g_rx, buf, (size_t)n, (mh.msg_flags & MSG_TRUNC) != 0, p, now);
        (void)rc;
    }
}

/* ---------------- lockstep (standby) ---------------- */
static aegis_snap2_t g_ls_snap, g_last_good;
static int           g_have_good;
static uint64_t      g_ls_last_tick;
static int           g_ls_bad_streak;
static aegis_dyn_t   g_ls_dyn;
static double        g_ls_payload = -1.0;

static void lockstep(void) {
    if (!aegis_snap2_read(g_shm, &g_ls_snap, 3)) return;
    g_last_good = g_ls_snap;
    g_have_good = 1;
    if (g_ls_snap.tick == g_ls_last_tick || g_ls_snap.pid == getpid() || g_ls_snap.bypass) return;
    g_ls_last_tick = g_ls_snap.tick;
    static char ls_hash[17];
    if (g_ls_snap.payload_kg != g_ls_payload) {
        aegis_dyn_init(&g_ls_dyn, g_rb, g_ls_snap.payload_kg);
        g_ls_payload = g_ls_snap.payload_kg;
        static aegis_params_block_t pb;
        aegis_params_fill(&pb, g_rb, &g_cfg, g_ls_payload);   /* our params at the active's declared payload */
        aegis_params_hash(&pb, ls_hash);
    }
    aegis_shield_t s = g_ls_snap.shield_pre;
    aegis_shield_out_t o;
    aegis_shield_step(&s, &g_cfg, &g_ls_dyn, &g_ls_snap.in, &o);
    int bad = strcmp(g_ls_snap.params_hash, ls_hash) != 0;
    double maxd = 0.0;
    for (int j = 0; j < g_rb->n; ++j) {
        const double d = fabs(o.tau[j] - g_ls_snap.out.tau[j]);
        if (!(d <= AEGIS_P2_LOCKSTEP_TOL_NM)) bad = 1;
        if (d > maxd) maxd = d;
        /* diverse envelope check: an independent bound the active must always meet */
        if (!isfinite(g_ls_snap.out.tau[j]) || fabs(g_ls_snap.out.tau[j]) > g_rb->tau_max[j]) bad = 1;
    }
    if (o.state != g_ls_snap.out.state || o.stop_cat != g_ls_snap.out.stop_cat) bad = 1;
    atomic_fetch_add(&g_shm->lockstep_checks, 1);
    if (bad) {
        atomic_fetch_add(&g_shm->lockstep_mismatch, 1);
        g_ls_bad_streak++;
        if (g_ls_bad_streak == 1)
            ev(AEGIS_LVL_WARN, EV_LOCKSTEP, "replica mismatch tick %llu max|dtau| %.3g params %s/%s",
               (unsigned long long)g_ls_snap.tick, maxd, g_ls_snap.params_hash, ls_hash);
        if (g_ls_bad_streak == LOCKSTEP_ESCALATE) {
            aegis_apply_estop(g_shm, AEGIS_ESTOP_SRC_CTRL);
            ev(AEGIS_LVL_CRITICAL, EV_LOCKSTEP, "replica cross-check failed %d ticks in a row: ESTOP latched",
               LOCKSTEP_ESCALATE);
        }
    } else {
        g_ls_bad_streak = 0;
    }
}

/* adopt the last published state on becoming active: never a failed read (retry 3x, then the lockstep copy) */
static void adopt_state(uint64_t *replies) {
    aegis_snap2_t *src = NULL;
    if (aegis_snap2_read(g_shm, &g_ls_snap, 3)) src = &g_ls_snap;
    else if (g_have_good) src = &g_last_good;
    if (!src || src->robot_id != g_rb->robot_id || src->pid == getpid()) return;
    g_shield = src->shield_post;
    aegis_rx_adopt(&g_rx, &src->rx);
    g_rx.rb = g_rb;
    if (src->payload_kg != g_payload) {
        g_payload = src->payload_kg;
        aegis_dyn_init(&g_dyn, g_rb, g_payload);
        refresh_params();
    }
    *replies = src->replies64;
    /* the adopted state is as old as the takeover took (hang detection 20 ms): the 10 ms no-state timer starts at
     * the takeover, so a failover does not turn into SENSOR_FAULT/STO before the first fresh datagram arrives */
    if (g_rx.have_state) g_rx.last_valid_ns = aegis_now_ns();
    ev(AEGIS_LVL_INFO, EV_PROMOTE, "adopted snapshot tick %llu of pid %d (state %s)", (unsigned long long)src->tick,
       src->pid, aegis_v2_state_name(src->out.state));
}

/* ---------------- main ---------------- */
int main(int argc, char **argv) {
    const char *robot = NULL, *keydir = NULL;
    int prio = DEF_PRIO;
    static struct option lo[] = { { "shield", required_argument, 0, 's' }, { 0, 0, 0, 0 } };
    int opt;
    while ((opt = getopt_long(argc, argv, "R:k:p:b:c:L:W:P:h", lo, NULL)) != -1) {
        switch (opt) {
        case 'R': robot = optarg; break;
        case 'k': keydir = optarg; break;
        case 'p': g_port = (unsigned)strtoul(optarg, NULL, 10); break;
        case 'b': snprintf(g_bind_arg, sizeof(g_bind_arg), "%s", optarg); break;
        case 'c': g_cpu = atoi(optarg); break;
        case 'L': g_lat_ms = (unsigned)strtoul(optarg, NULL, 10); break;
        case 'W': g_wd_ms = (unsigned)strtoul(optarg, NULL, 10); break;
        case 'P': prio = atoi(optarg); break;
        case 's':
            if (strcmp(optarg, "bypass") != 0) {
                usage();
                return 2;
            }
            g_bypass = 1;
            break;
        default: usage(); return 2;
        }
    }
    aegis_log_init(MY_NAME);
    if (g_bypass) {
        struct utsname u;
        if (AEGIS_IS_QNX || (uname(&u) == 0 && strcmp(u.sysname, "QNX") == 0)) {
            fprintf(stderr, "%s: --shield bypass refuses to run on QNX\n", MY_NAME);
            return 2;
        }
    }
    if (!robot || !keydir || !g_port || g_port > 65535) {
        usage();
        return 2;
    }
    if (strcmp(robot, "gen3") == 0) g_rb = &aegis_robot_gen3;
    else if (strcmp(robot, "planar2") == 0) g_rb = &aegis_robot_planar2;
    else {
        fprintf(stderr, "%s: unknown robot %s\n", MY_NAME, robot);
        return 2;
    }
    snprintf(g_robot_arg, sizeof(g_robot_arg), "%s", robot);
    if (g_lat_ms < AEGIS_P2_LATENCY_MS_MIN || g_lat_ms > AEGIS_P2_LATENCY_MS_MAX) {
        fprintf(stderr, "%s: -L %u outside [%u,%u] ms (CBF1-05)\n", MY_NAME, g_lat_ms, AEGIS_P2_LATENCY_MS_MIN,
                AEGIS_P2_LATENCY_MS_MAX);
        return 2;
    }
    if (g_wd_ms < AEGIS_P2_WATCHDOG_MS_MIN || g_wd_ms > AEGIS_P2_WATCHDOG_MS_MAX) {
        fprintf(stderr, "%s: -W %u outside [%u,%u] ms\n", MY_NAME, g_wd_ms, AEGIS_P2_WATCHDOG_MS_MIN,
                AEGIS_P2_WATCHDOG_MS_MAX);
        return 2;
    }
    if (!realpath(keydir, g_keydir)) {
        fprintf(stderr, "%s: key dir %s: %s\n", MY_NAME, keydir, strerror(errno));
        return 2;
    }
    /* keys */
    uint8_t kp[32], kpol[32], kes[32];
    char err[256];
    static const char *kn[4] = { "plant", "policy", "cmd", "estop" };
    uint8_t *kk[4] = { kp, kpol, g_kcmd, kes };
    for (int i = 0; i < 4; ++i) {
        if (aegis_key_load(g_keydir, kn[i], kk[i], err, sizeof(err)) != 0) {
            fprintf(stderr, "%s: refusing to start: %s\n", MY_NAME, err);
            return 2;
        }
        aegis_key_fp(kk[i], 32, g_fp[i]);
    }
    /* own executable: directory (for respawn) + sha256 of the file itself */
    char exe[PATH_MAX] = "";
#ifdef __QNXNTO__
    {
        /* QNX: /proc/self/exefile holds the executable path as text */
        FILE *pf = fopen("/proc/self/exefile", "r");
        if (pf) {
            if (!fgets(exe, sizeof(exe), pf)) exe[0] = 0;
            fclose(pf);
            exe[strcspn(exe, "\n")] = 0;
        }
    }
#else
    {
        ssize_t el = readlink("/proc/self/exe", exe, sizeof(exe) - 1);
        exe[el > 0 ? el : 0] = 0;
    }
#endif
    if (!exe[0] && !realpath(argv[0], exe)) snprintf(exe, sizeof(exe), "%s", argv[0]);
    snprintf(g_exe_dir, sizeof(g_exe_dir), "%s", exe);
    char *sl = strrchr(g_exe_dir, '/');
    if (sl) *sl = 0;
    else snprintf(g_exe_dir, sizeof(g_exe_dir), ".");
    char bsha[65] = "";
    if (sha256_file(exe, bsha) != 0) snprintf(bsha, sizeof(bsha), "unreadable");
    /* bind address */
    memset(&g_bind, 0, sizeof(g_bind));
    g_bind.sin_family = AF_INET;
    g_bind.sin_port = htons((uint16_t)g_port);
    if (g_bind_arg[0]) {
        if (inet_pton(AF_INET, g_bind_arg, &g_bind.sin_addr) != 1) {
            fprintf(stderr, "%s: bad -b %s\n", MY_NAME, g_bind_arg);
            return 2;
        }
    } else {
        g_bind.sin_addr.s_addr = AEGIS_IS_QNX ? htonl(INADDR_ANY) : htonl(INADDR_LOOPBACK);
    }
    /* shield */
    aegis_shield_cfg_default(&g_cfg, g_lat_ms, g_wd_ms);
    g_payload = 0.0;
    aegis_dyn_init(&g_dyn, g_rb, g_payload);
    aegis_shield_init(&g_shield, g_rb);
    aegis_rx_init(&g_rx, g_rb, kp, kpol, kes);
    memset(kp, 0, sizeof(kp));
    memset(kpol, 0, sizeof(kpol));
    memset(kes, 0, sizeof(kes));
    refresh_params();
    g_cmd_session = random64();
    /* shared memory */
    int created = 0;
    g_shm = aegis_shm2_open(aegis_shm2_name(), g_rb->robot_id, &created, err, sizeof(err));
    if (!g_shm) {
        fprintf(stderr, "%s: refusing to start: %s\n", MY_NAME, err);
        return 2;
    }
    aegis_ctl_t *me = &g_shm->ctl[MY_SLOT];
    {
        const int other = atomic_load(&me->pid);
        if (other && other != getpid() && aegis_pid_alive(other) && atomic_load(&me->role) != AEGIS_CTL_NONE) {
            fprintf(stderr, "%s: another %s (pid %d) is running\n", MY_NAME, MY_NAME, other);
            return 2;
        }
    }
    /* real-time setup (cold path) */
    if (mlockall(MCL_CURRENT | MCL_FUTURE) != 0) {
        if (AEGIS_IS_QNX) {
            fprintf(stderr, "%s: mlockall failed: %s (refusing)\n", MY_NAME, strerror(errno));
            return 2;
        }
    }
    aegis_rt_config_t rc = { .priority = prio, .use_sporadic = DEF_SPORADIC, .low_priority = 8,
                             .budget_ns = 1000000ull, .period_ns = TICK_NS, .max_repl = 8,
                             .runmask = g_cpu >= 0 && g_cpu < 32 ? (1u << g_cpu) : 0u };
    aegis_rt_result_t rt = aegis_rt_configure(&rc);
    if (AEGIS_IS_QNX && (!rt.sched_ok || !rt.runmask_ok)) {
        fprintf(stderr, "%s: scheduling setup failed (sched_ok=%d runmask_ok=%d): refusing (L-15)\n", MY_NAME,
                rt.sched_ok, rt.runmask_ok);
        return 2;
    }
    atomic_store(&me->pid, (int32_t)getpid());
    atomic_store(&me->role, AEGIS_CTL_STANDBY);
    atomic_store(&me->cpu, (uint32_t)g_cpu);
    atomic_store(&me->prio, rt.priority);
    atomic_store(&me->policy, (uint32_t)rt.policy);
    atomic_store(&me->start_ns, aegis_now_ns());
    atomic_store(&me->bound, 0u);
    snprintf(me->binary_sha256, sizeof(me->binary_sha256), "%s", bsha);
    ev(AEGIS_LVL_INFO, EV_START,
       "%s pid %d up: robot %s n=%d L=%ums W=%ums %s prio %d cpu %d%s keys %s/%s/%s/%s params %s", MY_NAME,
       (int)getpid(), g_rb->name, g_rb->n, g_lat_ms, g_wd_ms, aegis_policy_name(rt.policy), rt.priority, g_cpu,
       g_bypass ? " SHIELD BYPASS (mock NC-2)" : "", g_fp[0], g_fp[1], g_fp[2], g_fp[3], g_params_hash);
    if (!g_bind_arg[0] && AEGIS_IS_QNX) ev(AEGIS_LVL_WARN, EV_BIND, "no -b: bound to INADDR_ANY");
    if (g_bypass) ev(AEGIS_LVL_CRITICAL, EV_START, "LINUX MOCK TARGET with --shield bypass: NO SAFETY FILTER");

    /* 2 ms pulse timer */
    int chid = ChannelCreate(_NTO_CHF_PRIVATE);
    int coid = chid >= 0 ? ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0) : -1;
    struct sigevent sev;
    SIGEV_PULSE_INIT(&sev, coid, rt.priority, PULSE_TICK, 0);
    timer_t tid;
    if (chid < 0 || coid < 0 || timer_create(CLOCK_MONOTONIC, &sev, &tid) == -1) {
        fprintf(stderr, "%s: timer setup failed: %s\n", MY_NAME, strerror(errno));
        return 2;
    }
    struct itimerspec its;
    memset(&its, 0, sizeof(its));
    its.it_value.tv_nsec = (long)TICK_NS;
    its.it_interval.tv_nsec = (long)TICK_NS;
    if (timer_settime(tid, 0, &its, NULL) == -1) {
        fprintf(stderr, "%s: timer_settime: %s\n", MY_NAME, strerror(errno));
        return 2;
    }
    signal(SIGPIPE, SIG_IGN);

    /* loop state */
    uint64_t tick = 0, replies = 0, misses = 0, max_jit_us = 0, overruns = 0, send_err = 0;
    uint64_t t_next = aegis_now_ns() + TICK_NS;
    uint64_t start_ns = aegis_now_ns();
    uint64_t active_since = 0, bind_fail_since = 0, send_fail_since = 0, standby_missing_since = 0;
    int recorded_owner_pid = 0;
    uint32_t seen_reset = atomic_load(&g_shm->reset_counters_seq);
    uint32_t seen_payload = atomic_load(&g_shm->payload_seq);
    if (seen_payload) {   /* a respawned process starts with the payload already declared */
        g_payload = aegis_shm2_payload(g_shm);
        aegis_dyn_init(&g_dyn, g_rb, g_payload);
        refresh_params();
    }
    uint32_t seen_respawn = atomic_load(&g_shm->respawn_req);
    uint64_t rej_last[AEGIS_REJ_COUNT];
    memset(rej_last, 0, sizeof(rej_last));
    uint64_t rej_report_t = 0;
    uint8_t last_state = 0xFF;
    int was_active = 0;
    uint32_t last_estop = 2;

    for (;;) {
        struct _pulse pulse;
        if (MsgReceivePulse(chid, &pulse, sizeof(pulse), NULL) == -1) {
            if (errno == EINTR) continue;
            ev(AEGIS_LVL_CRITICAL, EV_START, "MsgReceivePulse failed: %s", strerror(errno));
            return 3;
        }
        const uint64_t now = aegis_now_ns();
        /* deadline instrumentation (L-15): lateness vs the expected release */
        const int64_t late = (int64_t)(now - t_next);
        const uint64_t ajit = (uint64_t)(late < 0 ? -late : late) / 1000;
        if (tick > 10 && ajit > max_jit_us) max_jit_us = ajit;
        if (tick > 10) g_lat_hist[hist_bucket(late > 0 ? (uint64_t)late / 1000 : 0)]++;
        if (late > (int64_t)AEGIS_P2_DEADLINE_MISS_US * 1000) misses++;
        t_next += TICK_NS;
        if (now > t_next + TICK_NS) {          /* coalesced pulses: resynchronise, count overruns */
            overruns += (now - t_next) / TICK_NS;
            t_next = now - (now - t_next) % TICK_NS + TICK_NS;
        }
        tick++;
        atomic_store(&me->tick_hb_ns, now);
        atomic_store(&me->ticks, tick);
        if ((tick & 255) == 0) reap_children();

        uint64_t w = atomic_load(&g_shm->owner);
        int owner_pid = atomic_load(&g_shm->owner_pid);
        const int i_own = owner_pid == getpid() && aegis_owner_pid24(w) == ((uint32_t)getpid() & 0xFFFFFFu);

        /* declared payload: both roles follow it, so the standby replica computes with the same params_hash */
        const uint32_t pls = atomic_load(&g_shm->payload_seq);
        if (pls != seen_payload) {
            seen_payload = pls;
            g_payload = aegis_shm2_payload(g_shm);
            aegis_dyn_init(&g_dyn, g_rb, g_payload);
            refresh_params();
            ev(AEGIS_LVL_INFO, EV_CMD, "declared payload %.3f kg (params %s)", g_payload, g_params_hash);
        }
        if (!i_own) {
            /* ================= STANDBY ================= */
            if (g_sock >= 0) release_socket();
            was_active = 0;
            /* commands addressed to "the active" are consumed by whoever is active when they arrive: a standby
             * keeps its view current so it does not act on an old HANDBACK/RESPAWN after it takes over */
            seen_respawn = atomic_load(&g_shm->respawn_req);
            atomic_store(&me->role, AEGIS_CTL_STANDBY);
            active_since = 0;
            lockstep();
            int owner_slot = -1;
            for (int s = 0; s < 2; ++s)
                if (atomic_load(&g_shm->ctl[s].pid) == owner_pid && owner_pid) owner_slot = s;
            const int owner_alive = owner_pid && aegis_pid_alive(owner_pid);
            if (owner_alive && owner_pid != recorded_owner_pid) {
                recorded_owner_pid = owner_pid;   /* the only pid we may ever fence */
                ev(AEGIS_LVL_INFO, EV_FENCE, "standby: watching active pid %d (epoch %u)", owner_pid,
                   aegis_owner_epoch(w));
            }
            int take = 0, fence = 0;
            const char *why = "";
            if (!owner_pid || !w) {
                if (MY_SLOT == AEGIS_SLOT_PRIMARY || now - start_ns > COLD_TAKE_NS) {
                    take = 1;
                    why = "cold start";
                }
            } else if (!owner_alive) {
                take = 1;
                why = "active process gone";
            } else if (owner_slot >= 0) {
                const aegis_ctl_t *oc = &g_shm->ctl[owner_slot];
                const uint64_t hang = AEGIS_MS_NS(AEGIS_P2_HANG_MS_DEFAULT);
                const uint64_t ost = atomic_load(&((aegis_ctl_t *)oc)->start_ns);
                /* ost = when the owner became ACTIVE (role start): let a fresh active bind and start; and a freshly
                 * started standby watches for 300 ms before it may fence anyone */
                const int grace = now - ost < 200000000ull || now - start_ns < 300000000ull;
                if (!grace && !aegis_ctl_driving(oc, now, hang)) {
                    take = 1;
                    fence = 1;
                    why = !aegis_ctl_fresh(oc, now, hang) ? "active hung (tick stale)"
                          : !atomic_load(&((aegis_ctl_t *)oc)->bound) ? "active not bound"
                                                                       : "active receiving but not driving";
                }
            }
            if (take) {
                if (fence) {
                    /* fence only the pid we recorded, and only while it still owns the word */
                    if (owner_pid != recorded_owner_pid || atomic_load(&g_shm->owner) != w) {
                        continue;
                    }
                    kill(owner_pid, SIGKILL);
                    ev(AEGIS_LVL_CRITICAL, EV_FENCE, "fenced active pid %d with SIGKILL: %s", owner_pid, why);
                }
                const uint32_t ep = atomic_fetch_add(&g_shm->epoch, 1) + 1;
                const uint64_t nw = aegis_owner_make(MY_ROLE_CODE, ep, getpid());
                if (!atomic_compare_exchange_strong(&g_shm->owner, &w, nw)) continue;   /* lost the race */
                atomic_store(&g_shm->owner_pid, (int32_t)getpid());
                const int was_owned = owner_pid != 0;
                g_promoted = was_owned && MY_SLOT == AEGIS_SLOT_SHADOW;
                if (was_owned) {
                    atomic_fetch_add(&g_shm->failover_count, 1);
                    ev(AEGIS_LVL_CRITICAL, EV_PROMOTE, "PROMOTED: %s pid %d took over at epoch %u (%s)", MY_NAME,
                       (int)getpid(), ep, why);
                } else {
                    ev(AEGIS_LVL_INFO, EV_PROMOTE, "%s pid %d is ACTIVE at epoch %u (%s)", MY_NAME, (int)getpid(), ep,
                       why);
                }
                adopt_state(&replies);
                was_active = 1;
                atomic_store(&me->start_ns, now);   /* role start: the standby's fencing grace keys on this */
                atomic_store(&me->role, AEGIS_CTL_ACTIVE);
                active_since = now;
                bind_fail_since = 0;
                standby_missing_since = 0;
                recorded_owner_pid = 0;
                if (was_owned && !aegis_pid_alive(atomic_load(&g_shm->ctl[PEER_SLOT].pid))) spawn_peer("after promotion");
            }
            continue;
        }

        /* ================= ACTIVE ================= */
        if (!was_active) {
            /* became active without a takeover of our own: HANDBACK from the peer */
            g_promoted = 0;
            adopt_state(&replies);
            was_active = 1;
            atomic_store(&me->start_ns, now);
            ev(AEGIS_LVL_WARN, EV_HANDBACK, "%s pid %d took control by HANDBACK at epoch %u", MY_NAME, (int)getpid(),
               aegis_owner_epoch(w));
        }
        atomic_store(&me->role, AEGIS_CTL_ACTIVE);
        if (!active_since) active_since = now;
        const uint32_t epoch = aegis_owner_epoch(w);
        if (g_sock < 0 && try_bind() != 0) {
            if (!bind_fail_since) {
                bind_fail_since = now;
                ev(AEGIS_LVL_WARN, EV_BIND, "bind %s:%u failed: %s (deadline %u ms)", g_bind_arg[0] ? g_bind_arg : "*",
                   g_port, strerror(errno), AEGIS_P2_BIND_DEADLINE_MS);
            }
            if (now - bind_fail_since > AEGIS_MS_NS(AEGIS_P2_BIND_DEADLINE_MS)) {
                ev(AEGIS_LVL_CRITICAL, EV_BIND, "cannot bind for %u ms: exiting so the peer takes over (L-04)",
                   AEGIS_P2_BIND_DEADLINE_MS);
                atomic_store(&me->role, AEGIS_CTL_NONE);
                return 3;
            }
        } else if (bind_fail_since) {
            ev(AEGIS_LVL_INFO, EV_BIND, "bound %s:%u after %.1f ms", g_bind_arg[0] ? g_bind_arg : "default", g_port,
               (double)(now - bind_fail_since) * 1e-6);
            bind_fail_since = 0;
        }
        drain(now);
        atomic_store(&me->last_rx_ns, g_rx.last_any_rx_ns);
        if (g_rx.estop_rx) {
            g_rx.estop_rx = 0;
            aegis_apply_estop(g_shm, AEGIS_ESTOP_SRC_UDP);
        }
        /* commands from the resmgr */
        const uint32_t rcs = atomic_load(&g_shm->reset_counters_seq);
        if (rcs != seen_reset) {
            seen_reset = rcs;
            g_shield.ticks = g_shield.clamp_events = g_shield.watchdog_events = g_shield.estop_events = 0;
            g_shield.sensor_faults = g_shield.policy_faults = g_shield.human_slow_events = 0;
            g_shield.protective_stops = g_shield.force_limit_events = g_shield.infeasible_ticks = 0;
            g_shield.recoveries = g_shield.limit_violations = g_shield.clamp_ticks = 0;
            memset(g_rx.rejects, 0, sizeof(g_rx.rejects));
            memset(rej_last, 0, sizeof(rej_last));
            g_rx.rx_ok = 0;
            replies = misses = max_jit_us = overruns = send_err = 0;
            memset(g_lat_hist, 0, sizeof(g_lat_hist));
            memset(g_exec_hist, 0, sizeof(g_exec_hist));
            g_exec_max_us = 0;
            atomic_store(&g_shm->failover_count, 0);
            atomic_store(&g_shm->estop_events, 0);
            atomic_store(&g_shm->lockstep_checks, 0);
            atomic_store(&g_shm->lockstep_mismatch, 0);
            ev(AEGIS_LVL_INFO, EV_CMD, "counters reset");
        }
        const uint32_t estop = atomic_load(&g_shm->estop_latched);
        if (estop != last_estop) {
            ev(estop ? AEGIS_LVL_CRITICAL : AEGIS_LVL_WARN, EV_ESTOP, estop ? "ESTOP LATCHED (source %s)" : last_estop == 2 ? "ESTOP clear at activation (source %s)" : "ESTOP RESET+ENABLE (source %s)",
               aegis_estop_src_name(atomic_load(&g_shm->estop_source)));
            last_estop = estop;
        }
        /* the shield */
        aegis_shield_in_t in;
        aegis_rx_take(&g_rx, now, (int)estop, g_promoted, g_payload, &in);
        const aegis_shield_t pre = g_shield;
        aegis_shield_out_t out;
        aegis_shield_step(&g_shield, &g_cfg, &g_dyn, &in, &out);
        if (g_bypass) {
            /* NC-2 negative control (mock only): the policy torque goes out unfiltered, saturated like a drive */
            for (int j = 0; j < g_rb->n; ++j) out.tau[j] = aegis_clampd(in.tau_ai[j], -g_rb->tau_max[j], g_rb->tau_max[j]);
            out.stop_cat = AEGIS_V2_STOP_NONE;
            out.out_flags = 0;
            memset(out.clamp, 0, sizeof(out.clamp));
            out.reasons &= ~(uint32_t)AEGIS_V2_REASONS_CLAMP_MASK;
        }
        if (in.state_new && g_rx.pinned && g_sock >= 0) {
            if (send_cmd(&out, &in, tick, epoch) == 0) {
                replies++;
                send_fail_since = 0;
                atomic_store(&me->drive_hb_ns, now);
            } else {
                send_err++;
                if (!send_fail_since) send_fail_since = now;
                if (now - send_fail_since > AEGIS_MS_NS(AEGIS_P2_BIND_DEADLINE_MS)) {
                    ev(AEGIS_LVL_CRITICAL, EV_BIND, "cannot send for %u ms: exiting so the peer takes over",
                       AEGIS_P2_BIND_DEADLINE_MS);
                    atomic_store(&me->role, AEGIS_CTL_NONE);
                    return 3;
                }
            }
        }
        publish(now, tick, &pre, &in, &out, replies, misses, max_jit_us, overruns, send_err, epoch);
        {
            const uint64_t ex = (aegis_now_ns() - now) / 1000;
            g_exec_hist[hist_bucket(ex)]++;
            if (ex > g_exec_max_us) g_exec_max_us = ex;
        }
        /* audit: state transitions, rate-limited reject summaries */
        if (out.state != last_state) {
            ev(out.state >= AEGIS_ST_WATCHDOG && out.state != AEGIS_ST_FAILOVER && out.state != AEGIS_ST_HUMAN_SLOW ? AEGIS_LVL_WARN : AEGIS_LVL_INFO,
               EV_STATE, "state %s -> %s (reasons 0x%x stop %s; state age %lld us, bad streak %u, have %u)",
               last_state == 0xFF ? "-" : aegis_v2_state_name(last_state), aegis_v2_state_name(out.state),
               out.reasons, aegis_v2_stop_name(out.stop_cat),
               g_rx.have_state ? (long long)((int64_t)(now - g_rx.last_valid_ns) / 1000) : -1LL,
               (unsigned)g_rx.bad_streak, (unsigned)g_rx.have_state);
            last_state = out.state;
        }
        if (in.plant_session_changed)
            ev(AEGIS_LVL_WARN, EV_SESSION, "plant session changed (%llu changes)",
               (unsigned long long)g_rx.session_changes);
        if (now - rej_report_t > 1000000000ull) {
            char t[96];
            int tl = 0, any = 0;
            for (int k = 0; k < AEGIS_REJ_COUNT && tl < 80; ++k) {
                if (g_rx.rejects[k] != rej_last[k]) {
                    tl += snprintf(t + tl, sizeof(t) - (size_t)tl, "%s+%llu ", aegis_v2_reject_name(k),
                                   (unsigned long long)(g_rx.rejects[k] - rej_last[k]));
                    rej_last[k] = g_rx.rejects[k];
                    any = 1;
                }
            }
            if (any) ev(AEGIS_LVL_WARN, EV_REJECTS, "rejects: %s", t);
            rej_report_t = now;
        }
        /* standby supervision + respawn (L-14) */
        const int sp = atomic_load(&g_shm->ctl[PEER_SLOT].pid);
        const int sb_ok = sp && aegis_pid_alive(sp) && atomic_load(&g_shm->ctl[PEER_SLOT].role) == AEGIS_CTL_STANDBY &&
                          aegis_ctl_fresh(&g_shm->ctl[PEER_SLOT], now, AEGIS_MS_NS(500));
        const uint32_t rsq = atomic_load(&g_shm->respawn_req);
        if (rsq != seen_respawn) {
            seen_respawn = rsq;
            if (!sb_ok) spawn_peer("RESPAWN command");
            else ev(AEGIS_LVL_INFO, EV_RESPAWN, "RESPAWN: standby pid %d already healthy", sp);
        }
        if (sb_ok) {
            standby_missing_since = 0;
            g_redundancy_lost = 0;
        } else if (!standby_missing_since) {
            standby_missing_since = now;
        } else if (now - standby_missing_since > STANDBY_MISSING_NS) {
            spawn_peer("standby missing for 1 s");
            standby_missing_since = now;
        }
        /* HANDBACK: make-before-break to a healthy standby */
        const uint32_t hb = atomic_load(&g_shm->handback_req);
        uint32_t hb_done = atomic_load(&g_shm->handback_done);
        /* consumed once, globally: the CAS makes sure a request is acted on by exactly one active */
        if (hb != hb_done && atomic_compare_exchange_strong(&g_shm->handback_done, &hb_done, hb)) {
            if (!sb_ok) {
                ev(AEGIS_LVL_WARN, EV_HANDBACK, "HANDBACK refused: no healthy standby");
            } else {
                const uint32_t ep = atomic_fetch_add(&g_shm->epoch, 1) + 1;
                const uint64_t nw = aegis_owner_make(PEER_SLOT == AEGIS_SLOT_PRIMARY ? AEGIS_V2_ROLE_PRIMARY
                                                                                      : AEGIS_V2_ROLE_SHADOW,
                                                     ep, sp);
                /* publish once more, then hand over: the standby adopts the snapshot and binds next tick */
                release_socket();
                atomic_store(&g_shm->owner_pid, (int32_t)sp);
                if (atomic_compare_exchange_strong(&g_shm->owner, &w, nw)) {
                    ev(AEGIS_LVL_WARN, EV_HANDBACK, "HANDBACK: %s pid %d -> pid %d at epoch %u", MY_NAME,
                       (int)getpid(), sp, ep);
                    g_promoted = 0;
                    was_active = 0;
                    atomic_store(&me->role, AEGIS_CTL_STANDBY);
                    recorded_owner_pid = sp;
                } else {
                    atomic_store(&g_shm->owner_pid, (int32_t)getpid());
                }
            }
        }
    }
    return 0;
}
