/*
 * QNX-side rigid-body dynamics for a serial hinge chain (contract §4.1).
 *   forward kinematics, M(q) (Jacobian/CRBA form + armature), RNEA bias b(q,dq) = C(q,dq)dq + g(q),
 *   gravity g(q), point Jacobians and the velocity-product acceleration Jdot*dq of any point.
 * Base frame B (robot base link). Heap-free, fixed loops bounded by AEGIS_MAX_N, double precision.
 * Verified against MuJoCo 4.1 samples (tests/v2/test_dyn.c): rel. error of M <= 1e-4, |b| <= 1e-3 Nm.
 */
#ifndef AEGIS_DYN_H
#define AEGIS_DYN_H

#include <math.h>
#include <string.h>

#include "aegis_robot.h"

typedef struct {
    const aegis_robot_t *rb;
    int          n;
    double       payload_kg;          /* declared payload merged into the last link */
    aegis_link_t lk[AEGIS_MAX_N];     /* effective links (payload merged) */
    double       Rfix[AEGIS_MAX_N][3][3];
} aegis_dyn_t;

typedef struct {
    double R[AEGIS_MAX_N][3][3];   /* link frame orientation in B (after the joint rotation) */
    double o[AEGIS_MAX_N][3];      /* joint origin in B */
    double z[AEGIS_MAX_N][3];      /* joint axis in B */
    double c[AEGIS_MAX_N][3];      /* COM in B */
} aegis_kin_t;

/* ---------- small vector helpers ---------- */
static inline void aegis_v3_cross(const double a[3], const double b[3], double o[3]) {
    double t0 = a[1] * b[2] - a[2] * b[1], t1 = a[2] * b[0] - a[0] * b[2], t2 = a[0] * b[1] - a[1] * b[0];
    o[0] = t0; o[1] = t1; o[2] = t2;
}
static inline double aegis_v3_dot(const double a[3], const double b[3]) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }
static inline void aegis_m3_v(const double R[3][3], const double v[3], double o[3]) {
    double t[3];
    for (int i = 0; i < 3; ++i) t[i] = R[i][0] * v[0] + R[i][1] * v[1] + R[i][2] * v[2];
    o[0] = t[0]; o[1] = t[1]; o[2] = t[2];
}
static inline void aegis_m3_tv(const double R[3][3], const double v[3], double o[3]) {
    double t[3];
    for (int i = 0; i < 3; ++i) t[i] = R[0][i] * v[0] + R[1][i] * v[1] + R[2][i] * v[2];
    o[0] = t[0]; o[1] = t[1]; o[2] = t[2];
}
static inline void aegis_m3_mul(const double A[3][3], const double B[3][3], double O[3][3]) {
    double T[3][3];
    for (int i = 0; i < 3; ++i)
        for (int j = 0; j < 3; ++j) T[i][j] = A[i][0] * B[0][j] + A[i][1] * B[1][j] + A[i][2] * B[2][j];
    memcpy(O, T, sizeof(T));
}
static inline void aegis_quat_mat(const double q[4], double R[3][3]) {
    double w = q[0], x = q[1], y = q[2], z = q[3];
    double nrm = sqrt(w * w + x * x + y * y + z * z);
    if (nrm > 0) { w /= nrm; x /= nrm; y /= nrm; z /= nrm; }
    R[0][0] = 1 - 2 * (y * y + z * z); R[0][1] = 2 * (x * y - w * z); R[0][2] = 2 * (x * z + w * y);
    R[1][0] = 2 * (x * y + w * z); R[1][1] = 1 - 2 * (x * x + z * z); R[1][2] = 2 * (y * z - w * x);
    R[2][0] = 2 * (x * z - w * y); R[2][1] = 2 * (y * z + w * x); R[2][2] = 1 - 2 * (x * x + y * y);
}
/* Rodrigues rotation about unit axis a by angle t */
static inline void aegis_axis_angle(const double a[3], double t, double R[3][3]) {
    double c = cos(t), s = sin(t), v = 1 - c;
    double x = a[0], y = a[1], z = a[2];
    R[0][0] = c + x * x * v;     R[0][1] = x * y * v - z * s; R[0][2] = x * z * v + y * s;
    R[1][0] = y * x * v + z * s; R[1][1] = c + y * y * v;     R[1][2] = y * z * v - x * s;
    R[2][0] = z * x * v - y * s; R[2][1] = z * y * v + x * s; R[2][2] = c + z * z * v;
}
static inline void aegis_inertia_mat(const double in[6], double I[3][3]) {
    I[0][0] = in[0]; I[1][1] = in[1]; I[2][2] = in[2];
    I[0][1] = I[1][0] = in[3]; I[0][2] = I[2][0] = in[4]; I[1][2] = I[2][1] = in[5];
}

