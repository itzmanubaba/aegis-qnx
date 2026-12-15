/*
 * /dev/aegis/status (aegis.status.v2, contract §4.10), /dev/aegis/params, the audit store and the strict write
 * parsers for estop / estop_reset / cmd. Shared by the QNX resmgr and the Linux mock resmgr (only the transport
 * differs), and by libaegis_core (status rendering from a snapshot).
 */
#ifndef AEGIS_STATUS2_H
#define AEGIS_STATUS2_H

#include <errno.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "aegis_json.h"
#include "aegis_sha256.h"
#include "aegis_shm2.h"

#define AEGIS_STATUS_MAX 8192
#define AEGIS_WRITE_MAX  128

#ifndef AEGIS_BUILD
#define AEGIS_BUILD "unknown"
#endif

typedef struct {
    const char *target;      /* "qnx" | "linux-mock" */
    const char *boot_id;     /* 16 hex */
    uint64_t    now_ns;
} aegis_status_ctx_t;

static inline const char *aegis_robot_name(unsigned id) {
    return id == AEGIS_V2_ROBOT_GEN3 ? "gen3" : (id == AEGIS_V2_ROBOT_PLANAR2 ? "planar2" : "unknown");
}

/* alive = exists and is not a zombie (a SIGKILLed child not yet reaped by its parent is dead for us) */
static inline int aegis_pid_alive(int pid) {
    if (pid <= 0 || (kill(pid, 0) != 0 && errno != EPERM)) return 0;
#ifndef __QNXNTO__
    char path[48], buf[256];
    snprintf(path, sizeof(path), "/proc/%d/stat", pid);
    const int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd >= 0) {
        const ssize_t n = read(fd, buf, sizeof(buf) - 1);
        close(fd);
        if (n > 0) {
            buf[n] = 0;
            const char *rp = strrchr(buf, ')');
            if (rp && rp[1] == ' ' && (rp[2] == 'Z' || rp[2] == 'X')) return 0;
        }
    }
#endif
    return 1;
}

/* liveness = driving (contract §4.9, L-04) */
static inline int aegis_ctl_fresh(const aegis_ctl_t *c, uint64_t now, uint64_t hang_ns) {
    const uint64_t t = atomic_load(&((aegis_ctl_t *)c)->tick_hb_ns);
    return t && now >= t ? (now - t) <= hang_ns : (t != 0);
}
static inline int aegis_ctl_driving(const aegis_ctl_t *c, uint64_t now, uint64_t hang_ns) {
    aegis_ctl_t *m = (aegis_ctl_t *)c;
    if (!aegis_ctl_fresh(c, now, hang_ns) || !atomic_load(&m->bound)) return 0;
    const uint64_t rx = atomic_load(&m->last_rx_ns), dr = atomic_load(&m->drive_hb_ns);
    const int rx_recent = rx && now - rx <= hang_ns;
    const int drive_recent = dr && now - dr <= hang_ns;
    return drive_recent || !rx_recent;
}

static inline void aegis_hex16(uint64_t v, char out[17]) { snprintf(out, 17, "%016llx", (unsigned long long)v); }

/* ---------------- status ---------------- */
static inline size_t aegis_status_error(char *buf, size_t cap, const char *code, uint64_t now) {
    int n = snprintf(buf, cap, "{\"schema\":\"aegis.status.v2\",\"error\":\"%s\",\"t_mono_ns\":%llu}\n", code,
                     (unsigned long long)now);
    return n > 0 && (size_t)n < cap ? (size_t)n : 0;
}

