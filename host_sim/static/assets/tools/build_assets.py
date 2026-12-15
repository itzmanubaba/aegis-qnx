#!/usr/bin/env python3
"""Build the render-3d web assets (contract §5.13, `make assets`).

    python host_sim/static/assets/tools/build_assets.py [--menagerie DIR] [--robot gen3] [--hdr FILE]

* Robot meshes: `/static/assets/meshes/<robot>/<mesh>.glb`, one per MuJoCo mesh of the Menagerie model.
  Vertices are taken from the **compiled** MuJoCo mesh (`MjModel.mesh_vert`), i.e. in the same frame as
  `MjModel.geom_pos/geom_quat`, which is what a manifest built from an `MjModel` carries (MuJoCo re-centres and
  re-orients meshes at compile time; using the raw STL would misplace every link). Smooth normals are computed
  with a 30 deg crease angle. No material is baked in: the client assigns PBR materials from the manifest.
* `meshes/<robot>/index.json`: per-mesh triangle count, sha256, MuJoCo `mesh_pos/mesh_quat` (the transform that
  was applied by the compiler, for consumers that use spec-level geom poses), and the source commit.
* HDRI: `env/hospital_room_1k.hdr` (Poly Haven, CC0). Verified by md5 against Poly Haven's published value; with
  `--hdr FILE` the file is copied in after verification. Nothing is downloaded by this script.

The Menagerie source defaults to `third_party/menagerie` (vendored by the robot stream). It is never silently
replaced: if it is missing the script fails and names the `--menagerie` flag.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

import mujoco
import numpy as np
import trimesh

ASSETS = Path(__file__).resolve().parents[1]
REPO = ASSETS.parents[2]
MENAGERIE_COMMIT = "c78175e250ba36b0c131b8886bdce64eb77bb22a"
MODELS = {"gen3": "kinova_gen3/gen3.xml"}
HDR_NAME = "hospital_room_1k.hdr"
HDR_MD5 = "07b6bd6a9113bb89bd4c85540e413f1b"  # api.polyhaven.com/files/hospital_room -> hdri.1k.hdr.md5


def menagerie_commit(root: Path) -> str | None:
    f = root / "COMMIT"
    if f.exists():
        return f.read_text().strip()
    head = root / ".git" / "HEAD"
    if head.exists():
        ref = head.read_text().strip()
        if ref.startswith("ref: "):
            r = root / ".git" / ref[5:]
            if r.exists():
                return r.read_text().strip()
            pk = root / ".git" / "packed-refs"
            for line in pk.read_text().splitlines() if pk.exists() else []:
                if line.endswith(ref[5:]) or line.endswith("refs/remotes/origin/main"):
                    return line.split()[0]
        return ref
    return None


def export_robot(menagerie: Path, robot: str) -> dict:
    xml = menagerie / MODELS[robot]
    m = mujoco.MjModel.from_xml_path(str(xml))
    out_dir = ASSETS / "meshes" / robot
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    index = {"schema": "aegis.render3d.meshes.v1", "robot": robot,
             "source": {"repo": "google-deepmind/mujoco_menagerie", "commit": menagerie_commit(menagerie),
                        "path": MODELS[robot], "license": "BSD-3-Clause",
                        "copyright": "Copyright (c) 2018, Kinova inc."},
             "frame": "compiled MjModel mesh frame (matches MjModel.geom_pos/geom_quat)",
             "meshes": {}}
    for i in range(m.nmesh):
        name = m.mesh(i).name
        va, vn = m.mesh_vertadr[i], m.mesh_vertnum[i]
        fa, fn = m.mesh_faceadr[i], m.mesh_facenum[i]
        verts = np.array(m.mesh_vert[va:va + vn], dtype=np.float64)
        faces = np.array(m.mesh_face[fa:fa + fn], dtype=np.int64)
        tm = trimesh.Trimesh(vertices=verts, faces=faces, process=True)
        tm = trimesh.graph.smooth_shade(tm, angle=np.radians(30.0))
        glb = tm.export(file_type="glb", include_normals=True)
        path = out_dir / f"{name}.glb"
        path.write_bytes(glb)
        index["meshes"][name] = {
            "url": f"/static/assets/meshes/{robot}/{name}.glb",
            "triangles": int(len(tm.faces)), "vertices": int(len(tm.vertices)),
            "bytes": len(glb), "sha256": hashlib.sha256(glb).hexdigest(),
            "mesh_pos": [float(x) for x in m.mesh_pos[i]],
            "mesh_quat": [float(x) for x in m.mesh_quat[i]],
        }
        print(f"  {robot}/{name}.glb  {len(tm.faces):6d} tris  {len(glb)/1e6:.2f} MB")
    (out_dir / "index.json").write_text(json.dumps(index, indent=1) + "\n")
    lic = menagerie / Path(MODELS[robot]).parent / "LICENSE"
    shutil.copy(lic, out_dir / "LICENSE")
    return index


def install_hdr(src: Path | None) -> None:
    dst = ASSETS / "env" / HDR_NAME
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src is not None:
        md5 = hashlib.md5(src.read_bytes()).hexdigest()
        if md5 != HDR_MD5:
            raise SystemExit(f"{src}: md5 {md5} != Poly Haven {HDR_MD5}")
        shutil.copy(src, dst)
    if not dst.exists():
        raise SystemExit(f"{dst} missing: download https://dl.polyhaven.org/file/ph-assets/HDRIs/hdr/1k/"
                         f"{HDR_NAME} and pass --hdr FILE")
    md5 = hashlib.md5(dst.read_bytes()).hexdigest()
    if md5 != HDR_MD5:
        raise SystemExit(f"{dst}: md5 {md5} != {HDR_MD5}")
    print(f"  env/{HDR_NAME} md5 ok")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--menagerie", type=Path, default=REPO / "third_party" / "menagerie")
    ap.add_argument("--robot", default="gen3", choices=sorted(MODELS))
    ap.add_argument("--hdr", type=Path, default=None)
    a = ap.parse_args()
    if not (a.menagerie / MODELS[a.robot]).exists():
        print(f"Menagerie model not found under {a.menagerie} (vendored by the robot stream at "
              f"third_party/menagerie). Pass --menagerie DIR (a clone at {MENAGERIE_COMMIT}).", file=sys.stderr)
        return 2
    commit = menagerie_commit(a.menagerie)
    if commit != MENAGERIE_COMMIT:
        print(f"Menagerie commit {commit} != contract {MENAGERIE_COMMIT}", file=sys.stderr)
        return 2
    export_robot(a.menagerie, a.robot)
    install_hdr(a.hdr)
    total = sum(p.stat().st_size for p in ASSETS.rglob("*") if p.is_file())
    print(f"assets total {total/1e6:.2f} MB (budget 40 MB)")
    return 0 if total < 40e6 else 3


if __name__ == "__main__":
    sys.exit(main())
