"""Tier B: decimated, body-frame GLB meshes of the robot for the web renderer (findings 3D2-06, 3D1-02).

    PYTHONPATH=host_sim:<dir with fast_simplification> python -m world.robot.web_meshes --robot gen3

One GLB per moving robot body (``<robot>/web/<body>.glb``), vertices expressed in the **MuJoCo body
frame**, so a renderer that applies the streamed body pose (xpos, xquat [w,x,y,z]) to the node gets the
simulated geometry exactly (up to decimation). MuJoCo is Z-up; the GLB is written Z-up too (no axis
swap) — the renderer applies its single Z-up -> Y-up root rotation (contract §0.5). Only visual geoms
(group 2) are exported. Decimation: quadric (fast_simplification, MIT) to <= --max-faces per body.
A ``manifest.json`` records face counts before/after, sha256 of every GLB and the max Hausdorff-style
deviation (original vertices vs 60k uniform samples of the decimated surface: max and p99 distance,
an upper bound on vertex-to-surface error that includes the ~mm sample spacing).

Source meshes are the vendored, unmodified Menagerie STLs (BSD-3-Clause, Kinova inc.).
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np

from world.robot.spec import HERE, load_robot


def body_visual_mesh(model, bid):
    import mujoco

    V, F, C = [], [], []
    off = 0
    for g in range(model.ngeom):
        if model.geom_bodyid[g] != bid or model.geom_group[g] != 2:
            continue
        R = np.asarray(model.geom_quat[g])
        from world.robot.kin import quat_to_mat

        Rm = quat_to_mat(R)
        gt = int(model.geom_type[g])
        if gt == int(mujoco.mjtGeom.mjGEOM_MESH):
            mid = model.geom_dataid[g]
            v = model.mesh_vert[model.mesh_vertadr[mid]:model.mesh_vertadr[mid] + model.mesh_vertnum[mid]]
            f = model.mesh_face[model.mesh_faceadr[mid]:model.mesh_faceadr[mid] + model.mesh_facenum[mid]]
        else:
            import trimesh

            s = model.geom_size[g]
            if gt == int(mujoco.mjtGeom.mjGEOM_BOX):
                tm = trimesh.creation.box(extents=2 * s)
            elif gt == int(mujoco.mjtGeom.mjGEOM_CAPSULE):
                tm = trimesh.creation.capsule(height=2 * s[1], radius=s[0], count=[12, 12])
            elif gt == int(mujoco.mjtGeom.mjGEOM_SPHERE):
                tm = trimesh.creation.icosphere(subdivisions=2, radius=s[0])
            else:
                continue
            v, f = tm.vertices, tm.faces
        v = np.asarray(v, float) @ Rm.T + model.geom_pos[g]
        mat = model.geom_matid[g]
        rgba = model.mat_rgba[mat] if mat >= 0 else model.geom_rgba[g]
        V.append(v)
        F.append(np.asarray(f, int) + off)
        C.append(np.tile(rgba, (len(v), 1)))
        off += len(v)
    if not V:
        return None
    return np.concatenate(V), np.concatenate(F), np.concatenate(C)


def main(argv=None) -> int:
    import fast_simplification
    import trimesh

    ap = argparse.ArgumentParser()
    ap.add_argument("--robot", default="gen3")
    ap.add_argument("--max-faces", type=int, default=4000)
    a = ap.parse_args(argv)
    spec = load_robot(a.robot)
    model = spec.model()
    out = HERE / a.robot / "web"
    out.mkdir(exist_ok=True)
    bodies = ["base_link"] + [c["body"] for c in spec.params["chain"]] + ["probe"]
    man = {"robot": a.robot, "frame": "MuJoCo body frame, Z-up, metres", "quat_order": "[w,x,y,z] (MuJoCo)",
           "source": spec.params["source"], "digest": spec.params["digest"], "bodies": {}}
    import mujoco

    for b in bodies:
        bid = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_BODY, b)
        r = body_visual_mesh(model, bid)
        if r is None:
            continue
        V, F, C = r
        tm0 = trimesh.Trimesh(V, F, process=True)
        n0 = len(tm0.faces)
        if n0 > a.max_faces:
            v2, f2 = fast_simplification.simplify(tm0.vertices.astype(np.float32), tm0.faces.astype(np.int64),
                                                  target_reduction=1.0 - a.max_faces / n0)
            tm = trimesh.Trimesh(v2, f2, process=True)
        else:
            tm = tm0
        # colour: majority rgba of the body (Menagerie arm is one grey; probe has several parts)
        col = (np.median(C, axis=0) * 255).astype(np.uint8)
        tm.visual = trimesh.visual.ColorVisuals(tm, face_colors=np.tile(col, (len(tm.faces), 1)))
        # deviation: original vertices vs 60k uniform samples of the decimated surface (+ its vertices);
        # max and p99 of nearest-sample distance (upper bound on vertex-to-surface error + sampling spacing)
        samp = np.vstack([trimesh.sample.sample_surface(tm, 60000, seed=0)[0], tm.vertices])
        d = np.concatenate([np.sqrt(((ch[:, None, :] - samp[None]) ** 2).sum(-1)).min(1)
                            for ch in np.array_split(tm0.vertices, max(1, len(tm0.vertices) // 500))])
        dev, dev99 = float(d.max()), float(np.percentile(d, 99))
        glb = out / f"{b}.glb"
        glb.write_bytes(trimesh.exchange.gltf.export_glb(trimesh.Scene({b: tm})))
        man["bodies"][b] = {"file": glb.name, "faces_src": int(n0), "faces": int(len(tm.faces)),
                            "max_dev_m": dev, "p99_dev_m": dev99, "bytes": glb.stat().st_size,
                            "sha256": hashlib.sha256(glb.read_bytes()).hexdigest()}
        print(b, man["bodies"][b])
    (out / "manifest.json").write_text(json.dumps(man, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