/* (Re)build effective links with a declared payload point mass at payload_site. Cold path. */
static inline void aegis_dyn_init(aegis_dyn_t *d, const aegis_robot_t *rb, double payload_kg) {
    memset(d, 0, sizeof(*d));
    d->rb = rb;
    d->n = rb->n;
    if (!(payload_kg >= 0.0) || payload_kg > 2.0) {
        payload_kg = 0.0;
    }
    d->payload_kg = payload_kg;
    for (int i = 0; i < rb->n; ++i) {
        d->lk[i] = rb->links[i];
        aegis_quat_mat(rb->links[i].quat, d->Rfix[i]);
    }
    if (payload_kg > 0.0) {
        aegis_link_t *L = &d->lk[rb->n - 1];
        double m0 = L->mass, m1 = payload_kg, M = m0 + m1;
        double c[3], r0[3], r1[3];
        for (int k = 0; k < 3; ++k) {
            c[k] = (m0 * L->com[k] + m1 * rb->payload_site[k]) / M;
            r0[k] = L->com[k] - c[k];
            r1[k] = rb->payload_site[k] - c[k];
        }
        double I[3][3];
        aegis_inertia_mat(L->inertia, I);
        for (int a = 0; a < 3; ++a) {
            for (int b = 0; b < 3; ++b) {
                double dd = (a == b) ? 1.0 : 0.0;
                I[a][b] += m0 * (aegis_v3_dot(r0, r0) * dd - r0[a] * r0[b]) +
                           m1 * (aegis_v3_dot(r1, r1) * dd - r1[a] * r1[b]);
            }
        }
        L->mass = M;
        memcpy(L->com, c, sizeof(c));
        L->inertia[0] = I[0][0]; L->inertia[1] = I[1][1]; L->inertia[2] = I[2][2];
        L->inertia[3] = I[0][1]; L->inertia[4] = I[0][2]; L->inertia[5] = I[1][2];
    }
}

static inline void aegis_fk(const aegis_dyn_t *d, const double *q, aegis_kin_t *k) {
    double Rp[3][3] = { { 1, 0, 0 }, { 0, 1, 0 }, { 0, 0, 1 } };
    double op[3] = { 0, 0, 0 };
    for (int i = 0; i < d->n; ++i) {
        double t[3], Rj[3][3], Rb[3][3];
        aegis_m3_v(Rp, d->lk[i].pos, t);
        for (int a = 0; a < 3; ++a) k->o[i][a] = op[a] + t[a];
        aegis_m3_mul(Rp, d->Rfix[i], Rb);               /* frame before joint rotation */
        aegis_axis_angle(d->lk[i].axis, q[i], Rj);
        aegis_m3_mul(Rb, Rj, k->R[i]);
        aegis_m3_v(k->R[i], d->lk[i].axis, k->z[i]);    /* axis is invariant under its own rotation */
        aegis_m3_v(k->R[i], d->lk[i].com, t);
        for (int a = 0; a < 3; ++a) k->c[i][a] = k->o[i][a] + t[a];
        memcpy(Rp, k->R[i], sizeof(Rp));
        memcpy(op, k->o[i], sizeof(op));
    }
}

/* point given in link frame -> B */
static inline void aegis_point_b(const aegis_kin_t *k, int link, const double p_l[3], double p_b[3]) {
    double t[3];
    aegis_m3_v(k->R[link], p_l, t);
    for (int a = 0; a < 3; ++a) p_b[a] = k->o[link][a] + t[a];
}

/* linear Jacobian of a point (in B) rigidly attached to `link`: J[3][n] row-major (3 x AEGIS_MAX_N) */
static inline void aegis_point_jac(const aegis_dyn_t *d, const aegis_kin_t *k, int link, const double p_b[3],
                                   double J[3][AEGIS_MAX_N]) {
    for (int j = 0; j < AEGIS_MAX_N; ++j) J[0][j] = J[1][j] = J[2][j] = 0.0;
    for (int j = 0; j <= link && j < d->n; ++j) {
        double r[3] = { p_b[0] - k->o[j][0], p_b[1] - k->o[j][1], p_b[2] - k->o[j][2] }, col[3];
        aegis_v3_cross(k->z[j], r, col);
        J[0][j] = col[0]; J[1][j] = col[1]; J[2][j] = col[2];
    }
}

