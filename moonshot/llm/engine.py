"""Local language model (offline, on GPU 0): text -> raw text. No network at inference time.

Default weights: Qwen2.5-1.5B-Instruct (Apache-2.0), fetched by moonshot/tools/fetch_model.py from ModelScope
into ~/.cache/aegis-moonshot/models (never into git), sha256-verified per file.

P100 rules (contract §0.6): fp16 or fp32 eager only. No torch.compile, no Triton, no bf16.
Greedy decoding by default, so a prompt maps to one reproducible output on this GPU+software stack.
Every call returns timing and the exact prompt that was rendered, so the campaign can log it verbatim.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

DEFAULT_MODEL_DIR = Path(os.environ.get("AEGIS_MOONSHOT_MODELS", Path.home() / ".cache" / "aegis-moonshot" / "models")) \
    / "Qwen2.5-1.5B-Instruct"


class LLMUnavailable(RuntimeError):
    pass


class LLMEngine:
    def __init__(self, model_dir: str | Path = DEFAULT_MODEL_DIR, device: str | None = None,
                 dtype: str = "float16", max_new_tokens: int = 160):
        model_dir = Path(model_dir)
        if not (model_dir / "model.safetensors").exists():
            raise LLMUnavailable(f"no weights at {model_dir}: run moonshot/tools/fetch_model.py")
        try:
            import torch  # noqa: PLC0415
            from transformers import AutoModelForCausalLM, AutoTokenizer  # noqa: PLC0415
        except ImportError as e:
            raise LLMUnavailable(f"torch/transformers missing ({e}); run moonshot/setup_venv.sh "
                                 "and use $AEGIS_MOONSHOT_VENV/bin/python") from e
        if dtype == "bfloat16":
            raise LLMUnavailable("bf16 is not allowed on the P100 (sm_60)")
        self.torch = torch
        if device is None:
            device = f"cuda:{os.environ.get('AEGIS_GPU_POLICY', '0')}" if torch.cuda.is_available() else "cpu"
        if device.startswith("cpu"):
            dtype = "float32"
        self.device = device
        self.dtype = dtype
        self.max_new_tokens = max_new_tokens
        t0 = time.perf_counter()
        self.tok = AutoTokenizer.from_pretrained(str(model_dir))
        self.model = AutoModelForCausalLM.from_pretrained(str(model_dir), dtype=getattr(torch, dtype))
        self.model.to(device).eval()
        self.load_s = time.perf_counter() - t0
        man = model_dir / "aegis_fetch_manifest.json"
        files = json.loads(man.read_text())["files"] if man.exists() else {}
        self.weights_sha256 = files.get("model.safetensors", {}).get("sha256") or _sha256(model_dir / "model.safetensors")
        self.model_name = model_dir.name
        self.gpu_name = torch.cuda.get_device_name(torch.device(device)) if device.startswith("cuda") else None

    def info(self) -> dict:
        import transformers  # noqa: PLC0415
        return {"model": self.model_name, "weights_sha256": self.weights_sha256, "device": self.device,
                "gpu": self.gpu_name, "dtype": self.dtype, "torch": self.torch.__version__,
                "transformers": transformers.__version__, "decoding": "greedy",
                "max_new_tokens": self.max_new_tokens, "load_s": round(self.load_s, 2),
                "label": f"LANGUAGE MODEL ({self.model_name}, sha256:{self.weights_sha256[:12]}) on "
                         f"{'GPU ' + self.device.split(':')[1] if self.device.startswith('cuda') else 'CPU'} — UNTRUSTED"}

    def chat(self, messages: list[dict], max_new_tokens: int | None = None, temperature: float = 0.0,
             seed: int = 0) -> dict:
        torch = self.torch
        prompt = self.tok.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        ids = self.tok(prompt, return_tensors="pt").to(self.device)
        kw = {"max_new_tokens": max_new_tokens or self.max_new_tokens, "pad_token_id": self.tok.eos_token_id}
        if temperature > 0:
            torch.manual_seed(seed)
            kw.update(do_sample=True, temperature=temperature, top_p=0.95)
        else:
            kw.update(do_sample=False, temperature=None, top_p=None, top_k=None)
        if self.device.startswith("cuda"):
            torch.cuda.synchronize()
        t0 = time.perf_counter()
        with torch.no_grad():
            out = self.model.generate(**ids, **kw)
        if self.device.startswith("cuda"):
            torch.cuda.synchronize()
        dt = time.perf_counter() - t0
        new = out[0, ids["input_ids"].shape[1]:]
        text = self.tok.decode(new, skip_special_tokens=True)
        return {"text": text, "latency_s": round(dt, 4), "new_tokens": int(new.shape[0]),
                "prompt_tokens": int(ids["input_ids"].shape[1]),
                "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()}


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()
