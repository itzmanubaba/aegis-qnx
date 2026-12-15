# render-3d third-party notices

| Component | Where | Source | Licence |
|---|---|---|---|
| three.js r170 (core + OrbitControls, GLTFLoader, RGBELoader, RoomEnvironment, EffectComposer, GTAOPass, UnrealBloomPass, OutputPass, SMAAPass and their shader deps) | `host_sim/static/js/scene3d/vendor/three/` | npm `three@0.170.0`, tarball sha256 `4a608a355dcaba72e0e5383cdc814303f5b6060b43c238cdf6932dceb699238d` | MIT, (c) 2010-2024 three.js authors |
| Kinova Gen3 link meshes (glTF re-export) | `host_sim/static/assets/meshes/gen3/` | MuJoCo Menagerie `kinova_gen3`, commit `c78175e250ba36b0c131b8886bdce64eb77bb22a` | BSD-3-Clause, (c) 2018 Kinova inc. (`LICENSE` alongside) |
| "Hospital Room" HDRI, 1k | `host_sim/static/assets/env/hospital_room_1k.hdr` | Poly Haven, author Oliksiy Yakovlyev | CC0 1.0 |
| trimesh, scipy (build tools only, not shipped) | `requirements.d/render-3d.txt` | PyPI | MIT / BSD-3-Clause |
| Playwright + Chromium (tests only) | — | PyPI / Playwright CDN download into `~/.cache/ms-playwright` | Apache-2.0 / BSD |

Details per asset: `host_sim/static/assets/NOTICE.md`.