/* M(q) = sum_i m_i Jv_i^T Jv_i + Jw_i^T I_i Jw_i + diag(armature) */
static inline void aegis_mass(const aegis_dyn_t *d, const aegis_kin_t *k, double M[AEGIS_MAX_N][AEGIS_MAX_N]) {
    const int n = d->n;
    for (int a = 0; a < AEGIS_MAX_N; ++a)
        for (int b = 0; b < AEGIS_MAX_N; ++b) M[a][b] = 0.0;
    for (int i = 0; i < n; ++i) {
        double Jv[3][AEGIS_MAX_N];
        aegis_point_jac(d, k, i, k->c[i], Jv);
        double Il[3][3], tmp[3][3], Ib[3][3], Rt[3][3];
        aegis_inertia_mat(d->lk[i].inertia, Il);
        aegis_m3_mul(k->R[i], Il, tmp);
        for (int a = 0; a < 3; ++a)
            for (int b = 0; b < 3; ++b) Rt[a][b] = k->R[i][b][a];
        aegis_m3_mul(tmp, Rt, Ib);
        const double m = d->lk[i].mass;
        for (int a = 0; a <= i; ++a) {
            for (int b = a; b <= i; ++b) {
                double v = m * (Jv[0][a] * Jv[0][b] + Jv[1][a] * Jv[1][b] + Jv[2][a] * Jv[2][b]);
                double Iz[3];
                aegis_m3_v(Ib, k->z[b], Iz);
                v += aegis_v3_dot(k->z[a], Iz);
                M[a][b] += v;
            }
        }
    }
    for (int a = 0; a < n; ++a) {
        M[a][a] += d->rb->armature[a];
        for (int b = 0; b < a; ++b) M[a][b] = M[b][a];
    }
}

/*
 * Recursive Newton-Euler in B. tau = M ddq + C dq + g (g included iff with_gravity).
 * ddq may be NULL (= 0). Armature is NOT included (MuJoCo's qfrc_bias convention).
 */
static inline void aegis_rnea(const aegis_dyn_t *d, const aegis_kin_t *k, const double *dq, const double *ddq,
                              int with_gravity, double *tau) {
    const int n = d->n;
    double w[AEGIS_MAX_N][3], al[AEGIS_MAX_N][3], ao[AEGIS_MAX_N][3];
    double F[AEGIS_MAX_N][3], N[AEGIS_MAX_N][3];
    double wp[3] = { 0, 0, 0 }, alp[3] = { 0, 0, 0 }, aop[3] = { 0, 0, 0 }, op[3] = { 0, 0, 0 };
    if (with_gravity) {
        for (int a = 0; a < 3; ++a) aop[a] = -d->rb->gravity_b[a];
    }
    for (int i = 0; i < n; ++i) {
        double qd = dq ? dq[i] : 0.0, qdd = ddq ? ddq[i] : 0.0;
        double r[3] = { k->o[i][0] - op[0], k->o[i][1] - op[1], k->o[i][2] - op[2] }, t1[3], t2[3], wz[3];
        /* origin acceleration (origin fixed in the parent frame) */
        aegis_v3_cross(alp, r, t1);
        aegis_v3_cross(wp, r, t2);
        aegis_v3_cross(wp, t2, t2);
        for (int a = 0; a < 3; ++a) ao[i][a] = aop[a] + t1[a] + t2[a];
        aegis_v3_cross(wp, k->z[i], wz);
        for (int a = 0; a < 3; ++a) {
            w[i][a] = wp[a] + k->z[i][a] * qd;
            al[i][a] = alp[a] + k->z[i][a] * qdd + wz[a] * qd;
        }
        double rc[3] = { k->c[i][0] - k->o[i][0], k->c[i][1] - k->o[i][1], k->c[i][2] - k->o[i][2] }, ac[3];
        aegis_v3_cross(al[i], rc, t1);
        aegis_v3_cross(w[i], rc, t2);
        aegis_v3_cross(w[i], t2, t2);
        for (int a = 0; a < 3; ++a) ac[a] = ao[i][a] + t1[a] + t2[a];
        double Il[3][3], wl[3], al_l[3], Iw[3], Ia[3], gyr[3];
        aegis_inertia_mat(d->lk[i].inertia, Il);
        aegis_m3_tv(k->R[i], w[i], wl);
        aegis_m3_tv(k->R[i], al[i], al_l);
        aegis_m3_v(Il, wl, Iw);
        aegis_m3_v(Il, al_l, Ia);
        aegis_v3_cross(wl, Iw, gyr);
        for (int a = 0; a < 3; ++a) gyr[a] += Ia[a];
        aegis_m3_v(k->R[i], gyr, N[i]);
        for (int a = 0; a < 3; ++a) F[i][a] = d->lk[i].mass * ac[a];
        memcpy(wp, w[i], sizeof(wp));
        memcpy(alp, al[i], sizeof(alp));
        memcpy(aop, ao[i], sizeof(aop));
        memcpy(op, k->o[i], sizeof(op));
    }
    double f[3] = { 0, 0, 0 }, nn[3] = { 0, 0, 0 };
    for (int i = n - 1; i >= 0; --i) {
        double rc[3] = { k->c[i][0] - k->o[i][0], k->c[i][1] - k->o[i][1], k->c[i][2] - k->o[i][2] }, t[3];
        double nchild[3], fchild[3];
        memcpy(nchild, nn, sizeof(nn));
        memcpy(fchild, f, sizeof(f));
        if (i + 1 < n) {
            double r[3] = { k->o[i + 1][0] - k->o[i][0], k->o[i + 1][1] - k->o[i][1], k->o[i + 1][2] - k->o[i][2] };
            aegis_v3_cross(r, fchild, t);
            for (int a = 0; a < 3; ++a) nchild[a] += t[a];
        }
        aegis_v3_cross(rc, F[i], t);
        for (int a = 0; a < 3; ++a) {
            nn[a] = N[i][a] + t[a] + nchild[a];
            f[a] = F[i][a] + fchild[a];
        }
        tau[i] = aegis_v3_dot(k->z[i], nn);
    }
}

