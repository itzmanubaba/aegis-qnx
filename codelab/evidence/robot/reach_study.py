"""Reach study (robot stream): closest robot-sphere surface to head / nurse-hand points for candidate mounts.
Random q only (20000 samples within hard stops, seed 0), no IK refinement: an upper bound on clearance.
Negative = some robot sphere can penetrate the target sphere (reachable). Run: cd host_sim && python ../codelab/evidence/robot/reach_study.py"""
import sys; sys.path.insert(0,'.')
import numpy as np
from world.robot import load_robot, Kin
P=load_robot('gen3').params
lo,hi=np.array(P['q_hard_min']),np.array(P['q_hard_max'])
qs=np.random.default_rng(0).uniform(lo,hi,size=(20000,7))
def clear(mount, pts):
    p=dict(P); p['base_in_world']={'pos':mount,'quat':[0.70710678,0,0,0.70710678]}; k=Kin(p)
    best={n:9.0 for n in pts}
    B={n:k.world_to_base(w) for n,(w,r) in pts.items()}
    for q in qs:
        S=k.sphere_centres(q)
        for n,(w,r) in pts.items():
            best[n]=min(best[n],float(np.min(np.linalg.norm(S[:,:3]-B[n],axis=1)-S[:,3]))-r)
    return {n:round(v,3) for n,v in best.items()}
pts={'head(r=0.10)':([-0.78,0,0.82],0.10),'nurse_contract(r=0.05)':([-0.55,0.30,1.15],0.05),
     'nurse_alt_A(r=0.05)':([-0.35,0.10,1.10],0.05),'nurse_alt_B(r=0.05)':([-0.25,0.0,1.12],0.05)}
for m in ([0.15,-0.66,0.74],[0.0,-0.66,0.74],[-0.10,-0.66,0.74]):
    print(m, clear(m,pts), flush=True)
