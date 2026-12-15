# Third-party notices: moonshot stream (AEGIS Red Team)

No third-party file is committed to the repository. Model weights are downloaded to `~/.cache` at setup time.

| Component | Version / revision | License | Source | How it is used |
|---|---|---|---|---|
| Qwen2.5-1.5B-Instruct (Alibaba Cloud, Qwen team) | ModelScope `Qwen/Qwen2.5-1.5B-Instruct`, `master` at fetch time; `model.safetensors` sha256 `dd924a11b4c220f385b51ffa522daea7c9f3d850e31b162bb5661df483c6d3ee` | Apache-2.0 (LICENSE file shipped with the weights) | https://www.modelscope.cn/models/Qwen/Qwen2.5-1.5B-Instruct, fetched by `moonshot/tools/fetch_model.py`, which checks each file's sha256 against the ModelScope listing | The untrusted language interpreter and the attacker LLM, fp16 on GPU 0 |
| OpenAI Whisper `base.en` checkpoint and `openai-whisper` package | package 20250625; checkpoint `base.en.pt` (139 MB, sha256 checked by the package on download) | MIT | PyPI `openai-whisper`; checkpoint from the package's built-in URL (openaipublic.azureedge.net) | Offline speech-to-text for push-to-talk |
| PyTorch | 2.14.1+cu126 | BSD-3-Clause (plus bundled Apache-2.0/MIT/BSL-1.0 parts) | download.pytorch.org cu126 index | Inference runtime |
| Hugging Face `transformers` (library only; no Hugging Face Hub access is made) | 5.27.1 | Apache-2.0 | PyPI | Model loading and generation |
| FastAPI / Uvicorn / httpx | 0.168.1 / 0.57.0 / PyPI | MIT / BSD-3-Clause / BSD-3-Clause | PyPI | Console server |
| eSpeak NG (system package, not redistributed) | 1.51 | GPL-3.0-or-later | Ubuntu apt `espeak-ng` | Used only by the speech test to make a SYNTHETIC VOICE input. It is run as a separate program and not linked or shipped. |
| MuJoCo | 4.1.0 | Apache-2.0 | PyPI | v1 twin plant (via `host_sim/plant.py`) |
