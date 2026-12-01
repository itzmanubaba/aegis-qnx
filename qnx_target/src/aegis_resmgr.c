/*
 * AEGIS-QNX Native Resource Manager (QNX OS 8.0)
 *
 *   /dev/aegis/status  (0444) JSON safety snapshot + last audit events
 *   /dev/aegis/estop   (0666) write "1"/"STOP" latch, "0"/"RESET" release; read -> 0|1
 *   /dev/aegis/cmd     (0666) write "RESPAWN" | "RESET_COUNTERS"; read -> last result
 *
 * QNX APIs: dispatch_create, iofunc_func_init, iofunc_attr_init, resmgr_attach,
 * dispatch_context_alloc, dispatch_block, dispatch_handler, iofunc_read_verify,
 * iofunc_write_verify, resmgr_msgget, shm_open/mmap, slog2_register/slog2f.
 *
 * Concurrency: the dispatch thread and the audit-monitor thread share the event
 * ring and render buffers under a PTHREAD_PRIO_INHERIT mutex, so a low-priority
 * reader holding the lock is boosted instead of blocking the monitor.
 *
 * Usage: aegis_resmgr [-r]   (-r: wipe /dev/shmem/aegis_state on start)
 */
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
/* Order matters: <sys/iofunc.h> must precede <sys/dispatch.h>, otherwise RESMGR_OCB_T
 * defaults to void * and ocb->attr / ocb->offset do not compile. */
#include <sys/iofunc.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>
#include <sys/slog2.h>

#include "aegis_dev.h"
#include "aegis_rt.h"
#include "aegis_shm.h"
#include "protocol.h"

#ifndef _IO_READ_GET_NBYTES
#define _IO_READ_GET_NBYTES(m)  ((m)->i.nbytes)
#endif
#ifndef _IO_WRITE_GET_NBYTES
#define _IO_WRITE_GET_NBYTES(m) ((m)->i.nbytes)
#endif

#define RESMGR_PRIO        40
#define MONITOR_PRIO       35
#define MONITOR_PERIOD_NS  20000000L      /* 50 Hz audit poll */

enum { NODE_STATUS = 0, NODE_ESTOP = 1, NODE_CMD = 2 };

typedef struct {
    iofunc_attr_t attr;                   /* must be first: ocb->attr points here */
    int           kind;
    size_t        len;
    char          buf[AEGIS_STATUS_MAX];
} aegis_node_t;

static aegis_node_t           g_nodes[3];
static aegis_shared_state_t  *g_shm;
static slog2_buffer_t         g_log;
static pthread_mutex_t        g_lock;
static aegis_event_ring_t     g_ring;
static aegis_audit_prev_t     g_audit;
static char                   g_last_cmd_result[96] = "READY\n";

static void log_event(const aegis_event_t *e) {
    slog2f(g_log, e->code, e->severity, "%s", e->text);
}

/* Record an operator action in the ring AND slog2 (caller holds g_lock). */
static void audit_locked(uint16_t code, uint8_t sev, const char *what, int pid) {
    const aegis_event_t *e = aegis_ring_push(&g_ring, aegis_monotonic_ns(), code, sev,
                                             "%s (client pid %d)", what, pid);
    log_event(e);
}

static void render_locked(aegis_node_t *node) {
    switch (node->kind) {
    case NODE_STATUS:
        node->len = aegis_dev_status_json(g_shm, &g_ring, AEGIS_PLATFORM_NAME, aegis_monotonic_ns(),
                                          node->buf, sizeof(node->buf));
        break;
    case NODE_ESTOP:
        node->len = (size_t)snprintf(node->buf, sizeof(node->buf), "%u\n",
                                     (unsigned)AEGIS_LOAD(g_shm->estop_latched));
        break;
    default:
        node->len = (size_t)snprintf(node->buf, sizeof(node->buf), "%s", g_last_cmd_result);
        break;
    }
}

static int io_read_handler(resmgr_context_t *ctp, io_read_t *msg, RESMGR_OCB_T *ocb) {
    int status = iofunc_read_verify(ctp, msg, ocb, NULL);
    if (status != EOK) {
        return status;
    }
    if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE) {
        return ENOSYS;
    }
    aegis_node_t *node = (aegis_node_t *)ocb->attr;

    pthread_mutex_lock(&g_lock);
    if (ocb->offset == 0) {
        render_locked(node);              /* one consistent snapshot per open/read pass */
    }
    size_t nleft = (ocb->offset < (off_t)node->len) ? node->len - (size_t)ocb->offset : 0u;
    size_t want = (size_t)_IO_READ_GET_NBYTES(msg);
    size_t nbytes = want < nleft ? want : nleft;
    if (nbytes > 0) {
        /* Static buffer: still valid when the framework replies after we return. */
        SETIOV(ctp->iov, node->buf + ocb->offset, nbytes);
        ocb->offset += (off_t)nbytes;
        ocb->attr->flags |= IOFUNC_ATTR_ATIME;
    }
    _IO_SET_READ_NBYTES(ctp, nbytes);
    pthread_mutex_unlock(&g_lock);
    return _RESMGR_NPARTS(nbytes > 0 ? 1 : 0);
}

