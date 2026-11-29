/*
 * AEGIS-QNX OS layer.
 *
 * On QNX OS 8.0 (__QNXNTO__) this header only pulls in the native headers:
 * every QNX API call in safety_supervisor.c / shadow_controller.c is the real one.
 *
 * On any other OS it provides a *test-only* Linux shim (linux_qnx_shim.h) so the
 * very same control sources can be exercised by host unit / mock-target tests.
 * The shim is never used for, and never presented as, QNX evidence.
 */
#ifndef AEGIS_OS_H
#define AEGIS_OS_H

#ifdef __QNXNTO__
#include <sys/neutrino.h>
#include <sys/siginfo.h>
#include <sys/slog2.h>
#define AEGIS_PLATFORM_NAME "QNX OS 8.0"
#define AEGIS_IS_QNX 1
#else
#include "linux_qnx_shim.h"
#define AEGIS_PLATFORM_NAME "Linux mock target (QNX API shim, test only)"
#define AEGIS_IS_QNX 0
#endif

#endif /* AEGIS_OS_H */
