/*
 * AEGIS-QNX chaos_hog: low-priority CPU storm (default 4 threads, SCHED_RR prio 10).
 *
 * On QNX OS 8.0 the safety supervisor (prio 60) and shadow (prio 59) preempt
 * these threads on every timer pulse, so the 1 kHz control loop keeps running
 * while every core is saturated. Functional invariant checked by the demo:
 * the safety state machine and the zero-violation guarantee are unaffected.
 *
 * Usage: chaos_hog [threads] [priority] [seconds]
 *   seconds > 0: the storm ends by itself. Under emulation an equal-priority storm can
 *   starve the operator's shell (sshd also runs at 10), so demos use a bounded storm.
 */
#include <math.h>
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "aegis_os.h"

#define CHAOS_MAX_THREADS 64

static void *burn_cpu(void *arg) {
    (void)arg;
    volatile double x = 1.0001;
    for (;;) {
        x = sin(x) * cos(x) + 1.000001;
    }
    return NULL;
}

int main(int argc, char **argv) {
    int threads = (argc > 1) ? atoi(argv[1]) : 4;
    int prio = (argc > 2) ? atoi(argv[2]) : 10;
    int seconds = (argc > 3) ? atoi(argv[3]) : 0;
    if (threads < 1) {
        threads = 1;
    }
    if (threads > CHAOS_MAX_THREADS) {
        threads = CHAOS_MAX_THREADS;
    }

#if AEGIS_IS_QNX
    struct sched_param sp;
    memset(&sp, 0, sizeof(sp));
    sp.sched_priority = prio;
    if (pthread_setschedparam(pthread_self(), SCHED_RR, &sp) != 0) {
        fprintf(stderr, "[chaos_hog] could not set SCHED_RR prio %d\n", prio);
    }
    const char *policy = "SCHED_RR";
#else
    /* Linux mock: the physics host shares this machine, so stay SCHED_OTHER/nice 19. */
    if (nice(19) == -1) {
        fprintf(stderr, "[chaos_hog] nice failed\n");
    }
    const char *policy = "SCHED_OTHER nice 19 (Linux mock)";
#endif

    printf("[chaos_hog] pid=%d spawning %d CPU saturation threads (%s prio %d, %s)\n",
           (int)getpid(), threads, policy, prio, seconds > 0 ? "bounded" : "until slain");
    fflush(stdout);
    for (int i = 0; i < threads; ++i) {
        pthread_t tid;
        if (pthread_create(&tid, NULL, burn_cpu, NULL) != 0) {   /* inherits RR prio 10 */
            fprintf(stderr, "[chaos_hog] pthread_create failed at %d\n", i);
            break;
        }
    }
    if (seconds > 0) {
        sleep((unsigned)seconds);      /* main thread wakes at prio, ends the storm */
        return 0;
    }
    for (;;) {
        pause();
    }
    return 0;
}
