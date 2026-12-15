/*
 * AEGIS v2 QNX resource manager (QNX OS 8.0 only).
 *
 *   /dev/aegis/status       0444  aegis.status.v2 JSON (§4.10), one consistent snapshot per open/read pass
 *   /dev/aegis/params       0444  canonical params JSON + params_hash
 *   /dev/aegis/audit        0440  JSON lines; CRITICAL entries never evicted
 *   /dev/aegis/estop        0620  group aegis (falls back to 0600 root if the group does not exist):
 *                                 write "1" or "LATCH" only (latch; release is never possible here)
 *   /dev/aegis/estop_reset  0600  write "RESET" then "ENABLE" within 10 s
 *   /dev/aegis/cmd          0600  RESPAWN | RESET_COUNTERS | HANDBACK | MARK <tok> | PAYLOAD <kg> | LOG_LEVEL <0..3>
 *   devctl(DCMD_AEGIS_GET_STATUS) on any node returns the binary snapshot (QNX-native status path).
 *
 * Writes: bounded 128 bytes, NUL-safe, full-token parse, EINVAL and nothing applied otherwise.
 * ESTOP priority (L-09): the channel is created with _NTO_CHF_FIXED_PRIORITY when available so requests are served
 * at this server's priority (50), not at the client's (an ssh shell at 10 under a prio-10 storm). The primary fast
 * lane is still the UDP ESTOP_LATCH datagram handled inside the 500 Hz controller loop (prio 60).
 *
 * usage: aegis_resmgr2 [-R gen3|planar2]
 */
#include <errno.h>
#include <fcntl.h>
#include <grp.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
/* <sys/iofunc.h> must precede <sys/dispatch.h> */
#include <sys/iofunc.h>
#include <sys/dispatch.h>
#include <devctl.h>
#include <sys/neutrino.h>

#include "aegis_rt.h"
#include "aegis_log2.h"
#include "aegis_status2.h"
#include "robot_gen3.h"
#include "robot_planar2.h"

#ifndef _IO_READ_GET_NBYTES
#define _IO_READ_GET_NBYTES(m) ((m)->i.nbytes)
#endif
#ifndef _IO_WRITE_GET_NBYTES
#define _IO_WRITE_GET_NBYTES(m) ((m)->i.nbytes)
#endif

#define DCMD_AEGIS_GET_STATUS __DIOF(_DCMD_MISC, 0xA2, aegis_snap2_t)

#define RESMGR_PRIO  50
#define MONITOR_PRIO 45

enum { N_STATUS = 0, N_PARAMS, N_AUDIT, N_ESTOP, N_RESET, N_CMD, N_COUNT };

typedef struct {
    iofunc_attr_t attr; /* first: ocb->attr points here */
    int           kind;
    size_t        len;
    char          buf[65536];
} node_t;

static node_t                g_nodes[N_COUNT];
static aegis_shm2_t         *g_shm;
static const aegis_robot_t  *g_rb;
static pthread_mutex_t       g_lock;
static aegis_audit_t         g_audit;
static aegis_monitor_t       g_mon;
static char                  g_boot[17];
static aegis_snap2_t         g_dsnap;

static void render_locked(node_t *n) {
    const uint64_t now = aegis_now_ns();
    switch (n->kind) {
    case N_STATUS: {
        aegis_status_ctx_t cx = { "qnx", g_boot, now };
        n->len = aegis_status_render(n->buf, AEGIS_STATUS_MAX, &cx, g_shm);
        break;
    }
    case N_PARAMS: {
        aegis_params_block_t pb;
        if (aegis_snap2_read(g_shm, &g_dsnap, 4) && g_dsnap.params.schema == 2) {
            pb = g_dsnap.params;
        } else {
            aegis_shield_cfg_t cfg;
            aegis_shield_cfg_default(&cfg, AEGIS_P2_LATENCY_MS_DEFAULT, AEGIS_P2_WATCHDOG_MS_DEFAULT);
            aegis_params_fill(&pb, g_rb, &cfg, aegis_shm2_payload(g_shm));
        }
        n->len = aegis_params_render(n->buf, sizeof(n->buf), &pb);
        break;
    }
    case N_AUDIT:
        aegis_audit_pull(&g_audit, g_shm);
        n->len = aegis_audit_render(&g_audit, n->buf, sizeof(n->buf));
        break;
    case N_ESTOP:
        n->len = (size_t)snprintf(n->buf, sizeof(n->buf), "%u\n", (unsigned)atomic_load(&g_shm->estop_latched));
        break;
    default:
        n->len = 0;
        break;
    }
}

