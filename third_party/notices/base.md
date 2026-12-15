## Base dependencies of the v1 tree (recorded by the robot stream for L-34)

Versions are those installed in `host_sim/.venv` on the build host (read from package metadata with
`importlib.metadata` on 2026-12-15); `host_sim/requirements.txt` only states lower bounds.

| Component | Version seen | Licence | Source | Used for |
|---|---|---|---|---|
| MuJoCo (`mujoco` Python package) | 4.1.0 | Apache-2.0 | https://github.com/google-deepmind/mujoco | physics plant, rendering |
| FastAPI | 0.168.1 | MIT | https://github.com/fastapi/fastapi | dashboard server |
| Starlette | 1.10.0 | BSD-3-Clause | https://github.com/encode/starlette | (FastAPI dependency) |
| Pydantic | 2.14.4 | MIT | https://github.com/pydantic/pydantic | (FastAPI dependency) |
| Uvicorn | 0.57.0 | BSD-3-Clause | https://github.com/encode/uvicorn | ASGI server |
| websockets | 17.4 | BSD-3-Clause | https://github.com/python-websockets/websockets | telemetry WebSocket |
| NumPy | 2.5.5 | BSD-3-Clause (bundled parts 0BSD, MIT, Zlib, CC0-1.0) | https://numpy.org | robot kinematics/dynamics |
| pytest | 9.2.0 | MIT | https://pytest.org | tests |
| TLA+ tools (`tla2tools.jar`) | 1.7.4 (downloaded by `formal/check.sh`, sha256-checked, not vendored) | MIT | https://github.com/tlaplus/tlaplus | model checking |

Carried over from the pre-contract `THIRD_PARTY.md` (written by the integrator for the v1 media path; not
re-checked by the robot stream):

| Component | Used for | Licence | Source |
|---|---|---|---|
| Playwright 1.66.0 (Python) | headless dashboard capture, demo recorder | Apache-2.0 | PyPI |
| Chromium headless shell (fetched by `playwright install chromium`) | headless browser for capture | BSD-3-Clause and others (Chromium licences) | playwright.dev |
| Pillow 13.0.0 | text overlay on replay frames | MIT-CMU (HPND) | PyPI |
| imageio 2.38.2, imageio-ffmpeg 0.8.2 | MP4 encoding of the replay | BSD-2-Clause (packages); the bundled FFmpeg binary is GPL-licensed and is used as a local tool only, never redistributed | PyPI |
| httpx | tests | BSD-3-Clause | PyPI |
| DejaVu Sans (system font) | text burned into replay frames | Bitstream Vera / DejaVu licence (permissive) | dejavu-fonts.github.io |

QNX SDP 8.0 / QNX OS 8.0 (target OS, `qcc` toolchain) is used under the QNX non-commercial licence and is not redistributed in this repository.
