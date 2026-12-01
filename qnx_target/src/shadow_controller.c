/*
 * AEGIS-QNX Hot-Standby N+1 Shadow Controller (QNX OS 8.0).
 *
 * STANDBY (prio 59): 1 kHz timer pulse -> MsgReceivePulse(); seqlock-reads the
 *   primary's snapshot and re-evaluates the *same* CBF law (cbf_filter.h) on the
 *   same inputs ("lockstep" cross-check; mismatches must stay 0).
 * FAILOVER: primary heartbeat stale > 5 ms AND primary pid gone (slay -9) -- or
 *   stale > hang_ms (-T, default 50) while alive (hung: fenced with SIGKILL first) -> adopt the last
 *   snapshot, bind UDP :5555 and run the full CBF control step with identical
 *   counters/peer: zero-bump. Logged as SLOG2_CRITICAL.
 * RESPAWN: after a configurable holdover (-H ms, 0 = manual only) or on
 *   "RESPAWN" written to /dev/aegis/cmd, a low-priority worker thread
 *   posix_spawn()s a clean safety_supervisor; the new primary requests the port
 *   and the shadow hands over and returns to STANDBY.
 *
 * Usage: shadow_controller [-p prio] [-c runmask] [-H holdover_ms] [-P primary_path]
 *                          [-- primary args...]
 */
#include <errno.h>
#include <libgen.h>
#include <limits.h>
#include <pthread.h>
#include <semaphore.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "aegis_os.h"
#include "aegis_ctrl.h"
#include "aegis_rt.h"
#include "aegis_shm.h"
#include "cbf_filter.h"
#include "protocol.h"

extern char **environ;

#define SHADOW_PRIO_DEFAULT     59
#define RESPAWN_WORKER_PRIO     20
#define PRIMARY_STALE_NS        5000000ULL     /* 5 ms: heartbeat considered missing  */
#define HOLDOVER_MS_DEFAULT     3000u
#define RESPAWN_RETRY_NS        1000000000ULL
#define MAX_PRIMARY_ARGS        16

/* ---- respawn worker (cold path; allowed to allocate inside posix_spawn) ---- */
static sem_t        g_respawn_sem;
static char         g_primary_path[PATH_MAX];
static char         g_primary_log[PATH_MAX];
static char        *g_primary_argv[MAX_PRIMARY_ARGS + 2];
static slog2_buffer_t g_log;
static aegis_shared_state_t *g_shm;
static volatile int g_spawn_failed;
static volatile int g_child_exited;   /* last spawned primary has exited (reaped) */

static void *respawn_worker(void *arg) {
    (void)arg;
    for (;;) {
        while (sem_wait(&g_respawn_sem) == -1 && errno == EINTR) {
        }
        posix_spawn_file_actions_t fa;
        posix_spawn_file_actions_init(&fa);
        posix_spawn_file_actions_addopen(&fa, STDOUT_FILENO, g_primary_log,
                                         O_WRONLY | O_CREAT | O_APPEND, 0644);
        posix_spawn_file_actions_adddup2(&fa, STDOUT_FILENO, STDERR_FILENO);
        pid_t pid = -1;
        int rc = posix_spawn(&pid, g_primary_path, &fa, NULL, g_primary_argv, environ);
        posix_spawn_file_actions_destroy(&fa);
        if (rc != 0) {
            g_spawn_failed = 1;
            slog2f(g_log, AEGIS_EV_RESPAWN_FAIL, SLOG2_ERROR, "posix_spawn(%s) failed: %s",
                   g_primary_path, strerror(rc));
            continue;
        }
        AEGIS_INC(g_shm->respawn_count);
        slog2f(g_log, AEGIS_EV_RESPAWN, SLOG2_NOTICE,
               "posix_spawn: clean safety_supervisor pid=%d (respawn #%u)", (int)pid,
               (unsigned)AEGIS_LOAD(g_shm->respawn_count));
        /* Reap promptly so a later slay -9 is seen as "pid gone" within one tick. */
        int st = 0;
        while (waitpid(pid, &st, 0) == -1 && errno == EINTR) {
        }
        __atomic_store_n(&g_child_exited, 1, __ATOMIC_RELEASE);
    }
    return NULL;
}