static int io_read_h(resmgr_context_t *ctp, io_read_t *msg, RESMGR_OCB_T *ocb) {
    int st = iofunc_read_verify(ctp, msg, ocb, NULL);
    if (st != EOK) return st;
    if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE) return ENOSYS;
    node_t *n = (node_t *)ocb->attr;
    pthread_mutex_lock(&g_lock);
    if (ocb->offset == 0) render_locked(n);
    const size_t left = ocb->offset < (off_t)n->len ? n->len - (size_t)ocb->offset : 0;
    const size_t want = (size_t)_IO_READ_GET_NBYTES(msg);
    const size_t nb = want < left ? want : left;
    if (nb) {
        SETIOV(ctp->iov, n->buf + ocb->offset, nb);
        ocb->offset += (off_t)nb;
    }
    _IO_SET_READ_NBYTES(ctp, nb);
    pthread_mutex_unlock(&g_lock);
    return _RESMGR_NPARTS(nb ? 1 : 0);
}

static int io_write_h(resmgr_context_t *ctp, io_write_t *msg, RESMGR_OCB_T *ocb) {
    int st = iofunc_write_verify(ctp, msg, ocb, NULL);
    if (st != EOK) return st;
    if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE) return ENOSYS;
    node_t *n = (node_t *)ocb->attr;
    if (n->kind != N_ESTOP && n->kind != N_RESET && n->kind != N_CMD) return EROFS;
    const size_t total = (size_t)_IO_WRITE_GET_NBYTES(msg);
    if (total == 0 || total > AEGIS_WRITE_MAX) return EINVAL;
    char buf[AEGIS_WRITE_MAX + 1];
    if (resmgr_msgget(ctp, buf, total, sizeof(msg->i)) != (ssize_t)total) return EIO;
    const uint64_t now = aegis_now_ns();
    const int client = (int)ctp->info.pid;
    char t[96];
    int rc = EINVAL;
    pthread_mutex_lock(&g_lock);
    if (n->kind == N_ESTOP) {
        if (aegis_parse_estop(buf, total) == 0) {
            aegis_apply_estop(g_shm, AEGIS_ESTOP_SRC_DEV);
            snprintf(t, sizeof(t), "ESTOP latched via /dev/aegis/estop (client pid %d)", client);
            aegis_audit_add(&g_audit, 2, AEGIS_LVL_CRITICAL, 110, client, now, t);
            rc = EOK;
        }
    } else if (n->kind == N_RESET) {
        const int step = aegis_parse_estop_reset(buf, total);
        if (step > 0) {
            const int r = aegis_apply_estop_reset(g_shm, step, now);
            snprintf(t, sizeof(t), "estop_reset %s by pid %d: %s", step == 1 ? "RESET" : "ENABLE", client,
                     r == 0 ? "ok" : (r == -ETIMEDOUT ? "window expired" : "refused"));
            aegis_audit_add(&g_audit, 2, AEGIS_LVL_WARN, 111, client, now, t);
            rc = r == 0 ? EOK : (r == -ETIMEDOUT ? ETIMEDOUT : EINVAL);
        }
    } else {
        aegis_cmd_t c;
        if (aegis_parse_cmd(buf, total, &c) == 0 && aegis_apply_cmd(g_shm, &c) == 0) {
            snprintf(t, sizeof(t), "cmd from pid %d: %.40s", client, buf);
            for (char *p = t; *p; ++p)
                if (*p == '\n' || *p == '\r') *p = ' ';
            aegis_audit_add(&g_audit, 2, AEGIS_LVL_INFO, 112, client, now, t);
            /* MARK also goes to slog2 so a verifier can cut the log at it (contract §11.2 I21) */
            if (c.kind == AEGIS_CMD_MARK) aegis_log(AEGIS_SEV_INFO, "MARK %s", c.tok);
            rc = EOK;
        }
    }
    if (rc == EINVAL) {
        snprintf(t, sizeof(t), "rejected write to node %d by pid %d (EINVAL, %zu bytes)", n->kind, client, total);
        aegis_audit_add(&g_audit, 2, AEGIS_LVL_WARN, 113, client, now, t);
    }
    pthread_mutex_unlock(&g_lock);
    if (rc != EOK) return rc;
    _IO_SET_WRITE_NBYTES(ctp, total);
    return EOK;
}