/* velocity-product acceleration of a point on `link` (Jdot*dq), no gravity, B frame */
static inline void aegis_point_dJdq(const aegis_dyn_t *d, const aegis_kin_t *k, const double *dq, int link,
                                    const double p_b[3], double out[3]) {
    double wp[3] = { 0, 0, 0 }, alp[3] = { 0, 0, 0 }, aop[3] = { 0, 0, 0 }, op[3] = { 0, 0, 0 };
    for (int i = 0; i <= link && i < d->n; ++i) {
        double r[3] = { k->o[i][0] - op[0], k->o[i][1] - op[1], k->o[i][2] - op[2] }, t1[3], t2[3], wz[3];
        aegis_v3_cross(alp, r, t1);
        aegis_v3_cross(wp, r, t2);
        aegis_v3_cross(wp, t2, t2);
        double ao[3];
        for (int a = 0; a < 3; ++a) ao[a] = aop[a] + t1[a] + t2[a];
        aegis_v3_cross(wp, k->z[i], wz);
        for (int a = 0; a < 3; ++a) {
            alp[a] = alp[a] + wz[a] * dq[i];
            wp[a] = wp[a] + k->z[i][a] * dq[i];
        }
        memcpy(aop, ao, sizeof(ao));
        memcpy(op, k->o[i], sizeof(op));
    }
    double r[3] = { p_b[0] - op[0], p_b[1] - op[1], p_b[2] - op[2] }, t1[3], t2[3];
    aegis_v3_cross(alp, r, t1);
    aegis_v3_cross(wp, r, t2);
    aegis_v3_cross(wp, t2, t2);
    for (int a = 0; a < 3; ++a) out[a] = aop[a] + t1[a] + t2[a];
}

/* ---------- dense SPD solve (Cholesky), n <= 8 ---------- */
typedef struct {
    int    n;
    double L[AEGIS_MAX_N][AEGIS_MAX_N];
} aegis_chol_t;

static inline int aegis_chol(const double M[AEGIS_MAX_N][AEGIS_MAX_N], int n, aegis_chol_t *c) {
    c->n = n;
    for (int i = 0; i < n; ++i) {
        for (int j = 0; j <= i; ++j) {
            double s = M[i][j];
            for (int k = 0; k < j; ++k) s -= c->L[i][k] * c->L[j][k];
            if (i == j) {
                if (!(s > 1e-12)) {
                    return -1;
                }
                c->L[i][i] = sqrt(s);
            } else {
                c->L[i][j] = s / c->L[j][j];
            }
        }
        for (int j = i + 1; j < AEGIS_MAX_N; ++j) c->L[i][j] = 0.0;
    }
    return 0;
}

static inline void aegis_chol_solve(const aegis_chol_t *c, const double *b, double *x) {
    const int n = c->n;
    double y[AEGIS_MAX_N];
    for (int i = 0; i < n; ++i) {
        double s = b[i];
        for (int k = 0; k < i; ++k) s -= c->L[i][k] * y[k];
        y[i] = s / c->L[i][i];
    }
    for (int i = n - 1; i >= 0; --i) {
        double s = y[i];
        for (int k = i + 1; k < n; ++k) s -= c->L[k][i] * x[k];
        x[i] = s / c->L[i][i];
    }
}

#endif /* AEGIS_DYN_H */