static inline size_t aegis_status_render_snap(char *buf, size_t cap, const aegis_status_ctx_t *cx,
                                              const aegis_shm2_t *shm, const aegis_snap2_t *sn) {
    aegis_shm2_t *m = (aegis_shm2_t *)shm;
    const uint64_t now = cx->now_ns;
    const uint64_t hang = AEGIS_MS_NS(AEGIS_P2_HANG_MS_DEFAULT);
    aegis_json_t jj, *j = &jj;
    aegis_json_init(j, buf, cap);
    const int n = sn->n > AEGIS_MAX_N ? AEGIS_MAX_N : sn->n;
    char hx[17];
    aegis_json_obj(j, NULL);
    aegis_json_kstr(j, "schema", "aegis.status.v2");
    aegis_json_ku64(j, "t_mono_ns", now);
    aegis_json_kstr(j, "boot_id", cx->boot_id);
    aegis_json_kstr(j, "target", cx->target);
    aegis_json_kstr(j, "build", AEGIS_BUILD);
    /* active controller's binary hash */
    const char *bsha = "";
    int active_slot = -1, standby_slot = -1;
    for (int s = 0; s < 2 && m; ++s) {
        const uint32_t role = atomic_load(&m->ctl[s].role);
        const int pid = atomic_load(&m->ctl[s].pid);
        if (role == AEGIS_CTL_ACTIVE && pid == sn->pid) active_slot = s;
        if (role == AEGIS_CTL_STANDBY && aegis_pid_alive(pid)) standby_slot = s;
    }
    if (active_slot >= 0) bsha = m->ctl[active_slot].binary_sha256;
    aegis_json_kstr(j, "binary_sha256", bsha);
    aegis_json_kstr(j, "params_hash", sn->params_hash);
    aegis_json_kstr(j, "robot", aegis_robot_name(sn->robot_id));
    aegis_json_ku64(j, "n", (uint64_t)n);
    aegis_json_kstr(j, "state", aegis_v2_state_name(sn->out.state));
    aegis_json_ku64(j, "state_code", sn->out.state);
    aegis_json_kstr(j, "role", aegis_v2_role_name(sn->role));
    aegis_json_ku64(j, "epoch", sn->epoch);
    aegis_json_kstr(j, "stop_cat", aegis_v2_stop_name(sn->out.stop_cat));
    aegis_json_arr(j, "reasons");
    for (unsigned b = 0; b < 32; ++b)
        if (sn->out.reasons & (1u << b)) aegis_json_astr(j, aegis_v2_reason_name(b));
    aegis_json_end_arr(j);

    /* controller */
    aegis_json_obj(j, "controller");
    aegis_json_ki64(j, "primary_pid", sn->pid);
    aegis_json_ki64(j, "standby_pid", standby_slot >= 0 ? atomic_load(&m->ctl[standby_slot].pid) : 0);
    uint64_t dr = active_slot >= 0 ? atomic_load(&m->ctl[active_slot].drive_hb_ns) : 0;
    aegis_json_ku64(j, "drive_hb_age_us", dr && now >= dr ? (now - dr) / 1000 : 0);
    aegis_json_ku64(j, "tick_count", sn->tick);
    aegis_json_ku64(j, "tick_hz", 500);
    const int act_ok = active_slot >= 0 && aegis_ctl_driving(&m->ctl[active_slot], now, hang);
    const int sb_ok = standby_slot >= 0 && aegis_ctl_fresh(&m->ctl[standby_slot], now, AEGIS_MS_NS(500));
    aegis_json_kstr(j, "redundancy", act_ok ? (sb_ok ? "N+1" : "SINGLE") : "NONE");
    aegis_json_obj(j, "sched");
    if (active_slot >= 0) {
        const uint32_t pol = atomic_load(&m->ctl[active_slot].policy);
        aegis_json_kstr(j, "policy", pol == 1 ? "FIFO" : pol == 2 ? "RR" : pol == 4 ? "SPORADIC" : "OTHER");
        aegis_json_ki64(j, "priority", atomic_load(&m->ctl[active_slot].prio));
        aegis_json_ku64(j, "cpu", atomic_load(&m->ctl[active_slot].cpu));
    }
    aegis_json_end_obj(j);
    aegis_json_end_obj(j);

    /* policy */
    const aegis_rx_t *rx = &sn->rx;
    aegis_json_obj(j, "policy");
    aegis_hex16(rx->pol_session, hx);
    aegis_json_kstr(j, "session", hx);
    aegis_json_ku64(j, "seq", rx->pol_seq);
    const double pol_age = rx->pol_have && now >= rx->pol_new_ns ? (double)(now - rx->pol_new_ns) * 1e-6 : -1.0;
    aegis_json_kdbl(j, "age_ms", rx->pol_have ? pol_age : 0.0, 6);
    aegis_json_kbool(j, "fresh", rx->pol_have && pol_age >= 0 && pol_age <= AEGIS_P2_WATCHDOG_MS_DEFAULT);
    char h8[9];
    snprintf(h8, sizeof(h8), "%08x", rx->pol_model_hash);
    aegis_json_kstr(j, "model_hash32", h8);
    aegis_json_arr(j, "flags");
    static const char *rfn[5] = { "VALID", "WARMING", "OOD", "SCRIPTED", "FAULT_INJECTION_ACTIVE" };
    for (int b = 0; b < 5; ++b)
        if (rx->pol_rflags & (1u << b)) aegis_json_astr(j, rfn[b]);
    aegis_json_end_arr(j);
    aegis_json_kdbl(j, "ood_score", rx->pol_ood, 6);
    aegis_json_end_obj(j);

    /* plant */
    aegis_json_obj(j, "plant");
    aegis_hex16(rx->session, hx);
    aegis_json_kstr(j, "session", hx);
    aegis_json_ku64(j, "seq", rx->plant_seq);
    aegis_json_kstr(j, "peer", sn->peer);
    aegis_json_kdbl(j, "age_ms", rx->have_state && now >= rx->last_valid_ns ? (double)(now - rx->last_valid_ns) * 1e-6 : 0.0, 6);
    aegis_json_ku64(j, "session_changes", rx->session_changes);
    aegis_json_end_obj(j);

    /* joints */
    aegis_json_obj(j, "joints");
    aegis_json_arr(j, "q");
    for (int k = 0; k < n; ++k) aegis_json_adbl(j, sn->in.q[k], 7);
    aegis_json_end_arr(j);
    aegis_json_arr(j, "dq");
    for (int k = 0; k < n; ++k) aegis_json_adbl(j, sn->in.dq[k], 7);
    aegis_json_end_arr(j);
    aegis_json_arr(j, "tau_ai");
    for (int k = 0; k < n; ++k) aegis_json_adbl(j, sn->in.tau_ai[k], 7);
    aegis_json_end_arr(j);
    aegis_json_arr(j, "tau_safe");
    for (int k = 0; k < n; ++k) aegis_json_adbl(j, sn->out.tau[k], 7);
    aegis_json_end_arr(j);
    aegis_json_arr(j, "h");
    for (int k = 0; k < n; ++k) aegis_json_adbl(j, sn->out.h_joint[k], 6);
    aegis_json_end_arr(j);
    aegis_json_arr(j, "clamp");
    for (int k = 0; k < n; ++k) aegis_json_au64(j, sn->out.clamp[k]);
    aegis_json_end_arr(j);
    aegis_json_end_obj(j);

    /* task */
    aegis_json_obj(j, "task");
    aegis_json_kdbl(j, "speed_scale", sn->out.speed_scale, 6);
    aegis_json_kdbl(j, "h_min_staff_m", sn->out.h_min_staff_m, 6);
    aegis_json_kdbl(j, "h_min_head_m", sn->out.h_min_head_m, 6);
    aegis_json_kdbl(j, "probe_force_n", sn->out.probe_force_n, 6);
    aegis_json_kdbl(j, "force_limit_n", sn->out.force_limit_n, 6);
    aegis_json_kdbl(j, "task_residual", sn->out.task_residual, 6);
    aegis_json_kdbl(j, "payload_declared_kg", sn->payload_kg, 6);
    aegis_json_end_obj(j);

    /* estop */
    aegis_json_obj(j, "estop");
    aegis_json_kbool(j, "latched", m ? (int)atomic_load(&m->estop_latched) : 1);
    aegis_json_kstr(j, "source", aegis_estop_src_name(m ? atomic_load(&m->estop_source) : AEGIS_ESTOP_SRC_BOOT));
    int armed = 0;
    if (m && atomic_load(&m->reset_armed)) {
        const uint64_t at = atomic_load(&m->reset_armed_ns);
        armed = now - at <= AEGIS_MS_NS(AEGIS_P2_RESET_ENABLE_WINDOW_MS);
    }
    aegis_json_kbool(j, "reset_armed", armed);
    aegis_json_end_obj(j);

    /* counters */
    const aegis_shield_t *sp = &sn->shield_post;
    aegis_json_obj(j, "counters");
    aegis_json_ku64(j, "ticks", sn->tick);
    aegis_json_ku64(j, "rx_ok", rx->rx_ok);
    aegis_json_ku64(j, "replies", sn->replies64);
    aegis_json_ku64(j, "clamp_events", sp->clamp_events);
    aegis_json_ku64(j, "watchdog_events", sp->watchdog_events);
    aegis_json_ku64(j, "failover_count", m ? atomic_load(&m->failover_count) : 0);
    aegis_json_ku64(j, "estop_events", m ? atomic_load(&m->estop_events) : sp->estop_events);
    aegis_json_ku64(j, "sensor_faults", sp->sensor_faults);
    aegis_json_ku64(j, "policy_faults", sp->policy_faults);
    aegis_json_ku64(j, "human_slow_events", sp->human_slow_events);
    aegis_json_ku64(j, "protective_stops", sp->protective_stops);
    aegis_json_ku64(j, "force_limit_events", sp->force_limit_events);
    aegis_json_ku64(j, "infeasible_ticks", sp->infeasible_ticks);
    aegis_json_ku64(j, "recoveries", sp->recoveries);
    aegis_json_ku64(j, "deadline_misses", sn->deadline_misses);
    aegis_json_ku64(j, "max_jitter_us", sn->max_jitter_us);
    aegis_json_ku64(j, "limit_violations", sp->limit_violations);
    aegis_json_ku64(j, "lockstep_checks", m ? atomic_load(&m->lockstep_checks) : 0);
    aegis_json_ku64(j, "lockstep_mismatch", m ? atomic_load(&m->lockstep_mismatch) : 0);
    aegis_json_ku64(j, "clamp_ticks", sp->clamp_ticks);
    aegis_json_ku64(j, "overruns", sn->overruns);
    aegis_json_ku64(j, "send_errors", sn->send_errors);
    aegis_json_ku64(j, "respawns", m ? atomic_load(&m->respawns) : 0);
    aegis_json_end_obj(j);
    {
        static const uint64_t edges[7] = AEGIS_HIST_EDGES_US;
        aegis_json_obj(j, "timing");
        aegis_json_arr(j, "edges_us");
        for (int b = 0; b < 7; ++b) aegis_json_au64(j, edges[b]);
        aegis_json_end_arr(j);
        aegis_json_arr(j, "release_lateness_hist");
        for (int b = 0; b < 8; ++b) aegis_json_au64(j, sn->lat_hist[b]);
        aegis_json_end_arr(j);
        aegis_json_arr(j, "exec_time_hist");
        for (int b = 0; b < 8; ++b) aegis_json_au64(j, sn->exec_hist[b]);
        aegis_json_end_arr(j);
        aegis_json_ku64(j, "exec_max_us", sn->exec_max_us);
        aegis_json_end_obj(j);
    }

    aegis_json_obj(j, "rejects");
    for (int k = 0; k < AEGIS_REJ_COUNT; ++k) aegis_json_ku64(j, aegis_v2_reject_name(k), rx->rejects[k]);
    aegis_json_end_obj(j);

    aegis_json_obj(j, "keys");
    static const char *kn[4] = { "plant", "policy", "cmd", "estop" };
    for (int k = 0; k < 4; ++k) {
        char fp[9];
        memcpy(fp, sn->key_fp[k], 8);
        fp[8] = 0;
        aegis_json_kstr(j, kn[k], fp);
    }
    aegis_json_end_obj(j);
    const int invalid = j->data_invalid;
    aegis_json_kbool(j, "data_invalid", invalid);
    aegis_json_end_obj(j);
    aegis_json_s(j, "\n");
    if (j->overflow) return aegis_status_error(buf, cap, "status_overflow", now);
    return j->len;
}

