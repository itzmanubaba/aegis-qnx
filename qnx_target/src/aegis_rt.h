/*
 * AEGIS-QNX real-time thread configuration (QNX OS 8.0, no APS).
 *
 * QNX 8.0 removed Adaptive Partitioning (APS). Temporal isolation is built
 * from POSIX scheduling primitives the 8.0 kernel supports natively:
 *   - SCHED_SPORADIC: budgeted priority (prio for init_budget per repl_period,
 *     then drops to low_priority) -- a runaway control thread cannot starve
 *     the rest of the system, but gets its full budget every period.
 *   - SCHED_FIFO:     strict fixed priority.
 *   - ThreadCtl(_NTO_TCTL_RUNMASK): pin the control thread to a CPU set.
 */
#ifndef AEGIS_RT_H
#define AEGIS_RT_H

#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <string.h>
#include <time.h>

#include "aegis_os.h"

typedef struct {
    int      priority;          /* normal priority (e.g. 60)                      */
    int      use_sporadic;      /* 1 = SCHED_SPORADIC, 0 = SCHED_FIFO              */
    int      low_priority;      /* sporadic: priority after budget exhausted       */
    uint64_t budget_ns;         /* sporadic: init budget                            */
    uint64_t period_ns;         /* sporadic: replenishment period                   */
    int      max_repl;          /* sporadic: max pending replenishments             */
    unsigned runmask;           /* CPU bitmask, 0 = leave as is                     */
} aegis_rt_config_t;

typedef struct {
    int policy;                 /* policy actually in effect                         */
    int priority;
    int sched_ok;               /* 1 if pthread_setschedparam succeeded              */
    int runmask_ok;             /* 1 if runmask applied (or not requested)           */
} aegis_rt_result_t;

static inline uint64_t aegis_monotonic_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
}

static inline struct timespec aegis_ns_to_ts(uint64_t ns) {
    struct timespec ts;
    ts.tv_sec = (time_t)(ns / 1000000000ULL);
    ts.tv_nsec = (long)(ns % 1000000000ULL);
    return ts;
}

static inline const char *aegis_policy_name(int policy) {
    switch (policy) {
    case SCHED_FIFO:  return "SCHED_FIFO";
    case SCHED_RR:    return "SCHED_RR";
#ifdef SCHED_SPORADIC
    case SCHED_SPORADIC: return "SCHED_SPORADIC";
#endif
    default:          return "SCHED_OTHER";
    }
}

/* Call once at start-up (cold path). Never call from the 1 kHz loop. */
static inline aegis_rt_result_t aegis_rt_configure(const aegis_rt_config_t *cfg) {
    aegis_rt_result_t res;
    memset(&res, 0, sizeof(res));
    struct sched_param sp;
    memset(&sp, 0, sizeof(sp));
    sp.sched_priority = cfg->priority;
    int policy = SCHED_FIFO;

#if defined(__QNXNTO__) && defined(SCHED_SPORADIC)
    if (cfg->use_sporadic) {
        policy = SCHED_SPORADIC;
        sp.sched_ss_low_priority = cfg->low_priority;
        sp.sched_ss_max_repl = cfg->max_repl > 0 ? cfg->max_repl : 8;
        sp.sched_ss_repl_period = aegis_ns_to_ts(cfg->period_ns);
        sp.sched_ss_init_budget = aegis_ns_to_ts(cfg->budget_ns);
    }
#endif

    if (pthread_setschedparam(pthread_self(), policy, &sp) == 0) {
        res.sched_ok = 1;
    } else if (policy != SCHED_FIFO) {
        /* Sporadic rejected (e.g. bad budget): fall back to strict FIFO. */
        policy = SCHED_FIFO;
        memset(&sp, 0, sizeof(sp));
        sp.sched_priority = cfg->priority;
        res.sched_ok = pthread_setschedparam(pthread_self(), policy, &sp) == 0;
    }
    int cur_policy = 0;
    struct sched_param cur;
    memset(&cur, 0, sizeof(cur));
    pthread_getschedparam(pthread_self(), &cur_policy, &cur);
    res.policy = cur_policy;
    res.priority = cur.sched_priority;

    res.runmask_ok = 1;
    if (cfg->runmask != 0) {
        res.runmask_ok = ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)cfg->runmask) != -1;
    }
    return res;
}

#endif /* AEGIS_RT_H */
