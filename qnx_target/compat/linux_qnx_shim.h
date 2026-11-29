/*
 * TEST-ONLY Linux emulation of the small QNX API surface used by AEGIS-QNX.
 * Lets safety_supervisor.c / shadow_controller.c / chaos_hog.c build and run
 * unchanged on Linux for host-side mock-target tests.
 *
 *   ChannelCreate / ConnectAttach / SIGEV_PULSE_INIT / timer_create /
 *   timer_settime / MsgReceivePulse  -> timerfd per channel
 *   ThreadCtl(_NTO_TCTL_RUNMASK)     -> sched_setaffinity
 *   slog2_register / slog2f / slog2c -> append to $AEGIS_MOCK_DIR/slog2.log
 *
 * Nothing here is QNX; it only mimics call signatures closely enough for
 * the control code to be identical on both OSes.
 */
#ifndef AEGIS_LINUX_QNX_SHIM_H
#define AEGIS_LINUX_QNX_SHIM_H

#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <errno.h>
#include <fcntl.h>
#include <sched.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/timerfd.h>
#include <time.h>
#include <unistd.h>

/* ---------------- pulses / channels ---------------- */
#define _PULSE_CODE_MINAVAIL   0
#define _NTO_CHF_PRIVATE       0x0001
#define _NTO_SIDE_CHANNEL      0x40000000
#define AEGIS_SHIM_SIGEV_PULSE 0x7e
#define AEGIS_SHIM_MAX_CH      4

struct _pulse {
    uint16_t     type;
    uint16_t     subtype;
    int8_t       code;
    uint8_t      zero[3];
    union sigval value;
    int32_t      scoid;
};

typedef struct {
    int used;
    int tfd;
    int code;
    int value;
    uint64_t overruns;
} aegis_shim_channel_t;

static aegis_shim_channel_t aegis_shim_ch[AEGIS_SHIM_MAX_CH];

static inline int ChannelCreate(unsigned flags) {
    (void)flags;
    for (int i = 0; i < AEGIS_SHIM_MAX_CH; ++i) {
        if (!aegis_shim_ch[i].used) {
            aegis_shim_ch[i].used = 1;
            aegis_shim_ch[i].tfd = -1;
            return i;
        }
    }
    errno = EAGAIN;
    return -1;
}

static inline int ConnectAttach(uint32_t nd, pid_t pid, int chid, unsigned index, int flags) {
    (void)nd; (void)pid; (void)flags;
    return (int)index | chid;
}

#define SIGEV_PULSE_INIT(__e, __coid, __prio, __code, __val) do { \
        memset((__e), 0, sizeof(*(__e)));                            \
        (__e)->sigev_notify = AEGIS_SHIM_SIGEV_PULSE;                \
        (__e)->sigev_signo = (__coid);                               \
        (__e)->sigev_value.sival_int = ((__code) & 0xff) | (((__prio) & 0xff) << 8); \
    } while (0)

static inline int aegis_shim_timer_create(clockid_t clk, struct sigevent *ev, timer_t *tid) {
    if (!ev || ev->sigev_notify != AEGIS_SHIM_SIGEV_PULSE) {
        return timer_create(clk, ev, tid);
    }
    int chid = ev->sigev_signo & ~_NTO_SIDE_CHANNEL;
    if (chid < 0 || chid >= AEGIS_SHIM_MAX_CH || !aegis_shim_ch[chid].used) {
        errno = EINVAL;
        return -1;
    }
    int tfd = timerfd_create(clk, TFD_CLOEXEC);
    if (tfd < 0) {
        return -1;
    }
    aegis_shim_ch[chid].tfd = tfd;
    aegis_shim_ch[chid].code = ev->sigev_value.sival_int & 0xff;
    *tid = (timer_t)(intptr_t)(chid + 1);
    return 0;
}

static inline int aegis_shim_timer_settime(timer_t tid, int flags, const struct itimerspec *its,
                                           struct itimerspec *old) {
    intptr_t chid = (intptr_t)tid - 1;
    if (chid < 0 || chid >= AEGIS_SHIM_MAX_CH || aegis_shim_ch[chid].tfd < 0) {
        return timer_settime(tid, flags, its, old);
    }
    return timerfd_settime(aegis_shim_ch[chid].tfd,
                           (flags & TIMER_ABSTIME) ? TFD_TIMER_ABSTIME : 0, its, old);
}

#define timer_create  aegis_shim_timer_create
#define timer_settime aegis_shim_timer_settime

static inline int MsgReceivePulse(int chid, void *pulse, size_t bytes, void *info) {
    (void)info;
    if (chid < 0 || chid >= AEGIS_SHIM_MAX_CH || aegis_shim_ch[chid].tfd < 0 ||
        bytes < sizeof(struct _pulse)) {
        errno = EINVAL;
        return -1;
    }
    uint64_t expirations = 0;
    ssize_t n = read(aegis_shim_ch[chid].tfd, &expirations, sizeof(expirations));
    if (n != (ssize_t)sizeof(expirations)) {
        return -1;
    }
    if (expirations > 1) {
        aegis_shim_ch[chid].overruns += expirations - 1;
    }
    struct _pulse *p = (struct _pulse *)pulse;
    memset(p, 0, sizeof(*p));
    p->code = (int8_t)aegis_shim_ch[chid].code;
    return 0;
}

