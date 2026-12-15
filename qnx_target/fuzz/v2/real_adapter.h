/*
 * Glue between the fuzz harnesses and qnx-core's real v2 code.
 *
 * Integrator (2026-12-15, after merging mega/qnx-core): the real stateless receive check is the header-only
 * aegis_v2_check() in qnx_target/src/v2/aegis_wire.h. It returns AEGIS_REJ_OK (-1) on accept, otherwise the reject
 * code. The QNX receive path (aegis_rx.h) calls it with the robot's n_joints and robot_id, so the adapter passes
 * the same expectations the reference uses (n = 7, robot = 2 = gen3). The exported libaegis_core aegis_v2_open()
 * calls it with (0, 0) -- "don't check" -- which is a documented difference (proto-py Q-3.1), not a fuzz target.
 * Building with AEGIS_HAVE_V2_CORE=1 (automatic when ../../shared/aegis_proto_v2.h exists) turns on V2-DIFF.
 */
#ifndef AEGIS_FUZZ_REAL_ADAPTER_H
#define AEGIS_FUZZ_REAL_ADAPTER_H

#if defined(AEGIS_HAVE_V2_CORE) && AEGIS_HAVE_V2_CORE
#include <stddef.h>
#include <stdint.h>
#include "aegis_wire.h"
static inline int real_v2_open_ok(uint8_t type, const uint8_t key[32], const uint8_t *buf, size_t len) {
    return aegis_v2_check(type, key, buf, len, 7u, 2u) == AEGIS_REJ_OK;
}
#define AEGIS_FUZZ_DIFF 1
#else
#define AEGIS_FUZZ_DIFF 0
#endif

#endif
