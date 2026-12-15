/*
 * C dynamics vs MuJoCo (contract §4.1 acceptance): for every sample row of dyn_<robot>.csv
 *   max|M - M_mj| / max|M_mj| <= 1e-4,  max|b - qfrc_bias| <= 1e-3 Nm,  max|g - g_mj| <= 1e-3 Nm,
 * plus point-Jacobian and Jdot*dq checks against central finite differences of the C kinematics.
 *
 *   test_dyn <gen3|planar2> <csv>
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "aegis_dyn.h"
#include "robot_gen3.h"
#include "robot_planar2.h"
#include "tcheck.h"

static void fd_checks(const aegis_dyn_t *d, const double *q, const double *dq) {
    const int n = d->n;
    aegis_kin_t k;
    aegis_fk(d, q, &k);
    double p_b[3], J[3][AEGIS_MAX_N];
    const int last = n - 1;
    aegis_point_b(&k, last, d->rb->probe_tip, p_b);
    aegis_point_jac(d, &k, last, p_b, J);
    const double h = 1e-6;
    double maxerr = 0;
    for (int j = 0; j < n; ++j) {
        double qp[AEGIS_MAX_N], qm[AEGIS_MAX_N], pp[3], pm[3];
        memcpy(qp, q, sizeof(double) * n); memcpy(qm, q, sizeof(double) * n);
        qp[j] += h; qm[j] -= h;
        aegis_kin_t kp, km;
        aegis_fk(d, qp, &kp); aegis_fk(d, qm, &km);
        aegis_point_b(&kp, last, d->rb->probe_tip, pp);
        aegis_point_b(&km, last, d->rb->probe_tip, pm);
        for (int a = 0; a < 3; ++a) {
            double e = fabs((pp[a] - pm[a]) / (2 * h) - J[a][j]);
            if (e > maxerr) maxerr = e;
        }
    }
    CHECK(maxerr < 1e-6, "probe Jacobian vs FD: %.3g", maxerr);
    /* Jdot*dq: d/dt (J dq) along q(t) = q + t dq with dq constant */
    double a0[3];
    aegis_point_dJdq(d, &k, dq, last, p_b, a0);
    double v[2][3];
    for (int s = 0; s < 2; ++s) {
        double qs[AEGIS_MAX_N];
        for (int j = 0; j < n; ++j) qs[j] = q[j] + (s ? h : -h) * dq[j];
        aegis_kin_t ks;
        aegis_fk(d, qs, &ks);
        double ps[3], Js[3][AEGIS_MAX_N];
        aegis_point_b(&ks, last, d->rb->probe_tip, ps);
        aegis_point_jac(d, &ks, last, ps, Js);
        for (int a = 0; a < 3; ++a) {
            v[s][a] = 0;
            for (int j = 0; j < n; ++j) v[s][a] += Js[a][j] * dq[j];
        }
    }
    double e2 = 0;
    for (int a = 0; a < 3; ++a) {
        double e = fabs((v[1][a] - v[0][a]) / (2 * h) - a0[a]);
        if (e > e2) e2 = e;
    }
    CHECK(e2 < 1e-5, "Jdot*dq vs FD: %.3g", e2);
}

int main(int argc, char **argv) {
    if (argc != 3) {
        fprintf(stderr, "usage: %s gen3|planar2 samples.csv\n", argv[0]);
        return 2;
    }
    const aegis_robot_t *rb = strcmp(argv[1], "gen3") == 0 ? &aegis_robot_gen3 : &aegis_robot_planar2;
    FILE *f = fopen(argv[2], "r");
    if (!f) {
        perror(argv[2]);
        return 2;
    }
    const int n = rb->n;
    static char line[1 << 16];
    int rows = 0;
    double worst_M = 0, worst_b = 0, worst_g = 0;
    while (fgets(line, sizeof(line), f)) {
        if (line[0] == '#') continue;
        double v[1 + 2 * AEGIS_MAX_N + AEGIS_MAX_N * AEGIS_MAX_N + 2 * AEGIS_MAX_N];
        int cnt = 0;
        char *p = line;
        while (*p && cnt < (int)(sizeof(v) / sizeof(v[0]))) {
            char *end;
            double x = strtod(p, &end);
            if (end == p) break;
            v[cnt++] = x;
            p = (*end == ',') ? end + 1 : end;
        }
        CHECK(cnt == 1 + 2 * n + n * n + 2 * n, "row %d has %d columns", rows, cnt);
        if (cnt != 1 + 2 * n + n * n + 2 * n) break;
        const double payload = v[0];
        const double *q = &v[1], *dq = &v[1 + n], *Mr = &v[1 + 2 * n], *br = &v[1 + 2 * n + n * n],
                     *gr = &v[1 + 3 * n + n * n];
        aegis_dyn_t d;
        aegis_dyn_init(&d, rb, payload);
        aegis_kin_t k;
        aegis_fk(&d, q, &k);
        double M[AEGIS_MAX_N][AEGIS_MAX_N], b[AEGIS_MAX_N], g[AEGIS_MAX_N];
        aegis_mass(&d, &k, M);
        aegis_rnea(&d, &k, dq, NULL, 1, b);
        aegis_rnea(&d, &k, NULL, NULL, 1, g);
        double mmax = 0, emax = 0, eb = 0, eg = 0;
        for (int i = 0; i < n; ++i) {
            for (int j = 0; j < n; ++j) {
                if (fabs(Mr[i * n + j]) > mmax) mmax = fabs(Mr[i * n + j]);
                if (fabs(M[i][j] - Mr[i * n + j]) > emax) emax = fabs(M[i][j] - Mr[i * n + j]);
            }
            if (fabs(b[i] - br[i]) > eb) eb = fabs(b[i] - br[i]);
            if (fabs(g[i] - gr[i]) > eg) eg = fabs(g[i] - gr[i]);
        }
        const double rel = emax / mmax;
        if (rel > worst_M) worst_M = rel;
        if (eb > worst_b) worst_b = eb;
        if (eg > worst_g) worst_g = eg;
        CHECK(rel <= 1e-4, "row %d M rel err %.3g", rows, rel);
        CHECK(eb <= 1e-3, "row %d bias err %.3g Nm", rows, eb);
        CHECK(eg <= 1e-3, "row %d gravity err %.3g Nm", rows, eg);
        if (rows < 16) fd_checks(&d, q, dq);
        ++rows;
    }
    fclose(f);
    CHECK(rows >= 200, "rows read %d", rows);
    printf("test_dyn %s: %d samples, worst rel(M)=%.3g, worst |b|=%.3g Nm, worst |g|=%.3g Nm\n", rb->name, rows,
           worst_M, worst_b, worst_g);
    TDONE("test_dyn");
}
