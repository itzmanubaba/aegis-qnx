/*
 * Glue between the fuzz harnesses and qnx-core's real v2 code (libaegis_core / shared/aegis_proto_v2.h).
 *
 * The real API did not exist on mega-cook when these harnesses were written (2026-12-15). The calls
 * below follow CONTRACT §9 qnx-core literally ("aegis_v2_open(type, key, buf, len, out*)"); the exact
 * C prototypes are UNVERIFIED. Building with AEGIS_HAVE_V2_CORE=1 (run.sh does this automatically when
 * ../../shared/aegis_proto_v2.h exists) turns on the differential oracles; if the prototypes differ,
 * adjust only this file.
 */
#ifndef AEGIS_FUZZ_REAL_ADAPTER_H
#define AEGIS_FUZZ_REAL_ADAPTER_H

#if defined(AEGIS_HAVE_V2_CORE) && AEGIS_HAVE_V2_CORE
#include "aegis_proto_v2.h"
#include <stddef.h>
#include <stdint.h>
/* Contract §9: int aegis_v2_open(type, key, buf, len, out*) -> 0 accept, non-zero reject reason. */
int aegis_v2_open(uint8_t type, const uint8_t *key, const uint8_t *buf, size_t len, void *out);
static inline int real_v2_open_ok(uint8_t type, const uint8_t key[32], const uint8_t *buf, size_t len) {
    static uint8_t out[4096];
    return aegis_v2_open(type, key, buf, len, out) == 0;
}
#define AEGIS_FUZZ_DIFF 1
#else
#define AEGIS_FUZZ_DIFF 0
#endif

#endif