static int io_devctl_h(resmgr_context_t *ctp, io_devctl_t *msg, RESMGR_OCB_T *ocb) {
    int st = iofunc_devctl_default(ctp, msg, ocb);
    if (st != _RESMGR_DEFAULT) return st;
    if ((unsigned)msg->i.dcmd != (unsigned)DCMD_AEGIS_GET_STATUS) return ENOSYS;
    pthread_mutex_lock(&g_lock);
    const int ok = aegis_snap2_read(g_shm, &g_dsnap, 8);
    pthread_mutex_unlock(&g_lock);
    if (!ok) return EAGAIN;
    memset(&msg->o, 0, sizeof(msg->o));
    msg->o.ret_val = 0;
    msg->o.nbytes = sizeof(g_dsnap);
    SETIOV(ctp->iov, &msg->o, sizeof(msg->o));
    SETIOV(ctp->iov + 1, &g_dsnap, sizeof(g_dsnap));
    return _RESMGR_NPARTS(2);
}

static void *monitor(void *arg) {
    (void)arg;
    const struct timespec period = { 0, 20000000L };
    for (;;) {
        pthread_mutex_lock(&g_lock);
        aegis_audit_pull(&g_audit, g_shm);
        aegis_monitor_poll(&g_mon, &g_audit, g_shm, aegis_now_ns());
        pthread_mutex_unlock(&g_lock);
        nanosleep(&period, NULL);
    }
    return NULL;
}

static int attach(dispatch_t *dpp, resmgr_attr_t *ra, resmgr_connect_funcs_t *cf, resmgr_io_funcs_t *iof, int kind,
                  const char *path, mode_t mode, gid_t gid) {
    node_t *n = &g_nodes[kind];
    iofunc_attr_init(&n->attr, S_IFNAM | mode, NULL, NULL);
    n->attr.uid = 0;
    n->attr.gid = gid;
    n->kind = kind;
    if (resmgr_attach(dpp, ra, path, _FTYPE_ANY, 0, cf, iof, &n->attr) == -1) {
        fprintf(stderr, "aegis_resmgr2: resmgr_attach %s: %s\n", path, strerror(errno));
        return -1;
    }
    return 0;
}

