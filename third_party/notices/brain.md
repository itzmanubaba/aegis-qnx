## brain-train / brain-serve (GPU policy; fragment from docs/mega/requests/brain-train.md item 9, written by the integrator)

| Component | Licence | Source | Used for |
|---|---|---|---|
| PyTorch 2.14.1+cu126 | BSD-3-Clause | pip wheel from download.pytorch.org (cu126 index), installed into `host_sim/.venv-gpu`; not redistributed | training (brain.train) and GPU inference (brain.serve) |
| NVIDIA CUDA runtime wheels pulled in by torch | NVIDIA EULA (not a permissive licence) | pip dependencies of the torch wheel; installed locally, not redistributed, not in this repository | GPU execution only |
| matplotlib | Matplotlib licence (PSF-based) | PyPI | training curves (`curves.png`) |
| Headless Chromium (Playwright) | BSD-3-Clause (Chromium) / Apache-2.0 (Playwright) | `playwright install chromium`; not redistributed | brain-serve `chromium_load.py` GPU-swap load generator, dashboard captures |

`models/gen3_efast_v1.pt` and its registry/OOD/card files are produced by this project (`python -m brain.train.run`)
from the simulated Kinova Gen3 (MuJoCo Menagerie c78175e, BSD-3-Clause, Copyright (c) 2018, Kinova inc.).
