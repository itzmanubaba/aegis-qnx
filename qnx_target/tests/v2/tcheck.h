/* Minimal test harness for the v2 C tests (host only). */
#ifndef AEGIS_TCHECK_H
#define AEGIS_TCHECK_H
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

static int g_checks, g_fail;
#define CHECK(cond, ...) do {                                                       \
        ++g_checks;                                                                 \
        if (!(cond)) {                                                              \
            ++g_fail;                                                               \
            fprintf(stderr, "FAIL %s:%d: %s :: ", __FILE__, __LINE__, #cond);       \
            fprintf(stderr, __VA_ARGS__);                                           \
            fputc('\n', stderr);                                                    \
        }                                                                           \
    } while (0)
#define CHECK_NEAR(a, b, tol, what) CHECK(fabs((double)(a) - (double)(b)) <= (tol), \
        "%s: %.9g vs %.9g (tol %.3g)", what, (double)(a), (double)(b), (double)(tol))
#define TDONE(name) do {                                                            \
        printf("%s: %d checks, %d failed\n", name, g_checks, g_fail);               \
        return g_fail ? EXIT_FAILURE : EXIT_SUCCESS;                                \
    } while (0)
#endif
