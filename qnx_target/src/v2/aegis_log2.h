/*
 * Minimal logging: slog2 on QNX (one buffer set per binary), stderr lines on the Linux mock.
 * Never logs key material (only fingerprints).
 */
#ifndef AEGIS_LOG2_H
#define AEGIS_LOG2_H

#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

#ifdef __QNXNTO__
#include <sys/slog2.h>
static slog2_buffer_t g_aegis_slog;
static int            g_aegis_slog_ok;
static inline void aegis_log_init(const char *name) {
    slog2_buffer_set_config_t cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.num_buffers = 1;
    cfg.buffer_set_name = name;
    cfg.verbosity_level = SLOG2_INFO;
    cfg.buffer_config[0].buffer_name = "aegis";
    cfg.buffer_config[0].num_pages = 8;
    g_aegis_slog_ok = slog2_register(&cfg, &g_aegis_slog, 0) == 0;
}
#define AEGIS_SEV_CRIT SLOG2_CRITICAL
#define AEGIS_SEV_WARN SLOG2_WARNING
#define AEGIS_SEV_INFO SLOG2_INFO
__attribute__((format(printf, 2, 3))) static inline void aegis_log(int sev, const char *fmt, ...) {
    char buf[256];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    if (g_aegis_slog_ok) slog2c(g_aegis_slog, 0, (uint8_t)sev, buf);
    fprintf(stderr, "%s\n", buf);
}
#else
static const char *g_aegis_log_name = "aegis";
static inline void aegis_log_init(const char *name) { g_aegis_log_name = name; }
#define AEGIS_SEV_CRIT 1
#define AEGIS_SEV_WARN 3
#define AEGIS_SEV_INFO 5
__attribute__((format(printf, 2, 3))) static inline void aegis_log(int sev, const char *fmt, ...) {
    char buf[256];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    fprintf(stderr, "[%ld.%03ld] %s %s: %s\n", (long)ts.tv_sec, ts.tv_nsec / 1000000, g_aegis_log_name,
            sev <= 1 ? "CRITICAL" : (sev <= 3 ? "WARN" : "INFO"), buf);
}
#endif

#endif /* AEGIS_LOG2_H */
