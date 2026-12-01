/*
 * TEST-ONLY Linux stand-in for aegis_resmgr (QNX resource managers do not exist on Linux).
 *
 * Same device semantics (aegis_dev.h), different transport:
 *   $AEGIS_DEV_DIR/status  regular file, atomically rewritten at 20 Hz
 *   $AEGIS_DEV_DIR/estop   FIFO: write "1"/"STOP" or "0"/"RESET"
 *   $AEGIS_DEV_DIR/cmd     FIFO: write "RESPAWN" or "RESET_COUNTERS"
 * Default AEGIS_DEV_DIR = $AEGIS_MOCK_DIR/dev/aegis (AEGIS_MOCK_DIR default /tmp/aegis_mock).
 */
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "aegis_dev.h"
#include "aegis_os.h"
#include "aegis_rt.h"
#include "aegis_shm.h"

static aegis_shared_state_t *g_shm;
static slog2_buffer_t g_log;
static aegis_event_ring_t g_ring;
static aegis_audit_prev_t g_audit;

static void mkdirs(const char *path) {
    char tmp[512];
    snprintf(tmp, sizeof(tmp), "%s", path);
    for (char *p = tmp + 1; *p; ++p) {
        if (*p == '/') {
            *p = '\0';
            mkdir(tmp, 0777);
            *p = '/';
        }
    }
    mkdir(tmp, 0777);
}

static int open_fifo(const char *dir, const char *name) {
    char path[512];
    snprintf(path, sizeof(path), "%s/%s", dir, name);
    unlink(path);
    if (mkfifo(path, 0666) != 0) {
        perror(path);
        return -1;
    }
    /* O_RDWR keeps a writer reference so poll() never spins on EOF. */
    return open(path, O_RDWR | O_NONBLOCK | O_CLOEXEC);
}

static void audit(uint16_t code, uint8_t sev, const char *what) {
    const aegis_event_t *e = aegis_ring_push(&g_ring, aegis_monotonic_ns(), code, sev, "%s", what);
    slog2f(g_log, e->code, e->severity, "%s", e->text);
}

static void handle_fifo(int fd, int is_estop) {
    char buf[128];
    ssize_t n = read(fd, buf, sizeof(buf) - 1);
    if (n <= 0) {
        return;
    }
    buf[n] = '\0';
    /* A FIFO may coalesce several echo lines: handle each line. */
    char *save = NULL;
    for (char *line = strtok_r(buf, "\n", &save); line; line = strtok_r(NULL, "\n", &save)) {
        size_t len = strlen(line);
        if (is_estop) {
            int v = aegis_dev_parse_estop(line, len);
            if (v >= 0) {
                aegis_dev_apply_estop(g_shm, v);
                audit(v ? AEGIS_EV_ESTOP : AEGIS_EV_ESTOP_CLEAR, v ? SLOG2_CRITICAL : SLOG2_NOTICE,
                      v ? "ESTOP LATCHED via estop" : "ESTOP RELEASED via estop");
                g_audit.estop = (uint32_t)v;
            }
        } else {
            int cmd = aegis_dev_parse_cmd(line, len);
            if (cmd != AEGIS_CMD_INVALID) {
                aegis_dev_apply_cmd(g_shm, cmd);
                audit(AEGIS_EV_RESMGR_CMD, SLOG2_NOTICE,
                      cmd == AEGIS_CMD_RESPAWN ? "CMD RESPAWN requested via cmd"
                                               : "CMD RESET_COUNTERS requested via cmd");
            }
        }
    }
}

static void write_status(const char *dir) {
    static char buf[AEGIS_STATUS_MAX];
    char tmp[512], dst[512];
    size_t n = aegis_dev_status_json(g_shm, &g_ring, AEGIS_PLATFORM_NAME, aegis_monotonic_ns(), buf,
                                     sizeof(buf));
    snprintf(tmp, sizeof(tmp), "%s/.status.tmp", dir);
    snprintf(dst, sizeof(dst), "%s/status", dir);
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (fd < 0) {
        return;
    }
    ssize_t w = write(fd, buf, n);
    close(fd);
    if (w == (ssize_t)n) {
        rename(tmp, dst);
    }
}

int main(int argc, char **argv) {
    int reset = 0;
    unsigned hang_ms = AEGIS_HANG_MS_DEFAULT;
    int opt;
    while ((opt = getopt(argc, argv, "rT:")) != -1) {
        if (opt == 'r') {
            reset = 1;
        } else if (opt == 'T') {
            hang_ms = (unsigned)strtoul(optarg, NULL, 10);
        } else {
            fprintf(stderr, "usage: %s [-r] [-T hang_ms]\n", argv[0]);
            return EXIT_FAILURE;
        }
    }
    aegis_audit_set_hang_ms(&g_audit, hang_ms);
    char dir[400];
    const char *env = getenv("AEGIS_DEV_DIR");
    if (env && *env) {
        snprintf(dir, sizeof(dir), "%s", env);
    } else {
        snprintf(dir, sizeof(dir), "%s/dev/aegis", aegis_shim_mock_dir());
    }
    mkdirs(dir);

    slog2_buffer_set_config_t cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.num_buffers = 1;
    cfg.buffer_set_name = "aegis_resmgr";
    cfg.verbosity_level = SLOG2_INFO;
    cfg.buffer_config[0].buffer_name = "audit";
    cfg.buffer_config[0].num_pages = 8;
    slog2_register(&cfg, &g_log, 0);

    g_shm = aegis_shm_create(reset);
    if (!g_shm) {
        perror("aegis_shm_create");
        return EXIT_FAILURE;
    }
    AEGIS_STORE(g_shm->resmgr_pid, (int32_t)getpid());

    int fd_estop = open_fifo(dir, "estop");
    int fd_cmd = open_fifo(dir, "cmd");
    if (fd_estop < 0 || fd_cmd < 0) {
        return EXIT_FAILURE;
    }
    audit(AEGIS_EV_START, SLOG2_INFO, "mock aegis_resmgr online (Linux test stand-in)");
    printf("[mock_resmgr] pid=%d serving %s/{status,estop,cmd}\n", (int)getpid(), dir);
    fflush(stdout);

    for (;;) {
        struct pollfd pfd[2] = { { fd_estop, POLLIN, 0 }, { fd_cmd, POLLIN, 0 } };
        int r = poll(pfd, 2, 50);
        if (r > 0) {
            if (pfd[0].revents & POLLIN) handle_fifo(fd_estop, 1);
            if (pfd[1].revents & POLLIN) handle_fifo(fd_cmd, 0);
        }
        const aegis_event_t *fresh[AEGIS_AUDIT_MAX_NEW];
        int n = aegis_audit_poll(g_shm, &g_audit, &g_ring, aegis_monotonic_ns(), fresh);
        for (int i = 0; i < n; ++i) {
            slog2f(g_log, fresh[i]->code, fresh[i]->severity, "%s", fresh[i]->text);
        }
        write_status(dir);
    }
    return EXIT_SUCCESS;
}
