"""C robot table: compiles with gcc -std=c11 -Wall -Wextra -Werror -pedantic and reproduces Kin's FK of the
probe tip at home_q from the table alone (proves the table layout and quaternion convention)."""
import shutil
import subprocess

import numpy as np
import pytest

from _util import HOST_SIM  # noqa: F401

from world.robot import Kin, codegen, load_robot  # noqa: E402

C_FK = r"""
#include <stdio.h>
#include <string.h>
#include <math.h>
#include "robot_%(r)s.h"
static void qmat(const float *q, double R[3][3]) {
  double w=q[0],x=q[1],y=q[2],z=q[3], n=w*w+x*x+y*y+z*z, s=2.0/n;
  R[0][0]=1-s*(y*y+z*z); R[0][1]=s*(x*y-z*w); R[0][2]=s*(x*z+y*w);
  R[1][0]=s*(x*y+z*w); R[1][1]=1-s*(x*x+z*z); R[1][2]=s*(y*z-x*w);
  R[2][0]=s*(x*z-y*w); R[2][1]=s*(y*z+x*w); R[2][2]=1-s*(x*x+y*y);
}
static void mul(double A[3][3], double B[3][3], double C[3][3]) {
  double T[3][3]; for(int i=0;i<3;i++)for(int j=0;j<3;j++){T[i][j]=0;for(int k=0;k<3;k++)T[i][j]+=A[i][k]*B[k][j];}
  memcpy(C,T,sizeof T);
}
static void rot(const float *a, double th, double R[3][3]) {
  double n=sqrt(a[0]*a[0]+a[1]*a[1]+a[2]*a[2]), x=a[0]/n,y=a[1]/n,z=a[2]/n,c=cos(th),s=sin(th),t=1-c;
  R[0][0]=t*x*x+c; R[0][1]=t*x*y-s*z; R[0][2]=t*x*z+s*y;
  R[1][0]=t*x*y+s*z; R[1][1]=t*y*y+c; R[1][2]=t*y*z-s*x;
  R[2][0]=t*x*z-s*y; R[2][1]=t*y*z+s*x; R[2][2]=t*z*z+c;
}
int main(void) {
  const aegis_robot_table_t *T = &aegis_robot_%(r)s;
  double R[3][3]={{1,0,0},{0,1,0},{0,0,1}}, P[3]={0,0,0}, B[3][3], J[3][3];
  for (int i=0;i<T->n;i++) {
    const aegis_robot_link_t *L=&T->link[i];
    for(int a=0;a<3;a++) P[a]+=R[a][0]*L->pos[0]+R[a][1]*L->pos[1]+R[a][2]*L->pos[2];
    qmat(L->quat,B); mul(R,B,R); rot(L->axis,T->home_q[i],J); mul(R,J,R);
  }
  for(int a=0;a<3;a++) P[a]+=R[a][0]*T->tool.pos[0]+R[a][1]*T->tool.pos[1]+R[a][2]*T->tool.pos[2];
  qmat(T->tool.quat,B); mul(R,B,R);
  for(int a=0;a<3;a++) P[a]+=R[a][0]*T->tool.probe_tip[0]+R[a][1]*T->tool.probe_tip[1]+R[a][2]*T->tool.probe_tip[2];
  printf("%%.9f %%.9f %%.9f %%s %%u %%u\n", P[0], P[1], P[2], T->digest, (unsigned)T->n, (unsigned)T->n_spheres);
  return 0;
}
"""


@pytest.mark.parametrize("robot", ["gen3", "planar2"])
def test_header_compiles_and_fk_matches(robot, tmp_path):
    gcc = shutil.which("gcc") or shutil.which("cc")
    assert gcc, "a C compiler is required for this test"
    h, j = codegen.generate(robot, tmp_path)
    src = tmp_path / "fk.c"
    src.write_text(C_FK % {"r": robot})
    exe = tmp_path / "fk"
    subprocess.run([gcc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-pedantic", "-O2", f"-I{tmp_path}",
                    str(src), "-o", str(exe), "-lm"], check=True)
    out = subprocess.run([str(exe)], check=True, capture_output=True, text=True).stdout.split()
    spec = load_robot(robot)
    p, _ = Kin(spec).fk_tool(spec.params["home_q"])
    assert np.allclose([float(x) for x in out[:3]], p, atol=2e-6)
    assert out[3] == spec.params["digest"]
    assert int(out[4]) == spec.n
    assert int(out[5]) == sum(len(s) for s in spec.params["spheres"])


def test_cli(tmp_path):
    assert codegen.main(["--robot", "gen3", "--out", str(tmp_path)]) == 0
    assert (tmp_path / "robot_gen3.h").exists() and (tmp_path / "robot_gen3.json").exists()