/* ---------------- thread control ---------------- */
#define _NTO_TCTL_RUNMASK 4

static inline int ThreadCtl(int cmd, void *data) {
    if (cmd != _NTO_TCTL_RUNMASK) {
        errno = ENOSYS;
        return -1;
    }
    uintptr_t mask = (uintptr_t)data;
    cpu_set_t set;
    CPU_ZERO(&set);
    for (unsigned c = 0; c < sizeof(mask) * 8 && c < CPU_SETSIZE; ++c) {
        if (mask & ((uintptr_t)1 << c)) {
            CPU_SET(c, &set);
        }
    }
    return sched_setaffinity(0, sizeof(set), &set);
}

/* ---------------- slog2 ---------------- */
#define SLOG2_SHUTDOWN 0
#define SLOG2_CRITICAL 1
#define SLOG2_ERROR    2
#define SLOG2_WARNING  3
#define SLOG2_NOTICE   4
#define SLOG2_INFO     5
#define SLOG2_DEBUG1   6
#define SLOG2_DEBUG2   7

typedef struct {
    int  fd;
    char set_name[48];
    char buf_name[32];
} aegis_shim_slog2_t;

typedef aegis_shim_slog2_t *slog2_buffer_t;

typedef struct {
    const char *buffer_name;
    int         num_pages;
} slog2_buffer_config_t;

typedef struct {
    int                   num_buffers;
    const char           *buffer_set_name;
    uint8_t               verbosity_level;
    slog2_buffer_config_t buffer_config[4];
} slog2_buffer_set_config_t;

static aegis_shim_slog2_t aegis_shim_slog_handle = { -1, "", "" };

static inline const char *aegis_shim_mock_dir(void) {
    const char *d = getenv("AEGIS_MOCK_DIR");
    return (d && *d) ? d : "/tmp/aegis_mock";
}

static inline int slog2_register(const slog2_buffer_set_config_t *cfg, slog2_buffer_t *handles,
                                 uint32_t flags) {
    (void)flags;
    char path[256];
    mkdir(aegis_shim_mock_dir(), 0777);
    snprintf(path, sizeof(path), "%s/slog2.log", aegis_shim_mock_dir());
    aegis_shim_slog_handle.fd = open(path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0666);
    snprintf(aegis_shim_slog_handle.set_name, sizeof(aegis_shim_slog_handle.set_name), "%s",
             cfg->buffer_set_name ? cfg->buffer_set_name : "unknown");
    snprintf(aegis_shim_slog_handle.buf_name, sizeof(aegis_shim_slog_handle.buf_name), "%s",
             cfg->buffer_config[0].buffer_name ? cfg->buffer_config[0].buffer_name : "default");
    handles[0] = &aegis_shim_slog_handle;
    return aegis_shim_slog_handle.fd >= 0 ? 0 : -1;
}

/* Stack buffer + one write(): no heap, atomic O_APPEND line. */
__attribute__((format(printf, 4, 5)))
static inline int slog2f(slog2_buffer_t h, uint16_t code, uint8_t severity, const char *fmt, ...) {
    static const char *const sev[] = { "SHUTDOWN", "CRITICAL", "ERROR", "WARNING",
                                       "NOTICE", "INFO", "DEBUG1", "DEBUG2" };
    if (!h || h->fd < 0) {
        return -1;
    }
    char line[512];
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    struct tm tmv;
    localtime_r(&ts.tv_sec, &tmv);
    int n = (int)strftime(line, sizeof(line), "%b %d %H:%M:%S", &tmv);
    n += snprintf(line + n, sizeof(line) - (size_t)n, ".%03ld %s.%s %d %-8s %5u ",
                  ts.tv_nsec / 1000000L, h->set_name, h->buf_name, (int)getpid(),
                  sev[severity & 7u], (unsigned)code);
    va_list ap;
    va_start(ap, fmt);
    int m = vsnprintf(line + n, sizeof(line) - (size_t)n - 1, fmt, ap);
    va_end(ap);
    if (m < 0) {
        m = 0;
    }
    n += m;
    if (n > (int)sizeof(line) - 2) {
        n = (int)sizeof(line) - 2;
    }
    line[n++] = '\n';
    return write(h->fd, line, (size_t)n) == n ? 0 : -1;
}

static inline int slog2c(slog2_buffer_t h, uint16_t code, uint8_t severity, const char *msg) {
    return slog2f(h, code, severity, "%s", msg);
}

#endif /* AEGIS_LINUX_QNX_SHIM_H */
