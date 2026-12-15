/*
 * LINUX MOCK TARGET — NOT QNX. Test-only stand-in for aegis_resmgr2 (QNX resource managers do not exist on Linux).
 * Same node semantics (aegis_status2.h), different transport:
 *
 *   $AEGIS_DEV_DIR/            0700 directory (default $AEGIS_RUN_DIR/dev/aegis, else /tmp/aegis_mock_<uid>/dev/aegis)
 *     status, params, audit    0600 regular files, rewritten atomically (write tmp + rename) at 50 Hz
 *     estop, estop_reset, cmd  0600 FIFOs; one command per line, same strict parsers as the QNX nodes;
 *                              rejected writes are recorded in the audit (a FIFO cannot return EINVAL)
 *
 * The shm segment is AEGIS_SHM_NAME (the launcher passes a per-run /aegis_state_<uid>_<pid>); this process creates
 * it (O_EXCL 0600, ESTOP latched) if it is first. -U removes the segment on exit (SIGTERM/SIGINT).
 *
 * usage: mock_resmgr2 [-R gen3|planar2] [-U]
 */
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "aegis_log2.h"
#include "aegis_status2.h"
#include "robot_gen3.h"
#include "robot_planar2.h"

static volatile sig_atomic_t g_stop;
static void on_sig(int s) {
    (void)s;
    g_stop = 1;
}

static aegis_shm2_t *g_shm;
static aegis_audit_t g_audit;
static aegis_monitor_t g_mon;
static char g_dir[512];
static char g_boot[17];

static int mkdirs_0700(const char *path) {
    char tmp[512];
    snprintf(tmp, sizeof(tmp), "%s", path);
    for (char *p = tmp + 1; *p; ++p) {
        if (*p == '/') {
            *p = 0;
            if (mkdir(tmp, 0700) != 0 && errno != EEXIST) return -1;
            *p = '/';
        }
    }
    if (mkdir(tmp, 0700) != 0 && errno != EEXIST) return -1;
    struct stat st;
    if (stat(tmp, &st) != 0 || !S_ISDIR(st.st_mode) || st.st_uid != geteuid()) return -1;
    return chmod(tmp, 0700);
}

static int open_fifo(const char *name) {
    char p[600];
    snprintf(p, sizeof(p), "%s/%s", g_dir, name);
    unlink(p);
    if (mkfifo(p, 0600) != 0) {
        perror(p);
        return -1;
    }
    return open(p, O_RDWR | O_NONBLOCK | O_CLOEXEC);
}

static void write_atomic(const char *name, const char *data, size_t len) {
    char p[600], t[620];
    snprintf(p, sizeof(p), "%s/%s", g_dir, name);
    snprintf(t, sizeof(t), "%s/.%s.tmp", g_dir, name);
    int fd = open(t, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0600);
    if (fd < 0) return;
    size_t off = 0;
    while (off < len) {
        ssize_t n = write(fd, data + off, len - off);
        if (n <= 0) break;
        off += (size_t)n;
    }
    close(fd);
    rename(t, p);
}

typedef struct {
    int    fd;
    int    kind;   /* 0 estop, 1 estop_reset, 2 cmd */
    char   buf[512];
    size_t len;
} fifo_t;

static void handle_line(int kind, const char *line, size_t n) {
    const uint64_t now = aegis_now_ns();
    char t[96];
    int rc = -EINVAL;
    if (kind == 0) {
        if (aegis_parse_estop(line, n) == 0) {
            rc = aegis_apply_estop(g_shm, AEGIS_ESTOP_SRC_DEV);
            aegis_audit_add(&g_audit, 2, AEGIS_LVL_CRITICAL, 110, 0, now, "ESTOP latched via dev/estop");
        }
    } else if (kind == 1) {
        const int step = aegis_parse_estop_reset(line, n);
        if (step > 0) {
            rc = aegis_apply_estop_reset(g_shm, step, now);
            snprintf(t, sizeof(t), "estop_reset %s: %s", step == 1 ? "RESET" : "ENABLE",
                     rc == 0 ? "ok" : (rc == -ETIMEDOUT ? "window expired" : "refused"));
            aegis_audit_add(&g_audit, 2, AEGIS_LVL_WARN, 111, 0, now, t);
            return;
        }
    } else {
        aegis_cmd_t c;
        if (aegis_parse_cmd(line, n, &c) == 0) {
            rc = aegis_apply_cmd(g_shm, &c);
            snprintf(t, sizeof(t), "cmd %.40s: %s", line, rc == 0 ? "ok" : "refused");
            aegis_audit_add(&g_audit, 2, AEGIS_LVL_INFO, 112, 0, now, t);
            if (rc == 0 && c.kind == AEGIS_CMD_MARK) aegis_log(AEGIS_SEV_INFO, "MARK %s", c.tok);
            return;
        }
    }
    if (rc != 0) {
        snprintf(t, sizeof(t), "rejected write to %s (EINVAL, %zu bytes)", kind == 0 ? "estop" : kind == 1 ? "estop_reset" : "cmd", n);
        aegis_audit_add(&g_audit, 2, AEGIS_LVL_WARN, 113, 0, now, t);
    }
}

