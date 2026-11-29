/*
 * AEGIS-QNX Primary 1 kHz Hard Real-Time Safety Supervisor (QNX OS 8.0).
 *
 *   ChannelCreate + ConnectAttach + SIGEV_PULSE_INIT + timer_create/timer_settime
 *   -> 1 kHz kernel timer pulses -> MsgReceivePulse() control loop
 *   SCHED_SPORADIC (-S) or strict SCHED_FIFO priority 60, CPU runmask pinning (-c)
 *   io-sock UDP bridge (:5555), CRC32 validation, 25 ms dead-man watchdog,
 *   shared CBF safety law (cbf_filter.h), seqlock snapshot -> /dev/shmem/aegis_state
 *
 * Usage: safety_supervisor [-p prio] [-S] [-c runmask_hex] [-v]
 */
#include <errno.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "aegis_os.h"
#include "aegis_ctrl.h"
#include "aegis_rt.h"
#include "aegis_shm.h"
#include "cbf_filter.h"
#include "protocol.h"

#define PRIMARY_PRIO_DEFAULT  60
#define SPORADIC_LOW_PRIO     30          /* still above chaos_hog (10) */
#define SPORADIC_BUDGET_NS    400000ULL   /* 400 us of every 1 ms at prio 60 */
#define SPORADIC_PERIOD_NS    1000000ULL

static void usage(const char *argv0) {
    fprintf(stderr, "usage: %s [-p prio] [-S] [-c runmask_hex] [-L latency_ms]\n"
                    "  -p prio     real-time priority (default %d)\n"
                    "  -S          SCHED_SPORADIC (budget 400us/1ms, low prio %d) instead of SCHED_FIFO\n"
                    "  -c mask     CPU runmask, e.g. 0x1 pins to CPU0 (ThreadCtl _NTO_TCTL_RUNMASK)\n"
                    "  -L ms       CBF latency budget (default 5; must match the shadow's -L)\n",
            argv0, PRIMARY_PRIO_DEFAULT, SPORADIC_LOW_PRIO);
}

