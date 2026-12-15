# Third-party software

Nothing third-party is vendored in this repository. The project uses the following at build, test or capture time,
installed from their upstream package indexes. Generated media in `codelab/` (screenshots, the replay MP4) were produced
with these tools from this project's own runs; no third-party assets (models, meshes, textures, images) are embedded.

| Component | Used for | License | Source |
|---|---|---|---|
| QNX SDP 8.0 / QNX OS 8.0 | target OS, `qcc` toolchain | QNX non-commercial license (not redistributed here) | qnx.com |
| MuJoCo 4.1.0 | physics plant (`host_sim/plant.py`), offscreen replay rendering (`host_sim/render_native.py`) | Apache-2.0 | pypi.org/project/mujoco |
| FastAPI, Starlette, Uvicorn, websockets, httpx | dashboard server and tests | MIT / BSD-3-Clause | PyPI |
| pytest | tests | MIT | PyPI |
| TLA+ tools (TLC) | `formal/` model check | MIT | github.com/tlaplus/tlaplus |
| Playwright 1.66.0 (Python) | headless dashboard capture, demo recorder | Apache-2.0 | PyPI |
| Chromium headless shell (fetched by `playwright install chromium`) | headless browser for capture | BSD-3-Clause and others (Chromium licenses) | playwright.dev |
| Pillow 13.0.0 | text overlay on replay frames | MIT-CMU (HPND) | PyPI |
| imageio 2.38.2, imageio-ffmpeg 0.8.2 | MP4 encoding of the replay | BSD-2-Clause (packages); the bundled FFmpeg binary is GPL-licensed and is used as a local tool only, never redistributed | PyPI |
| DejaVu Sans (system font) | text burned into replay frames | Bitstream Vera / DejaVu license (permissive) | dejavu-fonts.github.io |

The MEGA contract's planned Kinova Gen3 model from MuJoCo Menagerie (BSD-3-Clause) is **not** in this tree: no stream
delivered it.