static void pump_fifo(fifo_t *f) {
    for (;;) {
        ssize_t n = read(f->fd, f->buf + f->len, sizeof(f->buf) - f->len);
        if (n <= 0) break;
        f->len += (size_t)n;
        size_t start = 0;
        for (size_t i = 0; i < f->len; ++i) {
            if (f->buf[i] == '\n') {
                handle_line(f->kind, f->buf + start, i - start + 1);
                start = i + 1;
            }
        }
        memmove(f->buf, f->buf + start, f->len - start);
        f->len -= start;
        if (f->len == sizeof(f->buf)) {   /* overlong line without newline: drop, record */
            handle_line(f->kind, f->buf, AEGIS_WRITE_MAX + 1);
            f->len = 0;
        }
    }
}

int main(int argc, char **argv) {
    int opt, unlink_on_exit = 0;
    const aegis_robot_t *rb = &aegis_robot_gen3;
    while ((opt = getopt(argc, argv, "R:U")) != -1) {
        if (opt == 'R') rb = strcmp(optarg, "planar2") == 0 ? &aegis_robot_planar2 : &aegis_robot_gen3;
        else if (opt == 'U') unlink_on_exit = 1;
        else {
            fprintf(stderr, "usage: %s [-R gen3|planar2] [-U]\n", argv[0]);
            return 2;
        }
    }
    aegis_log_init("mock_resmgr2");
    const char *dd = getenv("AEGIS_DEV_DIR");
    const char *rd = getenv("AEGIS_RUN_DIR");
    if (dd && dd[0]) snprintf(g_dir, sizeof(g_dir), "%s", dd);
    else if (rd && rd[0]) snprintf(g_dir, sizeof(g_dir), "%s/dev/aegis", rd);
    else snprintf(g_dir, sizeof(g_dir), "/tmp/aegis_mock_%d/dev/aegis", (int)getuid());
    if (mkdirs_0700(g_dir) != 0) {
        fprintf(stderr, "mock_resmgr2: cannot create private dir %s\n", g_dir);
        return 2;
    }
    char err[256];
    int created = 0;
    g_shm = aegis_shm2_open(aegis_shm2_name(), rb->robot_id, &created, err, sizeof(err));
    if (!g_shm) {
        fprintf(stderr, "mock_resmgr2: %s\n", err);
        return 2;
    }
    aegis_hex16(((uint64_t)getpid() << 32) ^ aegis_now_ns(), g_boot);
    signal(SIGTERM, on_sig);
    signal(SIGINT, on_sig);
    signal(SIGPIPE, SIG_IGN);
    fifo_t ff[3] = { { open_fifo("estop"), 0, { 0 }, 0 }, { open_fifo("estop_reset"), 1, { 0 }, 0 },
                     { open_fifo("cmd"), 2, { 0 }, 0 } };
    if (ff[0].fd < 0 || ff[1].fd < 0 || ff[2].fd < 0) return 2;
    /* params of the robot, as the controllers will hash them by default (L=8, W=25, payload 0) */
    aegis_shield_cfg_t cfg;
    aegis_shield_cfg_default(&cfg, AEGIS_P2_LATENCY_MS_DEFAULT, AEGIS_P2_WATCHDOG_MS_DEFAULT);
    fprintf(stderr, "LINUX MOCK TARGET — NOT QNX: mock_resmgr2 pid %d dev %s shm %s (%s)\n", (int)getpid(), g_dir,
            aegis_shm2_name(), created ? "created, ESTOP latched" : "opened");
    static char buf[1 << 16];
    aegis_status_ctx_t cx = { "linux-mock", g_boot, 0 };
    while (!g_stop) {
        struct pollfd p[3] = { { ff[0].fd, POLLIN, 0 }, { ff[1].fd, POLLIN, 0 }, { ff[2].fd, POLLIN, 0 } };
        poll(p, 3, 20);
        for (int i = 0; i < 3; ++i)
            if (p[i].revents & POLLIN) pump_fifo(&ff[i]);
        const uint64_t now = aegis_now_ns();
        aegis_audit_pull(&g_audit, g_shm);
        aegis_monitor_poll(&g_mon, &g_audit, g_shm, now);
        cx.now_ns = now;
        size_t n = aegis_status_render(buf, sizeof(buf) < AEGIS_STATUS_MAX ? sizeof(buf) : AEGIS_STATUS_MAX, &cx, g_shm);
        write_atomic("status", buf, n);
        static aegis_snap2_t sn;
        aegis_params_block_t pb;
        if (aegis_snap2_read(g_shm, &sn, 4) && sn.params.schema == 2) pb = sn.params;
        else aegis_params_fill(&pb, rb, &cfg, aegis_shm2_payload(g_shm));
        n = aegis_params_render(buf, sizeof(buf), &pb);
        write_atomic("params", buf, n);
        n = aegis_audit_render(&g_audit, buf, sizeof(buf));
        write_atomic("audit", buf, n);
    }
    if (unlink_on_exit) shm_unlink(aegis_shm2_name());
    return 0;
}
