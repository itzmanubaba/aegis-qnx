## human stream (`host_sim/world/human/**`)

- **Human models**: authored in this repo (procedural capsule/ellipsoid/box segments, MuJoCo builtin
  checker textures). No third-party meshes, textures or motion-capture data are used or vendored.
- **Kinova Gen3 (MuJoCo Menagerie `kinova_gen3`)**, BSD-3-Clause, Copyright (c) 2018 Kinova inc.;
  Menagerie commit `c78175e` (local read-only clone, path via `AEGIS_MENAGERIE`, default
  `/tmp/claude-1000/r3d/dl/mujoco_menagerie`). Read at run time by the human stream's measurement tools and
  tests only (`tools/testbed.py`); not copied into this repo by the human stream.