int main(int argc, char **argv) {
    int opt;
    g_rb = &aegis_robot_gen3;
    while ((opt = getopt(argc, argv, "R:")) != -1) {
        if (opt == 'R') g_rb = strcmp(optarg, "planar2") == 0 ? &aegis_robot_planar2 : &aegis_robot_gen3;
        else {
            fprintf(stderr, "usage: %s [-R gen3|planar2]\n", argv[0]);
            return 2;
        }
    }
    aegis_log_init("aegis_resmgr2");
    char err[256];
    int created = 0;
    g_shm = aegis_shm2_open(aegis_shm2_name(), g_rb->robot_id, &created, err, sizeof(err));
    if (!g_shm) {
        fprintf(stderr, "aegis_resmgr2: %s\n", err);
        return 2;
    }
    aegis_hex16(((uint64_t)getpid() << 32) ^ aegis_now_ns(), g_boot);
    pthread_mutexattr_t ma;
    pthread_mutexattr_init(&ma);
    if (pthread_mutexattr_setprotocol(&ma, PTHREAD_PRIO_INHERIT) != 0) {
        fprintf(stderr, "aegis_resmgr2: PTHREAD_PRIO_INHERIT unsupported\n");
        return 2;
    }
    pthread_mutex_init(&g_lock, &ma);
    aegis_rt_config_t rc = { .priority = RESMGR_PRIO, .use_sporadic = 0, .low_priority = 0, .budget_ns = 0,
                             .period_ns = 0, .max_repl = 0, .runmask = 0 };
    aegis_rt_result_t rt = aegis_rt_configure(&rc);
    gid_t gid = 0;
    mode_t estop_mode = 0600;
    struct group *gr = getgrnam("aegis");
    if (gr) {
        gid = gr->gr_gid;
        estop_mode = 0620;
    }
    dispatch_t *dpp = NULL;
#ifdef _NTO_CHF_FIXED_PRIORITY
    {
        const int chid = ChannelCreate(_NTO_CHF_DISCONNECT | _NTO_CHF_UNBLOCK | _NTO_CHF_FIXED_PRIORITY);
        if (chid != -1) dpp = dispatch_create_channel(chid, 0);
    }
#endif
    const int fixed_prio = dpp != NULL;
    if (!dpp) dpp = dispatch_create();
    if (!dpp) {
        perror("dispatch_create");
        return 2;
    }
    resmgr_attr_t ra;
    memset(&ra, 0, sizeof(ra));
    ra.nparts_max = 2;
    ra.msg_max_size = 2048;
    static resmgr_connect_funcs_t cf;
    static resmgr_io_funcs_t iof;
    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &cf, _RESMGR_IO_NFUNCS, &iof);
    iof.read = io_read_h;
    iof.write = io_write_h;
    iof.devctl = io_devctl_h;
    if (attach(dpp, &ra, &cf, &iof, N_STATUS, "/dev/aegis/status", 0444, 0) ||
        attach(dpp, &ra, &cf, &iof, N_PARAMS, "/dev/aegis/params", 0444, 0) ||
        attach(dpp, &ra, &cf, &iof, N_AUDIT, "/dev/aegis/audit", 0440, gid) ||
        attach(dpp, &ra, &cf, &iof, N_ESTOP, "/dev/aegis/estop", estop_mode, gid) ||
        attach(dpp, &ra, &cf, &iof, N_RESET, "/dev/aegis/estop_reset", 0600, 0) ||
        attach(dpp, &ra, &cf, &iof, N_CMD, "/dev/aegis/cmd", 0600, 0))
        return 2;
    pthread_attr_t ta;
    pthread_attr_init(&ta);
    struct sched_param sp;
    memset(&sp, 0, sizeof(sp));
    sp.sched_priority = MONITOR_PRIO;
    pthread_attr_setinheritsched(&ta, PTHREAD_EXPLICIT_SCHED);
    pthread_attr_setschedpolicy(&ta, SCHED_FIFO);
    pthread_attr_setschedparam(&ta, &sp);
    pthread_t mon;
    if (pthread_create(&mon, &ta, monitor, NULL) != 0 && pthread_create(&mon, NULL, monitor, NULL) != 0) {
        perror("pthread_create");
        return 2;
    }
    aegis_log(AEGIS_SEV_INFO,
              "aegis_resmgr2 pid %d: /dev/aegis/{status,params,audit,estop,estop_reset,cmd} shm %s (%s) %s prio %d,"
              " channel %s, estop mode %03o gid %d",
              (int)getpid(), aegis_shm2_name(), created ? "created, ESTOP latched" : "opened",
              aegis_policy_name(rt.policy), rt.priority, fixed_prio ? "FIXED_PRIORITY" : "default (client prio)",
              (unsigned)estop_mode, (int)gid);
    dispatch_context_t *ctp = dispatch_context_alloc(dpp);
    if (!ctp) return 2;
    for (;;) {
        if ((ctp = dispatch_block(ctp)) == NULL) {
            perror("dispatch_block");
            return 2;
        }
        dispatch_handler(ctp);
    }
    return 0;
}