static int io_write_handler(resmgr_context_t *ctp, io_write_t *msg, RESMGR_OCB_T *ocb) {
    int status = iofunc_write_verify(ctp, msg, ocb, NULL);
    if (status != EOK) {
        return status;
    }
    if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE) {
        return ENOSYS;
    }
    aegis_node_t *node = (aegis_node_t *)ocb->attr;
    if (node->kind == NODE_STATUS) {
        return EROFS;
    }

    size_t total = (size_t)_IO_WRITE_GET_NBYTES(msg);
    char buf[64];
    size_t n = total < sizeof(buf) - 1 ? total : sizeof(buf) - 1;
    if (n > 0 && resmgr_msgget(ctp, buf, n, sizeof(msg->i)) == -1) {
        return errno;
    }
    buf[n] = '\0';
    const int client = (int)ctp->info.pid;

    pthread_mutex_lock(&g_lock);
    int rc = EOK;
    if (node->kind == NODE_ESTOP) {
        int v = aegis_dev_parse_estop(buf, n);
        if (v < 0) {
            rc = EINVAL;
        } else {
            aegis_dev_apply_estop(g_shm, v);
            audit_locked(v ? AEGIS_EV_ESTOP : AEGIS_EV_ESTOP_CLEAR, v ? SLOG2_CRITICAL : SLOG2_NOTICE,
                         v ? "ESTOP LATCHED via /dev/aegis/estop" : "ESTOP RELEASED via /dev/aegis/estop",
                         client);
            g_audit.estop = (uint32_t)v;  /* already audited: don't double-report */
        }
    } else {
        int cmd = aegis_dev_parse_cmd(buf, n);
        if (cmd == AEGIS_CMD_INVALID) {
            snprintf(g_last_cmd_result, sizeof(g_last_cmd_result), "ERR unknown command\n");
            rc = EINVAL;
        } else {
            aegis_dev_apply_cmd(g_shm, cmd);
            const char *what = cmd == AEGIS_CMD_RESPAWN ? "CMD RESPAWN requested via /dev/aegis/cmd"
                                                        : "CMD RESET_COUNTERS requested via /dev/aegis/cmd";
            audit_locked(AEGIS_EV_RESMGR_CMD, SLOG2_NOTICE, what, client);
            snprintf(g_last_cmd_result, sizeof(g_last_cmd_result), "OK %s\n",
                     cmd == AEGIS_CMD_RESPAWN ? "RESPAWN" : "RESET_COUNTERS");
        }
    }
    pthread_mutex_unlock(&g_lock);
    if (rc != EOK) {
        return rc;
    }
    _IO_SET_WRITE_NBYTES(ctp, total);
    ocb->attr->flags |= IOFUNC_ATTR_MTIME | IOFUNC_ATTR_CTIME;
    return EOK;
}

/* Black-box audit monitor: turns shared-state transitions into slog2 events. */
static void *audit_monitor(void *arg) {
    (void)arg;
    const struct timespec period = { 0, MONITOR_PERIOD_NS };
    for (;;) {
        const aegis_event_t *fresh[AEGIS_AUDIT_MAX_NEW];
        aegis_event_t copy[AEGIS_AUDIT_MAX_NEW];
        pthread_mutex_lock(&g_lock);
        int n = aegis_audit_poll(g_shm, &g_audit, &g_ring, aegis_monotonic_ns(), fresh);
        for (int i = 0; i < n; ++i) {
            copy[i] = *fresh[i];
        }
        pthread_mutex_unlock(&g_lock);
        for (int i = 0; i < n; ++i) {
            log_event(&copy[i]);
        }
        nanosleep(&period, NULL);
    }
    return NULL;
}

static int attach_node(dispatch_t *dpp, resmgr_attr_t *rattr, resmgr_connect_funcs_t *cf,
                       resmgr_io_funcs_t *iof, int kind, const char *path, mode_t mode) {
    aegis_node_t *node = &g_nodes[kind];
    iofunc_attr_init(&node->attr, S_IFCHR | mode, NULL, NULL);
    node->kind = kind;
    node->len = 0;
    if (resmgr_attach(dpp, rattr, path, _FTYPE_ANY, 0, cf, iof, &node->attr) == -1) {
        fprintf(stderr, "[aegis_resmgr] resmgr_attach %s: %s\n", path, strerror(errno));
        return -1;
    }
    return 0;
}

