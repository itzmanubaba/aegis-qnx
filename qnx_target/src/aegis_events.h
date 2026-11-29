/* AEGIS-QNX slog2 / audit event codes (stable; listed in codelab/CODELAB.md). */
#ifndef AEGIS_EVENTS_H
#define AEGIS_EVENTS_H

/* slog2 event codes (stable; documented in codelab) */
enum {
    AEGIS_EV_START          = 1,
    AEGIS_EV_SCHED          = 2,
    AEGIS_EV_PORT_BOUND     = 3,
    AEGIS_EV_PORT_WAIT      = 4,
    AEGIS_EV_CBF_CLAMP      = 20,
    AEGIS_EV_WATCHDOG       = 30,
    AEGIS_EV_WATCHDOG_CLEAR = 31,
    AEGIS_EV_ESTOP          = 40,
    AEGIS_EV_ESTOP_CLEAR    = 41,
    AEGIS_EV_CRC_REJECT     = 50,
    AEGIS_EV_LIMIT_VIOLATE  = 60,
    AEGIS_EV_COUNTERS_RESET = 70,
    AEGIS_EV_RESMGR_CMD     = 100,
    AEGIS_EV_FAILOVER       = 200,
    AEGIS_EV_FENCE_KILL     = 201,
    AEGIS_EV_RESPAWN        = 210,
    AEGIS_EV_RESPAWN_FAIL   = 211,
    AEGIS_EV_HANDOVER       = 220,
    AEGIS_EV_LOCKSTEP_DIFF  = 230,
    AEGIS_EV_NO_CONTROLLER  = 250
};

#endif /* AEGIS_EVENTS_H */