static void start_respawn_worker(void) {
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    struct sched_param sp;
    memset(&sp, 0, sizeof(sp));
    sp.sched_priority = RESPAWN_WORKER_PRIO;
    pthread_attr_setinheritsched(&attr, PTHREAD_EXPLICIT_SCHED);
    pthread_attr_setschedpolicy(&attr, SCHED_FIFO);
    pthread_attr_setschedparam(&attr, &sp);
    pthread_t tid;
    if (pthread_create(&tid, &attr, respawn_worker, NULL) != 0) {
        pthread_attr_destroy(&attr);
        pthread_create(&tid, NULL, respawn_worker, NULL);   /* fall back to inherited sched */
        return;
    }
    pthread_attr_destroy(&attr);
}

/* ---- standby lockstep cross-check: same law, same inputs => same output ---- */
static void lockstep_check(const aegis_cbf_params_t *params, aegis_shared_state_t *shm, uint64_t *last_tick,
                           slog2_buffer_t log) {
    aegis_snapshot_t s;
    if (!aegis_snapshot_read(shm, &s) || s.tick_count == *last_tick || !s.has_peer ||
        s.active_role != AEGIS_ROLE_PRIMARY || s.state == AEGIS_STATE_INIT) {
        return;
    }
    *last_tick = s.tick_count;
    float tau[AEGIS_NUM_JOINTS];
    (void)aegis_cbf_filter(params, s.q, s.dq, s.tau_in, tau, NULL);
    uint64_t checks = AEGIS_LOAD(shm->lockstep_checks) + 1;
    AEGIS_STORE(shm->lockstep_checks, checks);
    for (unsigned i = 0; i < AEGIS_NUM_JOINTS; ++i) {
        if (fabsf(tau[i] - s.tau_safe[i]) > 1e-5f) {
            uint64_t mm = AEGIS_LOAD(shm->lockstep_mismatch) + 1;
            AEGIS_STORE(shm->lockstep_mismatch, mm);
            if (mm == 1) {
                slog2f(log, AEGIS_EV_LOCKSTEP_DIFF, SLOG2_ERROR,
                       "LOCKSTEP MISMATCH j%u primary=%.6f shadow=%.6f", i,
                       (double)s.tau_safe[i], (double)tau[i]);
            }
            break;
        }
    }
}

static void usage(const char *argv0) {
    fprintf(stderr,
            "usage: %s [-p prio] [-c runmask] [-H holdover_ms] [-T hang_ms] [-L latency_ms]\n"
            "          [-P primary_path] [-- primary args]\n"
            "  -L ms   CBF latency budget (default 5; must match the primary's -L)\n"
            "  -H ms   auto-respawn a clean primary after ms of holdover (default %u, 0 = manual)\n"
            "  -T ms   fence a live primary whose heartbeat is stale this long (default %u;\n"
            "          also the handover deadline). Raise it only for emulated targets.\n",
            argv0, HOLDOVER_MS_DEFAULT, AEGIS_HANG_MS_DEFAULT);
}