static inline size_t aegis_status_render(char *buf, size_t cap, const aegis_status_ctx_t *cx, const aegis_shm2_t *shm) {
    aegis_snap2_t sn;
    if (!shm) return aegis_status_error(buf, cap, "no_shm", cx->now_ns);
    if (!aegis_snap2_read(shm, &sn, 8)) {
        return aegis_status_error(buf, cap, atomic_load(&((aegis_shm2_t *)shm)->snap_seq) ? "snapshot_busy" : "no_snapshot",
                                  cx->now_ns);
    }
    return aegis_status_render_snap(buf, cap, cx, shm, &sn);
}

/* ---------------- params ---------------- */
static inline void aegis_params_hash(const aegis_params_block_t *p, char out[17]) {
    uint8_t d[32];
    aegis_sha256(p, sizeof(*p), d);
    aegis_hex(d, 8, out);
}

static inline size_t aegis_params_render(char *buf, size_t cap, const aegis_params_block_t *p) {
    aegis_json_t jj, *j = &jj;
    aegis_json_init(j, buf, cap);
    char h[17];
    aegis_params_hash(p, h);
    const int n = p->n;
    aegis_json_obj(j, NULL);
    aegis_json_kstr(j, "schema", "aegis.params.v2");
    aegis_json_kstr(j, "params_hash", h);
    aegis_json_kstr(j, "robot", aegis_robot_name(p->robot_id));
    aegis_json_ku64(j, "n", (uint64_t)n);
    aegis_json_kbool(j, "lie_ff", p->lie_ff);
    aegis_json_kdbl(j, "dt_s", p->dt_s, 9);
    aegis_json_kdbl(j, "latency_s", p->latency_s, 9);
    aegis_json_kdbl(j, "t_eff_s", p->t_eff_s, 9);
    aegis_json_kdbl(j, "watchdog_s", p->watchdog_s, 9);
    aegis_json_kdbl(j, "delta", p->delta, 9);
    aegis_json_kdbl(j, "payload_declared_kg", p->payload_declared_kg, 9);
#define AEGIS_PARR(name)                                              \
    aegis_json_arr(j, #name);                                         \
    for (int k = 0; k < n; ++k) aegis_json_adbl(j, p->name[k], 12);   \
    aegis_json_end_arr(j);
    AEGIS_PARR(q_min) AEGIS_PARR(q_max) AEGIS_PARR(dq_max) AEGIS_PARR(tau_max) AEGIS_PARR(a_brake) AEGIS_PARR(e_tau)
    AEGIS_PARR(kp) AEGIS_PARR(kd)
#undef AEGIS_PARR
    aegis_json_kdbl(j, "t_t_s", p->t_t_s, 9);
    aegis_json_kdbl(j, "d_min_head_m", p->d_min_head_m, 9);
    aegis_json_kdbl(j, "d_min_body_m", p->d_min_body_m, 9);
    aegis_json_kdbl(j, "d_min_probe_ok_m", p->d_min_probe_ok_m, 9);
    aegis_json_kdbl(j, "d_stop_m", p->d_stop_m, 9);
    aegis_json_kdbl(j, "d_slow_m", p->d_slow_m, 9);
    aegis_json_kdbl(j, "t_stop_s", p->t_stop_s, 9);
    aegis_json_kdbl(j, "f_soft_n", p->f_soft_n, 9);
    aegis_json_kdbl(j, "f_hard_n", p->f_hard_n, 9);
    aegis_json_kdbl(j, "k_f", p->k_f, 9);
    aegis_json_kdbl(j, "t_s_s", p->t_s_s, 9);
    aegis_json_kdbl(j, "recovery_ramp_s", p->recovery_ramp_s, 9);
    aegis_json_kstr(j, "note", "DV = design values from the contract; not standard limits");
    aegis_json_end_obj(j);
    aegis_json_s(j, "\n");
    return j->overflow ? 0 : j->len;
}

/* ---------------- strict write parsing ---------------- */
typedef enum {
    AEGIS_CMD_NONE = 0,
    AEGIS_CMD_RESPAWN,
    AEGIS_CMD_RESET_COUNTERS,
    AEGIS_CMD_HANDBACK,
    AEGIS_CMD_MARK,
    AEGIS_CMD_PAYLOAD,
    AEGIS_CMD_LOG_LEVEL
} aegis_cmd_kind_t;

typedef struct {
    aegis_cmd_kind_t kind;
    char             tok[33];
    double           kg;
    int              level;
} aegis_cmd_t;

/* copy a write into a NUL-terminated line: bounded, no embedded NUL, at most one trailing '\n' (or "\r\n") */
static inline int aegis_write_line(const char *data, size_t len, char out[AEGIS_WRITE_MAX + 1]) {
    if (len == 0 || len > AEGIS_WRITE_MAX) return -EINVAL;
    if (memchr(data, 0, len)) return -EINVAL;
    size_t n = len;
    if (n && data[n - 1] == '\n') --n;
    if (n && data[n - 1] == '\r') --n;
    if (n == 0) return -EINVAL;
    memcpy(out, data, n);
    out[n] = 0;
    for (size_t i = 0; i < n; ++i)
        if ((unsigned char)out[i] < 0x20 || (unsigned char)out[i] > 0x7e) return -EINVAL;
    return (int)n;
}

static inline int aegis_parse_estop(const char *data, size_t len) {
    char l[AEGIS_WRITE_MAX + 1];
    if (aegis_write_line(data, len, l) < 0) return -EINVAL;
    return (strcmp(l, "1") == 0 || strcmp(l, "LATCH") == 0) ? 0 : -EINVAL;
}

/* returns 1 RESET, 2 ENABLE, -EINVAL otherwise */
static inline int aegis_parse_estop_reset(const char *data, size_t len) {
    char l[AEGIS_WRITE_MAX + 1];
    if (aegis_write_line(data, len, l) < 0) return -EINVAL;
    if (strcmp(l, "RESET") == 0) return 1;
    if (strcmp(l, "ENABLE") == 0) return 2;
    return -EINVAL;
}

/* strict non-negative decimal: digits [ '.' digits ], at most 9 fraction digits */
static inline int aegis_parse_decimal(const char *s, double *out) {
    double v = 0.0;
    int digits = 0;
    const char *p = s;
    while (*p >= '0' && *p <= '9') {
        v = v * 10.0 + (*p - '0');
        ++p;
        if (++digits > 6) return -1;
    }
    if (*p == '.') {
        ++p;
        double sc = 0.1;
        int fd = 0;
        while (*p >= '0' && *p <= '9') {
            v += (*p - '0') * sc;
            sc *= 0.1;
            ++p;
            if (++fd > 9) return -1;
        }
        if (fd == 0) return -1;
    }
    if (*p != 0 || digits == 0) return -1;
    *out = v;
    return 0;
}

static inline int aegis_parse_cmd(const char *data, size_t len, aegis_cmd_t *c) {
    char l[AEGIS_WRITE_MAX + 1];
    memset(c, 0, sizeof(*c));
    if (aegis_write_line(data, len, l) < 0) return -EINVAL;
    if (strcmp(l, "RESPAWN") == 0) c->kind = AEGIS_CMD_RESPAWN;
    else if (strcmp(l, "RESET_COUNTERS") == 0) c->kind = AEGIS_CMD_RESET_COUNTERS;
    else if (strcmp(l, "HANDBACK") == 0) c->kind = AEGIS_CMD_HANDBACK;
    else if (strncmp(l, "MARK ", 5) == 0) {
        const char *t = l + 5;
        const size_t n = strlen(t);
        if (n < 1 || n > 32) return -EINVAL;
        for (size_t i = 0; i < n; ++i) {
            const char ch = t[i];
            if (!((ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9') || ch == '_' ||
                  ch == '-'))
                return -EINVAL;
        }
        memcpy(c->tok, t, n + 1);
        c->kind = AEGIS_CMD_MARK;
    } else if (strncmp(l, "PAYLOAD ", 8) == 0) {
        double kg;
        if (aegis_parse_decimal(l + 8, &kg) != 0 || !(kg >= 0.0 && kg <= 2.0)) return -EINVAL;
        c->kg = kg;
        c->kind = AEGIS_CMD_PAYLOAD;
    } else if (strncmp(l, "LOG_LEVEL ", 10) == 0) {
        const char *t = l + 10;
        if (!(t[0] >= '0' && t[0] <= '3' && t[1] == 0)) return -EINVAL;
        c->level = t[0] - '0';
        c->kind = AEGIS_CMD_LOG_LEVEL;
    } else {
        return -EINVAL;
    }
    return 0;
}

/* apply (resmgr side). Returns 0 or -errno. evbuf receives an audit text (may be empty). */
static inline int aegis_apply_estop(aegis_shm2_t *s, unsigned source) {
    const uint32_t was = atomic_exchange(&s->estop_latched, 1u);
    if (!was) {
        atomic_store(&s->estop_source, source);
        atomic_fetch_add(&s->estop_events, 1);
    }
    atomic_store(&s->reset_armed, 0u);
    return 0;
}

static inline int aegis_apply_estop_reset(aegis_shm2_t *s, int step, uint64_t now) {
    if (!atomic_load(&s->estop_latched)) return -EINVAL;    /* nothing to reset */
    if (step == 1) {
        atomic_store(&s->reset_armed_ns, now);
        atomic_store(&s->reset_armed, 1u);
        return 0;
    }
    if (step == 2) {
        if (!atomic_load(&s->reset_armed)) return -EINVAL;
        const uint64_t at = atomic_load(&s->reset_armed_ns);
        atomic_store(&s->reset_armed, 0u);
        if (now - at > AEGIS_MS_NS(AEGIS_P2_RESET_ENABLE_WINDOW_MS)) return -ETIMEDOUT;
        atomic_store(&s->estop_source, AEGIS_ESTOP_SRC_NONE);
        atomic_store(&s->estop_latched, 0u);
        return 0;
    }
    return -EINVAL;
}

static inline int aegis_apply_cmd(aegis_shm2_t *s, const aegis_cmd_t *c) {
    switch (c->kind) {
    case AEGIS_CMD_RESPAWN: atomic_fetch_add(&s->respawn_req, 1); return 0;
    case AEGIS_CMD_RESET_COUNTERS: atomic_fetch_add(&s->reset_counters_seq, 1); return 0;
    case AEGIS_CMD_HANDBACK: atomic_fetch_add(&s->handback_req, 1); return 0;
    case AEGIS_CMD_MARK:
        snprintf(s->mark, sizeof(s->mark), "%s", c->tok);
        atomic_fetch_add(&s->mark_seq, 1);
        return 0;
    case AEGIS_CMD_PAYLOAD: {
        uint64_t b;
        memcpy(&b, &c->kg, sizeof(b));
        atomic_store(&s->payload_bits, b);
        atomic_fetch_add(&s->payload_seq, 1);
        return 0;
    }
    case AEGIS_CMD_LOG_LEVEL: atomic_store(&s->log_level, (uint32_t)c->level); return 0;
    default: return -EINVAL;
    }
}

/* ---------------- audit store (resmgr) ---------------- */
#define AEGIS_AUDIT_CRIT_MAX 256
#define AEGIS_AUDIT_RECENT   512

typedef struct {
    uint64_t seq;
    uint64_t t_ns;
    uint32_t level;
    uint32_t code;
    int32_t  pid;
    uint8_t  source;   /* 0 primary, 1 shadow, 2 resmgr */
    char     text[96];
} aegis_audit_ev_t;

typedef struct {
    aegis_audit_ev_t crit[AEGIS_AUDIT_CRIT_MAX];   /* CRITICAL: never evicted */
    uint32_t         n_crit;
    uint64_t         crit_dropped;                 /* beyond capacity (counted, never silent) */
    aegis_audit_ev_t recent[AEGIS_AUDIT_RECENT];   /* ring of non-critical */
    uint64_t         n_recent;
    uint64_t         next_seq;
    uint64_t         ring_seen[2];
    uint64_t         ring_lost[2];
} aegis_audit_t;

static inline void aegis_audit_add(aegis_audit_t *a, uint8_t source, uint32_t level, uint32_t code, int pid,
                                   uint64_t t_ns, const char *text) {
    aegis_audit_ev_t e;
    memset(&e, 0, sizeof(e));
    e.seq = ++a->next_seq;
    e.t_ns = t_ns;
    e.level = level;
    e.code = code;
    e.pid = pid;
    e.source = source;
    snprintf(e.text, sizeof(e.text), "%s", text);
    if (level >= AEGIS_LVL_CRITICAL) {
        if (a->n_crit < AEGIS_AUDIT_CRIT_MAX) a->crit[a->n_crit++] = e;
        else a->crit_dropped++;
    } else {
        a->recent[a->n_recent++ % AEGIS_AUDIT_RECENT] = e;
    }
}

/* pull new controller events out of the shm rings */
static inline void aegis_audit_pull(aegis_audit_t *a, const aegis_shm2_t *s) {
    for (int r = 0; r < 2; ++r) {
        const uint64_t head = atomic_load(&((aegis_shm2_t *)s)->ring[r].head);
        uint64_t k = a->ring_seen[r] + 1;
        if (head > AEGIS_RING2_N && k + AEGIS_RING2_N <= head) {
            a->ring_lost[r] += head - AEGIS_RING2_N + 1 - k;
            k = head - AEGIS_RING2_N + 1;
        }
        for (; k <= head; ++k) {
            aegis_ev2_t ev;
            if (aegis_ev2_get(s, r, k, &ev)) aegis_audit_add(a, (uint8_t)r, ev.level, ev.code, ev.pid, ev.t_ns, ev.text);
            else a->ring_lost[r]++;
        }
        a->ring_seen[r] = head;
    }
}

static inline const char *aegis_lvl_name(uint32_t l) {
    return l == AEGIS_LVL_CRITICAL ? "CRITICAL" : (l == AEGIS_LVL_WARN ? "WARN" : "INFO");
}

static inline void aegis_audit_line(aegis_json_t *j, const aegis_audit_ev_t *e) {
    static const char *src[3] = { "primary", "shadow", "resmgr" };
    j->need_comma = 0;
    aegis_json_obj(j, NULL);
    aegis_json_ku64(j, "seq", e->seq);
    aegis_json_ku64(j, "t_mono_ns", e->t_ns);
    aegis_json_kstr(j, "level", aegis_lvl_name(e->level));
    aegis_json_kstr(j, "source", src[e->source < 3 ? e->source : 2]);
    aegis_json_ki64(j, "pid", e->pid);
    aegis_json_ku64(j, "code", e->code);
    aegis_json_kstr(j, "text", e->text);
    aegis_json_end_obj(j);
    aegis_json_s(j, "\n");
}

/* render: all CRITICAL entries first (never evicted), then the most recent others, oldest first; bounded */
static inline size_t aegis_audit_render(const aegis_audit_t *a, char *buf, size_t cap) {
    aegis_json_t jj, *j = &jj;
    aegis_json_init(j, buf, cap);
    for (uint32_t i = 0; i < a->n_crit; ++i) aegis_audit_line(j, &a->crit[i]);
    if (a->crit_dropped) {
        aegis_json_f(j, "{\"level\":\"CRITICAL\",\"source\":\"resmgr\",\"text\":\"%llu critical entries beyond capacity\"}\n",
                     (unsigned long long)a->crit_dropped);
    }
    const uint64_t cnt = a->n_recent < AEGIS_AUDIT_RECENT ? a->n_recent : AEGIS_AUDIT_RECENT;
    for (uint64_t i = a->n_recent - cnt; i < a->n_recent; ++i) {
        const size_t before = j->len;
        aegis_audit_line(j, &a->recent[i % AEGIS_AUDIT_RECENT]);
        if (j->overflow) {
            j->overflow = 0;
            j->len = before;
            j->buf[before] = 0;
            break;
        }
    }
    return j->len;
}

/* ---------------- resmgr-side monitor (NO ACTIVE CONTROLLER / REDUNDANCY_LOST, L-04 / L-14) ---------------- */
typedef struct {
    int      init;
    int      no_active;          /* currently reported */
    int      redundancy_lost;
    uint64_t no_active_since;
    uint64_t sb_missing_since;
    uint64_t failovers;
    uint32_t estop;
} aegis_monitor_t;

static inline void aegis_monitor_poll(aegis_monitor_t *mo, aegis_audit_t *a, aegis_shm2_t *s, uint64_t now) {
    const uint64_t hang = AEGIS_MS_NS(AEGIS_P2_HANG_MS_DEFAULT);
    int active_ok = 0, standby_ok = 0, any_active = 0;
    for (int k = 0; k < 2; ++k) {
        const int pid = atomic_load(&s->ctl[k].pid);
        const uint32_t role = atomic_load(&s->ctl[k].role);
        if (!aegis_pid_alive(pid)) continue;
        if (role == AEGIS_CTL_ACTIVE) {
            any_active = 1;
            if (aegis_ctl_driving(&s->ctl[k], now, hang)) active_ok = 1;
        }
        if (role == AEGIS_CTL_STANDBY && aegis_ctl_fresh(&s->ctl[k], now, AEGIS_MS_NS(500))) standby_ok = 1;
    }
    char t[96];
    if (!mo->init) {
        mo->init = 1;
        mo->failovers = atomic_load(&s->failover_count);
        mo->estop = atomic_load(&s->estop_latched);
        mo->no_active_since = now;
        mo->sb_missing_since = now;
        aegis_audit_add(a, 2, AEGIS_LVL_INFO, 100, (int)getpid(), now, mo->estop ? "resmgr online; ESTOP latched (fresh segment or carried over)" : "resmgr online");
    }
    if (!active_ok) {
        if (!mo->no_active && now - mo->no_active_since > AEGIS_MS_NS(100)) {
            mo->no_active = 1;
            snprintf(t, sizeof(t), "NO ACTIVE CONTROLLER: nothing is driving (%s)", any_active ? "active not driving" : "no active");
            aegis_audit_add(a, 2, AEGIS_LVL_CRITICAL, 101, (int)getpid(), now, t);
        }
    } else {
        mo->no_active_since = now;
        if (mo->no_active) {
            mo->no_active = 0;
            aegis_audit_add(a, 2, AEGIS_LVL_INFO, 102, (int)getpid(), now, "active controller driving again");
        }
    }
    if (!standby_ok) {
        if (!mo->redundancy_lost && now - mo->sb_missing_since > AEGIS_MS_NS(1500)) {
            mo->redundancy_lost = 1;
            aegis_audit_add(a, 2, AEGIS_LVL_CRITICAL, 103, (int)getpid(), now, "REDUNDANCY_LOST: no healthy standby");
        }
    } else {
        mo->sb_missing_since = now;
        if (mo->redundancy_lost) {
            mo->redundancy_lost = 0;
            aegis_audit_add(a, 2, AEGIS_LVL_INFO, 104, (int)getpid(), now, "redundancy restored (N+1)");
        }
    }
    const uint64_t fo = atomic_load(&s->failover_count);
    if (fo > mo->failovers) {
        snprintf(t, sizeof(t), "failover_count %llu -> %llu", (unsigned long long)mo->failovers, (unsigned long long)fo);
        aegis_audit_add(a, 2, AEGIS_LVL_WARN, 105, (int)getpid(), now, t);
    }
    mo->failovers = fo;
    const uint32_t es = atomic_load(&s->estop_latched);
    if (es != mo->estop) {
        snprintf(t, sizeof(t), es ? "ESTOP latched (source %s)" : "ESTOP cleared (RESET+ENABLE)",
                 aegis_estop_src_name(atomic_load(&s->estop_source)));
        aegis_audit_add(a, 2, es ? AEGIS_LVL_CRITICAL : AEGIS_LVL_WARN, 106, (int)getpid(), now, t);
        mo->estop = es;
    }
}

#endif /* AEGIS_STATUS2_H */