int main(int argc, char **argv) {
    int reset = 0;
    unsigned hang_ms = AEGIS_HANG_MS_DEFAULT;
    int opt;
    while ((opt = getopt(argc, argv, "rT:h")) != -1) {
        if (opt == 'r') {
            reset = 1;
        } else if (opt == 'T') {
            hang_ms = (unsigned)strtoul(optarg, NULL, 10);
        } else {
            fprintf(stderr, "usage: %s [-r] [-T hang_ms]\n"
                            "  -r          reset the shared state\n"
                            "  -T ms       NO ACTIVE CONTROLLER after a heartbeat gap > ms (default %u;\n"
                            "              pass the same value as shadow_controller -T)\n",
                    argv[0], AEGIS_HANG_MS_DEFAULT);
            return EXIT_FAILURE;
        }
    }
    hang_ms = aegis_hang_ms_sane(hang_ms);
    aegis_audit_set_hang_ms(&g_audit, hang_ms);

    slog2_buffer_set_config_t slog_cfg;
    memset(&slog_cfg, 0, sizeof(slog_cfg));
    slog_cfg.num_buffers = 1;
    slog_cfg.buffer_set_name = "aegis_resmgr";
    slog_cfg.verbosity_level = SLOG2_INFO;
    slog_cfg.buffer_config[0].buffer_name = "audit";
    slog_cfg.buffer_config[0].num_pages = 8;
    if (slog2_register(&slog_cfg, &g_log, 0) == -1) {
        fprintf(stderr, "[aegis_resmgr] slog2_register failed: %s\n", strerror(errno));
    }

    g_shm = aegis_shm_create(reset);
    if (!g_shm) {
        perror("[aegis_resmgr] shm_open/mmap /aegis_state");
        return EXIT_FAILURE;
    }
    AEGIS_STORE(g_shm->resmgr_pid, (int32_t)getpid());

    pthread_mutexattr_t ma;
    pthread_mutexattr_init(&ma);
    if (pthread_mutexattr_setprotocol(&ma, PTHREAD_PRIO_INHERIT) != 0) {
        fprintf(stderr, "[aegis_resmgr] PTHREAD_PRIO_INHERIT unsupported\n");
        return EXIT_FAILURE;
    }
    pthread_mutex_init(&g_lock, &ma);
    pthread_mutexattr_destroy(&ma);

    aegis_rt_config_t rt_cfg = { .priority = RESMGR_PRIO, .use_sporadic = 0, .low_priority = 0,
                                 .budget_ns = 0, .period_ns = 0, .max_repl = 0, .runmask = 0 };
    aegis_rt_result_t rt = aegis_rt_configure(&rt_cfg);

    dispatch_t *dpp = dispatch_create();
    if (!dpp) {
        perror("dispatch_create");
        return EXIT_FAILURE;
    }
    resmgr_attr_t resmgr_attr;
    memset(&resmgr_attr, 0, sizeof(resmgr_attr));
    resmgr_attr.nparts_max = 1;
    resmgr_attr.msg_max_size = 2048;

    static resmgr_connect_funcs_t connect_funcs;
    static resmgr_io_funcs_t io_funcs;
    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &connect_funcs, _RESMGR_IO_NFUNCS, &io_funcs);
    io_funcs.read = io_read_handler;
    io_funcs.write = io_write_handler;

    if (attach_node(dpp, &resmgr_attr, &connect_funcs, &io_funcs, NODE_STATUS, "/dev/aegis/status", 0444) ||
        attach_node(dpp, &resmgr_attr, &connect_funcs, &io_funcs, NODE_ESTOP, "/dev/aegis/estop", 0666) ||
        attach_node(dpp, &resmgr_attr, &connect_funcs, &io_funcs, NODE_CMD, "/dev/aegis/cmd", 0666)) {
        return EXIT_FAILURE;
    }

    pthread_attr_t ta;
    pthread_attr_init(&ta);
    struct sched_param sp;
    memset(&sp, 0, sizeof(sp));
    sp.sched_priority = MONITOR_PRIO;
    pthread_attr_setinheritsched(&ta, PTHREAD_EXPLICIT_SCHED);
    pthread_attr_setschedpolicy(&ta, SCHED_FIFO);
    pthread_attr_setschedparam(&ta, &sp);
    pthread_t mon;
    if (pthread_create(&mon, &ta, audit_monitor, NULL) != 0 &&
        pthread_create(&mon, NULL, audit_monitor, NULL) != 0) {
        perror("pthread_create audit_monitor");
        return EXIT_FAILURE;
    }
    pthread_attr_destroy(&ta);

    pthread_mutex_lock(&g_lock);
    audit_locked(AEGIS_EV_START, SLOG2_INFO, "aegis_resmgr online: /dev/aegis/{status,estop,cmd}", (int)getpid());
    pthread_mutex_unlock(&g_lock);
    printf("[aegis_resmgr] pid=%d %s prio=%d mounted /dev/aegis/status /dev/aegis/estop /dev/aegis/cmd"
           " (no-controller threshold %u ms)\n",
           (int)getpid(), aegis_policy_name(rt.policy), rt.priority, hang_ms);
    fflush(stdout);

    dispatch_context_t *ctp = dispatch_context_alloc(dpp);
    if (!ctp) {
        perror("dispatch_context_alloc");
        return EXIT_FAILURE;
    }
    for (;;) {
        if ((ctp = dispatch_block(ctp)) == NULL) {
            perror("dispatch_block");
            return EXIT_FAILURE;
        }
        dispatch_handler(ctp);
    }
    return EXIT_SUCCESS;
}