int main(int argc, char **argv) {
    aegis_rt_config_t rt_cfg = {
        .priority = SHADOW_PRIO_DEFAULT, .use_sporadic = 0, .low_priority = 0,
        .budget_ns = 0, .period_ns = 0, .max_repl = 0, .runmask = 0,
    };
    unsigned holdover_ms = HOLDOVER_MS_DEFAULT;
    const char *primary_path = NULL;
    int opt;
    unsigned hang_ms = AEGIS_HANG_MS_DEFAULT;
    unsigned latency_ms = 0;
    while ((opt = getopt(argc, argv, "p:c:H:P:T:L:h")) != -1) {
        switch (opt) {
        case 'p': rt_cfg.priority = atoi(optarg); break;
        case 'c': rt_cfg.runmask = (unsigned)strtoul(optarg, NULL, 0); break;
        case 'L': latency_ms = (unsigned)strtoul(optarg, NULL, 10); break;
        case 'H': holdover_ms = (unsigned)strtoul(optarg, NULL, 10); break;
        case 'P': primary_path = optarg; break;
        case 'T': hang_ms = (unsigned)strtoul(optarg, NULL, 10); break;
        default:  usage(argv[0]); return EXIT_FAILURE;
        }
    }

    /* ---------------- cold path ---------------- */
    hang_ms = aegis_hang_ms_sane(hang_ms);
    const uint64_t hang_ns = (uint64_t)hang_ms * 1000000ULL;
    char self_dir[PATH_MAX];
    snprintf(self_dir, sizeof(self_dir), "%s", argv[0]);
    char *dir = dirname(self_dir);
    if (primary_path) {
        snprintf(g_primary_path, sizeof(g_primary_path), "%s", primary_path);
    } else {
        snprintf(g_primary_path, sizeof(g_primary_path), "%s/safety_supervisor", dir);
    }
    snprintf(self_dir, sizeof(self_dir), "%s", g_primary_path);
    snprintf(g_primary_log, sizeof(g_primary_log), "%s/primary.log", dirname(self_dir));
    int na = 0;
    g_primary_argv[na++] = "safety_supervisor";
    for (int i = optind; i < argc && na < MAX_PRIMARY_ARGS + 1; ++i) {
        g_primary_argv[na++] = argv[i];
    }
    g_primary_argv[na] = NULL;

    slog2_buffer_set_config_t slog_cfg;
    memset(&slog_cfg, 0, sizeof(slog_cfg));
    slog_cfg.num_buffers = 1;
    slog_cfg.buffer_set_name = "aegis_shadow";
    slog_cfg.verbosity_level = SLOG2_INFO;
    slog_cfg.buffer_config[0].buffer_name = "failover";
    slog_cfg.buffer_config[0].num_pages = 4;
    if (slog2_register(&slog_cfg, &g_log, 0) == -1) {
        fprintf(stderr, "[shadow_controller] slog2_register failed: %s\n", strerror(errno));
    }

    aegis_shared_state_t *shm = NULL;
    for (int tries = 0; tries < 50 && !shm; ++tries) {
        shm = aegis_shm_attach();
        if (!shm) {
            usleep(100000);
        }
    }
    if (!shm) {
        perror("[shadow_controller] shm_open /aegis_state (start aegis_resmgr first)");
        return EXIT_FAILURE;
    }
    g_shm = shm;

    sem_init(&g_respawn_sem, 0, 0);
    start_respawn_worker();             /* created before RT prio so it gets prio 20 */

    aegis_rt_result_t rt = aegis_rt_configure(&rt_cfg);
    slog2f(g_log, AEGIS_EV_SCHED, rt.sched_ok ? SLOG2_INFO : SLOG2_WARNING,
           "sched %s prio=%d runmask=0x%x %s", aegis_policy_name(rt.policy), rt.priority,
           rt_cfg.runmask, rt.runmask_ok ? "ok" : "FAILED");

    int chid = ChannelCreate(_NTO_CHF_PRIVATE);
    if (chid == -1) {
        perror("ChannelCreate");
        return EXIT_FAILURE;
    }
    int coid = ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0);
    if (coid == -1) {
        perror("ConnectAttach");
        return EXIT_FAILURE;
    }
    struct sigevent ev;
    SIGEV_PULSE_INIT(&ev, coid, rt_cfg.priority, AEGIS_PULSE_HEARTBEAT, 0);
    timer_t timer_id;
    if (timer_create(CLOCK_MONOTONIC, &ev, &timer_id) == -1) {
        perror("timer_create");
        return EXIT_FAILURE;
    }
    struct itimerspec its;
    memset(&its, 0, sizeof(its));
    its.it_value.tv_nsec = (long)AEGIS_TICK_NS;
    its.it_interval.tv_nsec = (long)AEGIS_TICK_NS;
    if (timer_settime(timer_id, 0, &its, NULL) == -1) {
        perror("timer_settime");
        return EXIT_FAILURE;
    }

    aegis_ctrl_t ctrl;
    const aegis_cbf_params_t *params = aegis_params_with_latency_ms(latency_ms);
    aegis_ctrl_init(&ctrl, shm, g_log, AEGIS_ROLE_SHADOW);
    ctrl.params = params;
    const int32_t my_pid = (int32_t)getpid();
    const int32_t other = aegis_other_instance(AEGIS_LOAD(shm->shadow_pid), AEGIS_LOAD(shm->shadow_hb_ns),
                                               aegis_monotonic_ns());
    if (other) {
        fprintf(stderr, "[shadow_controller] refusing to start: shadow_controller pid %d is armed\n", (int)other);
        slog2f(g_log, AEGIS_EV_START, SLOG2_ERROR, "refused start: shadow pid %d already armed", (int)other);
        return EXIT_FAILURE;
    }
    AEGIS_STORE(shm->shadow_pid, my_pid);
    AEGIS_STORE(shm->shadow_hb_ns, aegis_monotonic_ns());
    AEGIS_STORE(shm->shadow_active, 0u);

    slog2f(g_log, AEGIS_EV_START, SLOG2_INFO,
           "N+1 shadow_controller pid=%d armed (hot standby, %u ms detect, %u ms hang fence, holdover %u ms, respawn=%s)",
           (int)my_pid, (unsigned)(PRIMARY_STALE_NS / 1000000ULL), hang_ms, holdover_ms, g_primary_path);
    printf("[shadow_controller] pid=%d %s prio=%d armed in hot standby (holdover=%u ms)\n",
           (int)my_pid, aegis_policy_name(rt.policy), rt.priority, holdover_ms);
    fflush(stdout);

    /* ---------------- hot path: 1 kHz, zero allocation ---------------- */
    int active = 0;
    int respawn_pending = 0;
    int bind_logged = 0;
    uint64_t promote_ns = 0;
    uint64_t respawn_req_ns = 0;
    uint64_t last_checked_tick = 0;
    uint32_t seen_respawn_seq = AEGIS_LOAD(shm->cmd_respawn_seq);
    int32_t fenced_pid = 0;           /* pid we SIGKILLed: dead for respawn purposes */
    uint64_t handover_ns = 0;         /* when we released :5555 to a respawned primary */
    struct _pulse pulse;

    for (;;) {
        if (MsgReceivePulse(chid, &pulse, sizeof(pulse), NULL) == -1) {
            continue;
        }
        if (pulse.code != AEGIS_PULSE_HEARTBEAT) {
            continue;
        }
        const uint64_t now = aegis_monotonic_ns();
        if (AEGIS_LOAD(shm->shadow_pid) != my_pid) {
            slog2c(g_log, AEGIS_EV_FENCE_KILL, SLOG2_CRITICAL, "superseded by a newer shadow: exiting");
            aegis_ctrl_release(&ctrl);
            return EXIT_FAILURE;
        }
        AEGIS_STORE(shm->shadow_hb_ns, now);

        const int32_t ppid = AEGIS_LOAD(shm->primary_pid);
        const uint64_t hb = AEGIS_LOAD(shm->primary_hb_ns);
        const uint64_t hb_age = (hb && now > hb) ? now - hb : 0;
        const uint32_t rs = AEGIS_LOAD(shm->cmd_respawn_seq);
        const int respawn_cmd = rs != seen_respawn_seq;
        seen_respawn_seq = rs;

        if (!active) {
            const char *reason = NULL;
            /* The trigger that actually fired, for the PRIMARY LOST log line. */
            const char *trigger = "heartbeat stale >";
            unsigned trigger_ms = (unsigned)(PRIMARY_STALE_NS / 1000000ULL);
            int alive = 0;
            if (handover_ns) {
                /* A heart-beating primary that never takes the port must not leave the arm undriven. */
                if (AEGIS_LOAD(shm->port_owner) == AEGIS_ROLE_PRIMARY) {
                    handover_ns = 0;                    /* handover confirmed */
                } else if (now - handover_ns > hang_ns) {
                    alive = aegis_pid_alive(ppid);
                    if (alive) {
                        kill((pid_t)ppid, SIGKILL);
                        fenced_pid = ppid;
                    }
                    reason = "handover timeout";
                    trigger = "no UDP takeover within";
                    trigger_ms = hang_ms;
                    slog2f(g_log, AEGIS_EV_FENCE_KILL, SLOG2_CRITICAL,
                           "HANDOVER TIMEOUT: primary pid=%d did not take UDP :%u within %u ms: fenced, shadow resumes",
                           (int)ppid, AEGIS_UDP_CTRL_PORT, hang_ms);
                }
            }
            if (!reason) {
                lockstep_check(params, shm, &last_checked_tick, g_log);
                if (respawn_cmd) {
                    slog2c(g_log, AEGIS_EV_RESPAWN, SLOG2_NOTICE,
                           "RESPAWN ignored: primary is alive and in control");
                }
                if (hb == 0 || hb_age <= PRIMARY_STALE_NS) {
                    continue;
                }
                alive = aegis_pid_alive(ppid);
                if (alive && hb_age <= hang_ns) {
                    continue;                       /* late but alive: tolerate jitter */
                }
                if (alive) {
                    kill((pid_t)ppid, SIGKILL);     /* fence a hung primary: no split-brain */
                    fenced_pid = ppid;
                    slog2f(g_log, AEGIS_EV_FENCE_KILL, SLOG2_CRITICAL,
                           "primary pid=%d hung (heartbeat stale > %u ms): fenced with SIGKILL", (int)ppid,
                           hang_ms);
                }
                reason = alive ? "hung" : "gone";
                if (alive) {
                    trigger_ms = hang_ms;       /* fenced: the hang threshold fired, not the 5 ms one */
                }
            }
            handover_ns = 0;

            /* ---- PROMOTE: adopt last snapshot, same CBF law, same counters ---- */
            aegis_snapshot_t last;
            memset(&last, 0, sizeof(last));
            (void)aegis_snapshot_read(shm, &last);
            AEGIS_STORE(shm->port_owner, (uint32_t)AEGIS_ROLE_SHADOW);
            aegis_ctrl_adopt(&ctrl, &last, now);
            ctrl.snap.failover_count++;
            AEGIS_STORE(shm->shadow_active, 1u);
            active = 1;
            promote_ns = now;
            respawn_pending = 0;
            bind_logged = 0;
            g_spawn_failed = 0;
            slog2f(g_log, AEGIS_EV_FAILOVER, SLOG2_CRITICAL,
                   "PRIMARY LOST (pid=%d %s, %s %u ms): N+1 shadow pid=%d PROMOTED, "
                   "failover #%u, CBF law unchanged, q=(%.3f,%.3f)",
                   (int)ppid, reason, trigger, trigger_ms,
                   (int)my_pid, ctrl.snap.failover_count, (double)last.q[0], (double)last.q[1]);
        }

        /* ---------------- ACTIVE ---------------- */
        if (ctrl.sock < 0 && aegis_ctrl_bind(&ctrl) != 0) {
            if (!bind_logged) {
                bind_logged = 1;
                slog2f(g_log, AEGIS_EV_PORT_WAIT, SLOG2_WARNING, "UDP :%u not yet free (%s), retrying",
                       AEGIS_UDP_CTRL_PORT, strerror(errno));
            }
            /* Keep the snapshot alive even before the port is free. */
            ctrl.snap.tick_count++;
            ctrl.snap.t_ns = now;
            ctrl.snap.state = AEGIS_STATE_FAILOVER;
            ctrl.snap.active_role = AEGIS_ROLE_SHADOW;
            aegis_snapshot_publish(shm, &ctrl.snap);
            continue;
        }
        if (bind_logged == 1) {
            bind_logged = 2;
            slog2f(g_log, AEGIS_EV_PORT_BOUND, SLOG2_NOTICE, "shadow bound UDP :%u and drives the plant",
                   AEGIS_UDP_CTRL_PORT);
        }

        aegis_ctrl_step(&ctrl, now);

        /* Respawn triggers: operator RESPAWN or holdover expiry. A spawn that failed, or a
         * child that died before taking over, re-arms the trigger after a backoff. */
        if (respawn_pending && now - respawn_req_ns > RESPAWN_RETRY_NS &&
            (g_spawn_failed || __atomic_load_n(&g_child_exited, __ATOMIC_ACQUIRE))) {
            g_spawn_failed = 0;
            respawn_pending = 0;
        }
        const int respawn_due = respawn_cmd ||
                                (holdover_ms > 0 && now - promote_ns >= (uint64_t)holdover_ms * 1000000ULL);
        const int32_t cur_ppid = AEGIS_LOAD(shm->primary_pid);
        if (!respawn_pending && respawn_due && (cur_ppid == fenced_pid || !aegis_pid_alive(cur_ppid))) {
            respawn_pending = 1;
            respawn_req_ns = now;
            __atomic_store_n(&g_child_exited, 0, __ATOMIC_RELEASE);
            sem_post(&g_respawn_sem);            /* async-signal-safe, no allocation */
        }

        /* Handover: a fresh primary is alive, heart-beating and asking for the port.
         * Never to the pid we fenced: until it is reaped it still looks alive and fresh. */
        if (AEGIS_LOAD(shm->handover_req) && cur_ppid != fenced_pid && aegis_pid_alive(cur_ppid)) {
            const uint64_t nhb = AEGIS_LOAD(shm->primary_hb_ns);
            if (nhb && now >= nhb && now - nhb <= PRIMARY_STALE_NS) {
                aegis_ctrl_release(&ctrl);
                AEGIS_STORE(shm->shadow_active, 0u);
                AEGIS_STORE(shm->port_owner, (uint32_t)AEGIS_ROLE_NONE);
                active = 0;
                respawn_pending = 0;
                last_checked_tick = 0;
                handover_ns = now;
                slog2f(g_log, AEGIS_EV_HANDOVER, SLOG2_NOTICE,
                       "HANDOVER: control returned to clean primary pid=%d after holdover; shadow back to STANDBY",
                       (int)AEGIS_LOAD(shm->primary_pid));
            }
        }
    }
    return EXIT_SUCCESS;
}
