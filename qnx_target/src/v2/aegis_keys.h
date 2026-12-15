/*
 * Key files (contract §3.2): <keydir>/{plant,policy,cmd,estop}.key, exactly 32 bytes, regular file (no symlink),
 * owned by us, no group/other permission bits; the directory has no group/other bits either.
 * Only fingerprints (first 8 hex of sha256) are ever logged or published.
 */
#ifndef AEGIS_KEYS_H
#define AEGIS_KEYS_H

#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "aegis_sha256.h"

static inline int aegis_key_load(const char *dir, const char *name, uint8_t out[32], char *err, size_t errlen) {
    struct stat st;
    if (stat(dir, &st) != 0 || !S_ISDIR(st.st_mode)) {
        snprintf(err, errlen, "key dir %.200s: %s", dir, errno ? strerror(errno) : "not a directory");
        return -1;
    }
    if ((st.st_mode & 077) != 0) {
        snprintf(err, errlen, "key dir %.200s has mode %03o (need 0700)", dir, (unsigned)(st.st_mode & 0777));
        return -1;
    }
    char path[512];
    if (strlen(dir) > 400 || strlen(name) > 32) {
        snprintf(err, errlen, "key path too long");
        return -1;
    }
    snprintf(path, sizeof(path), "%.400s/%.32s.key", dir, name);
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) {
        snprintf(err, errlen, "%.200s: %s", path, strerror(errno));
        return -1;
    }
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
        snprintf(err, errlen, "%.200s: not a regular file", path);
        close(fd);
        return -1;
    }
    if ((st.st_mode & 077) != 0 || st.st_uid != geteuid()) {
        snprintf(err, errlen, "%.200s: mode %03o uid %d (need 0600, owned by uid %d)", path,
                 (unsigned)(st.st_mode & 0777), (int)st.st_uid, (int)geteuid());
        close(fd);
        return -1;
    }
    if (st.st_size != 32) {
        snprintf(err, errlen, "%.200s: %lld bytes (need exactly 32)", path, (long long)st.st_size);
        close(fd);
        return -1;
    }
    ssize_t n = read(fd, out, 32);
    close(fd);
    if (n != 32) {
        snprintf(err, errlen, "%.200s: short read", path);
        return -1;
    }
    return 0;
}

#endif /* AEGIS_KEYS_H */
