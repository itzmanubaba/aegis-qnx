/*
 * Robot description table consumed by the QNX-side dynamics (contract §2.4, §4.1).
 * Instances are GENERATED (qnx_target/src/gen/robot_<name>.h); never hand-edited.
 *
 * Chain convention (MuJoCo): link i's frame is reached from link i-1's frame (or the robot base
 * frame B for i = 0) by translation pos then rotation quat [w,x,y,z]; the hinge axis passes through
 * the link frame origin along `axis` (link frame). Inertia [Ixx,Iyy,Izz,Ixy,Ixz,Iyz] about the COM,
 * link frame. The tool (probe) and every rigidly attached child are merged into the last link.
 * probe_tip / payload_site / spheres are given in the frame of the link they belong to.
 */
#ifndef AEGIS_ROBOT_H
#define AEGIS_ROBOT_H

#include <stdint.h>

#include "aegis_proto_v2.h"

#define AEGIS_MAX_N           AEGIS_V2_MAX_JOINTS
#define AEGIS_MAX_RSPHERES    40

typedef struct {
    double pos[3];
    double quat[4];
    double axis[3];
    double mass;
    double com[3];
    double inertia[6];
} aegis_link_t;

typedef struct {
    int    link;        /* index of the link frame the centre is expressed in */
    int    is_probe;    /* 1 = probe/tool sphere (task-row classes treat it specially) */
    double c[3];
    double r;
} aegis_rsphere_t;

typedef struct {
    uint8_t         robot_id;
    int             n;
    const char     *name;
    aegis_link_t    links[AEGIS_MAX_N];
    double          q_min[AEGIS_MAX_N], q_max[AEGIS_MAX_N], q_hard[AEGIS_MAX_N];
    double          dq_max[AEGIS_MAX_N], tau_max[AEGIS_MAX_N], tau_cont[AEGIS_MAX_N];
    double          armature[AEGIS_MAX_N], damping[AEGIS_MAX_N], frictionloss[AEGIS_MAX_N];
    double          a_brake[AEGIS_MAX_N], e_tau[AEGIS_MAX_N], home_q[AEGIS_MAX_N];
    double          delta;
    double          payload_max_kg;
    double          gravity_b[3];
    double          probe_tip[3];      /* last-link frame */
    double          probe_normal[3];   /* last-link frame, unit */
    double          payload_site[3];   /* last-link frame */
    int             n_spheres;
    aegis_rsphere_t spheres[AEGIS_MAX_RSPHERES];
} aegis_robot_t;

#endif /* AEGIS_ROBOT_H */
