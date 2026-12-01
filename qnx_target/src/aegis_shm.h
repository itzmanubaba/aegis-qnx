/*
 * AEGIS-QNX shared-memory helpers: /dev/shmem/aegis_state (QNX) or
 * /dev/shm/aegis_state (Linux mock). Cold path only (start-up).
 */
#ifndef AEGIS_SHM_H
#define AEGIS_SHM_H

#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

#include "protocol.h"

/* Map an existing, initialised segment (controllers). NULL + errno on failure. */
static inline aegis_shared_state_t *aegis_shm_attach(void) {
    int fd = shm_open(AEGIS_SHM_NAME, O_RDWR, 0666);
    if (fd < 0) {
        return NULL;
    }
    void *p = mmap(NULL, sizeof(aegis_shared_state_t), PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (p == MAP_FAILED) {
        return NULL;
    }
    aegis_shared_state_t *shm = (aegis_shared_state_t *)p;
    if (shm->magic != AEGIS_SHM_MAGIC || shm->layout != AEGIS_SHM_LAYOUT) {
        munmap(p, sizeof(aegis_shared_state_t));
        errno = EPROTO;
        return NULL;
    }
    return shm;
}

/*
 * Create (or re-attach to) the segment (resource manager). Existing state is
 * preserved across a resmgr restart unless `reset` is set, so restarting the
 * resmgr never disturbs a running control loop.
 */
static inline aegis_shared_state_t *aegis_shm_create(int reset) {
    int fd = shm_open(AEGIS_SHM_NAME, O_RDWR | O_CREAT, 0666);
    if (fd < 0) {
        return NULL;
    }
    struct stat st;
    if (fstat(fd, &st) != 0) {
        close(fd);
        return NULL;
    }
    if ((size_t)st.st_size != sizeof(aegis_shared_state_t)) {
        if (ftruncate(fd, (off_t)sizeof(aegis_shared_state_t)) != 0) {
            close(fd);
            return NULL;
        }
        reset = 1;
    }
    void *p = mmap(NULL, sizeof(aegis_shared_state_t), PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (p == MAP_FAILED) {
        return NULL;
    }
    aegis_shared_state_t *shm = (aegis_shared_state_t *)p;
    if (reset || shm->magic != AEGIS_SHM_MAGIC || shm->layout != AEGIS_SHM_LAYOUT) {
        memset(shm, 0, sizeof(*shm));
        shm->layout = AEGIS_SHM_LAYOUT;
        __atomic_store_n(&shm->magic, AEGIS_SHM_MAGIC, __ATOMIC_RELEASE);
    }
    return shm;
}

/* A registered controller whose heartbeat is older than this is considered gone. */
#define AEGIS_INSTANCE_STALE_NS 100000000ULL   /* 100 ms */

/*
 * Hang fence: a primary that is alive but whose heartbeat is older than this is fenced by the
 * shadow (shadow_controller -T). The resmgr's NO ACTIVE CONTROLLER audit uses the same value
 * (aegis_resmgr -T), so the auditor never calls a gap fatal that the shadow still tolerates.
 * The timing profile in scripts/qnx_env.sh sets it: kvm 50 ms, tcg 250 ms.
 */
#define AEGIS_HANG_MS_DEFAULT   50u
#define AEGIS_HANG_MS_MIN       10u

static inline unsigned aegis_hang_ms_sane(unsigned ms) {
    return ms < AEGIS_HANG_MS_MIN ? AEGIS_HANG_MS_MIN : ms;
}

/*
 * Liveness of a registered controller pid. A terminated-but-unreaped (zombie)
 * process still answers kill(pid, 0); on the Linux mock we read /proc to treat
 * zombies as dead. On QNX the deployed stack is reaped by procnto (orphans) or by
 * the shadow's respawn worker (waitpid), so kill(pid, 0) is authoritative there.
 */
static inline int aegis_pid_alive(int32_t pid) {
    if (pid <= 0) {
        return 0;
    }
    if (kill((pid_t)pid, 0) != 0 && errno != EPERM) {
        return 0;
    }
#ifndef __QNXNTO__
    char path[48];
    snprintf(path, sizeof(path), "/proc/%d/stat", (int)pid);
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd >= 0) {
        char buf[256];
        ssize_t n = read(fd, buf, sizeof(buf) - 1);
        close(fd);
        if (n > 0) {
            buf[n] = '\0';
            const char *rp = strrchr(buf, ')');
            if (rp && rp[1] == ' ' && (rp[2] == 'Z' || rp[2] == 'X')) {
                return 0;
            }
        }
    }
#endif
    return 1;
}

/*
 * Single-instance guard: returns the pid of another *live, heart-beating*
 * controller registered in (pid_field, hb_field), or 0 if this process may register.
 */
static inline int32_t aegis_other_instance(int32_t registered_pid, uint64_t registered_hb, uint64_t now) {
    if (registered_pid <= 0 || registered_pid == (int32_t)getpid() || !aegis_pid_alive(registered_pid)) {
        return 0;
    }
    if (registered_hb == 0 || now < registered_hb || now - registered_hb > AEGIS_INSTANCE_STALE_NS) {
        return 0;
    }
    return registered_pid;
}

#endif /* AEGIS_SHM_H */