int main(int argc, char **argv) {
    aegis_rt_config_t rt_cfg = {
        .priority = PRIMARY_PRIO_DEFAULT,
        .use_sporadic = 0,
        .low_priority = SPORADIC_LOW_PRIO,
        .budget_ns = SPORADIC_BUDGET_NS,
        .period_ns = SPORADIC_PERIOD_NS,
        .max_repl = 8,
        .runmask = 0,
    };
    int opt;
    unsigned latency_ms = 0;
    while ((opt = getopt(argc, argv, "p:Sc:L:h")) != -1) {
        switch (opt) {
        case 'p': rt_cfg.priority = atoi(optarg); break;
        case 'S': rt_cfg.use_sporadic = 1; break;
        case 'c': rt_cfg.runmask = (unsigned)strtoul(optarg, NULL, 0); break;
        case 'L': latency_ms = (unsigned)strtoul(optarg, NULL, 10); break;
        default:  usage(argv[0]); return EXIT_FAILURE;
        }
    }

    /* ---------------- cold path: set-up (allocation allowed here) ---------------- */
    slog2_buffer_t slog_buf = NULL;
    slog2_buffer_set_config_t slog_cfg;
    memset(&slog_cfg, 0, sizeof(slog_cfg));
    slog_cfg.num_buffers = 1;
    slog_cfg.buffer_set_name = "aegis_primary";
    slog_cfg.verbosity_level = SLOG2_INFO;
    slog_cfg.buffer_config[0].buffer_name = "ctrl";
    slog_cfg.buffer_config[0].num_pages = 4;
    if (slog2_register(&slog_cfg, &slog_buf, 0) == -1) {
        fprintf(stderr, "[safety_supervisor] slog2_register failed: %s\n", strerror(errno));
    }

    const aegis_cbf_params_t *params = aegis_params_with_latency_ms(latency_ms);
    if (!aegis_cbf_feasible(params)) {
        slog2c(slog_buf, AEGIS_EV_START, SLOG2_CRITICAL, "CBF envelope infeasible: refusing to start");
        fprintf(stderr, "[safety_supervisor] CBF envelope infeasible\n");
        return EXIT_FAILURE;
    }

    aegis_rt_result_t rt = aegis_rt_configure(&rt_cfg);
    slog2f(slog_buf, AEGIS_EV_SCHED, rt.sched_ok ? SLOG2_INFO : SLOG2_WARNING,
           "sched %s prio=%d (requested %s %d) runmask=0x%x %s",
           aegis_policy_name(rt.policy), rt.priority,
           rt_cfg.use_sporadic ? "SCHED_SPORADIC" : "SCHED_FIFO", rt_cfg.priority,
           rt_cfg.runmask, rt.runmask_ok ? "ok" : "FAILED");

    aegis_shared_state_t *shm = NULL;
    for (int tries = 0; tries < 50 && !shm; ++tries) {
        shm = aegis_shm_attach();
        if (!shm) {
            usleep(100000);
        }
    }
    if (!shm) {
        perror("[safety_supervisor] shm_open /aegis_state (start aegis_resmgr first)");
        return EXIT_FAILURE;
    }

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
    SIGEV_PULSE_INIT(&ev, coid, rt_cfg.priority, AEGIS_PULSE_TICK, 0);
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
    aegis_ctrl_init(&ctrl, shm, slog_buf, AEGIS_ROLE_PRIMARY);
    ctrl.params = params;

    const int32_t my_pid = (int32_t)getpid();
    const int32_t other = aegis_other_instance(AEGIS_LOAD(shm->primary_pid), AEGIS_LOAD(shm->primary_hb_ns),
                                               aegis_monotonic_ns());
    if (other) {
        fprintf(stderr, "[safety_supervisor] refusing to start: safety_supervisor pid %d is active\n", (int)other);
        slog2f(slog_buf, AEGIS_EV_START, SLOG2_ERROR, "refused start: primary pid %d already active", (int)other);
        return EXIT_FAILURE;
    }
    AEGIS_STORE(shm->primary_pid, my_pid);
    AEGIS_STORE(shm->primary_hb_ns, aegis_monotonic_ns());

    /* If the N+1 shadow is currently driving the plant, ask for a clean handover. */
    int handover = AEGIS_LOAD(shm->port_owner) == AEGIS_ROLE_SHADOW &&
                   AEGIS_LOAD(shm->shadow_active) && aegis_pid_alive(AEGIS_LOAD(shm->shadow_pid));
    if (handover) {
        AEGIS_STORE(shm->handover_req, 1u);
    }

    slog2f(slog_buf, AEGIS_EV_START, SLOG2_INFO,
           "safety_supervisor pid=%d online: 1 kHz pulse loop, CBF (latency budget %u ms) + %u ms watchdog, %s, platform=%s",
           (int)my_pid, (unsigned)(params->latency * 1000.0f + 0.5f), (unsigned)(AEGIS_WATCHDOG_NS / 1000000ULL),
           handover ? "requesting handover from shadow" : "cold start", AEGIS_PLATFORM_NAME);
    printf("[safety_supervisor] pid=%d %s prio=%d runmask=0x%x 1kHz CBF online (%s)\n",
           (int)my_pid, aegis_policy_name(rt.policy), rt.priority, rt_cfg.runmask,
           handover ? "handover" : "cold start");
    fflush(stdout);

    /* ---------------- hot path: 1 kHz, zero allocation ---------------- */
    int wait_logged = 0;
    struct _pulse pulse;
    for (;;) {
        if (MsgReceivePulse(chid, &pulse, sizeof(pulse), NULL) == -1) {
            continue;
        }
        if (pulse.code != AEGIS_PULSE_TICK) {
            continue;
        }
        const uint64_t now = aegis_monotonic_ns();
        if (AEGIS_LOAD(shm->primary_pid) != my_pid) {
            /* A newer primary registered (we were presumed dead): never run two. */
            slog2c(slog_buf, AEGIS_EV_FENCE_KILL, SLOG2_CRITICAL, "superseded by a newer primary: exiting");
            aegis_ctrl_release(&ctrl);
            return EXIT_FAILURE;
        }
        AEGIS_STORE(shm->primary_hb_ns, now);

        if (ctrl.sock < 0) {
            /* Not yet bound: wait for the shadow to release :5555 during handover. */
            int shadow_holds = AEGIS_LOAD(shm->port_owner) == AEGIS_ROLE_SHADOW &&
                               aegis_pid_alive(AEGIS_LOAD(shm->shadow_pid));
            if (handover && shadow_holds) {
                continue;
            }
            if (aegis_ctrl_bind(&ctrl) != 0) {
                if (!wait_logged) {
                    wait_logged = 1;
                    slog2f(slog_buf, AEGIS_EV_PORT_WAIT, SLOG2_WARNING,
                           "UDP :%u busy (%s), retrying every tick", AEGIS_UDP_CTRL_PORT, strerror(errno));
                }
                continue;
            }
            aegis_snapshot_t last;
            if (aegis_snapshot_read(shm, &last)) {
                aegis_ctrl_adopt(&ctrl, &last, now);
            }
            AEGIS_STORE(shm->port_owner, (uint32_t)AEGIS_ROLE_PRIMARY);
            AEGIS_STORE(shm->handover_req, 0u);
            slog2f(slog_buf, handover ? AEGIS_EV_HANDOVER : AEGIS_EV_PORT_BOUND, SLOG2_NOTICE,
                   "PRIMARY bound UDP :%u and owns the plant (%s)", AEGIS_UDP_CTRL_PORT,
                   handover ? "handover from shadow complete" : "cold start");
            handover = 0;
        }

        /* Split-brain guard: if the shadow fenced us, stop driving immediately. */
        if (AEGIS_LOAD(shm->port_owner) != AEGIS_ROLE_PRIMARY) {
            slog2c(slog_buf, AEGIS_EV_FENCE_KILL, SLOG2_CRITICAL,
                   "port ownership lost to shadow: primary exiting");
            aegis_ctrl_release(&ctrl);
            return EXIT_FAILURE;
        }

        aegis_ctrl_step(&ctrl, now);
    }
    return EXIT_SUCCESS;
}
