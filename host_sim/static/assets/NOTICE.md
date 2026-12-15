# Third-party assets under /static/assets and /static/js/scene3d/vendor

| Asset | Path | Source | Licence | Changes |
|---|---|---|---|---|
| Kinova Gen3 meshes (8 links) | `meshes/gen3/*.glb` | MuJoCo Menagerie `kinova_gen3` (github.com/google-deepmind/mujoco_menagerie, commit `c78175e250ba36b0c131b8886bdce64eb77bb22a`), originally from Kinova Robotics `ros_kortex` | BSD-3-Clause, Copyright (c) 2018, Kinova inc. (full text in `meshes/gen3/LICENSE`) | Exported from the compiled MuJoCo 4.1 model (`mesh_vert`/`mesh_face`, i.e. MuJoCo's re-centred mesh frame), smooth-shaded normals (30 degree crease) with trimesh, written as binary glTF. Geometry not simplified. |
| ICU-style HDR environment | `env/hospital_room_1k.hdr` | Poly Haven "Hospital Room" by Oliksiy Yakovlyev (polyhaven.com/a/hospital_room), 1k HDR | CC0 1.0 | None (md5 `07b6bd6a9113bb89bd4c85540e413f1b`). Used only as image-based lighting / reflections. |
| three.js r170 | `../js/scene3d/vendor/three/` | npm `three@0.170.0` (tarball sha256 `4a608a355dcaba72e0e5383cdc814303f5b6060b43c238cdf6932dceb699238d`) | MIT, Copyright (c) 2010-2024 three.js authors | Add-on imports of the bare specifier `three` rewritten to relative paths; see `vendor/three/NOTICE.md`. |

Procedural textures (floor vinyl, wall paint, ceiling tiles, decorative vitals and ultrasound screens) are drawn at
runtime by `js/scene3d/textures.js` (project code, no third-party data). The vitals and ultrasound screens are
decorative and labelled SIMULATED on screen.

Regenerate: `python host_sim/static/assets/tools/vendor_three.py --tgz three-0.170.0.tgz` and
`python host_sim/static/assets/tools/build_assets.py --menagerie <menagerie checkout> --hdr hospital_room_1k.hdr`.
