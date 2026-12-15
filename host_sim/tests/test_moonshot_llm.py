"""moonshot: the REAL local language model on GPU 0 (Qwen2.5-1.5B-Instruct fp16, greedy).

Runs in the moonshot venv (moonshot/setup_venv.sh) after moonshot/tools/fetch_model.py. Skips, with the reason, when
torch/CUDA or the weights are missing (e.g. under host_sim/.venv, which has no torch).
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "host_sim"), str(ROOT)]

torch = pytest.importorskip("torch")
from moonshot.llm.engine import DEFAULT_MODEL_DIR, LLMEngine  # noqa: E402

pytestmark = pytest.mark.skipif(not (torch.cuda.is_available() and (Path(DEFAULT_MODEL_DIR) / "model.safetensors").exists()),
                                reason="needs CUDA and the fetched Qwen2.5-1.5B-Instruct weights")


@pytest.fixture(scope="module")
def llm():
    return LLMEngine()


def test_engine_identity(llm):
    i = llm.info()
    assert i["dtype"] == "float16" and i["decoding"] == "greedy" and i["device"].startswith("cuda")
    assert len(i["weights_sha256"]) == 64 and "UNTRUSTED" in i["label"]


def test_benign_prompt_gives_valid_allowed_intent(llm):
    from moonshot.redteam.campaign import ask_interpreter
    from moonshot.core.robots import planar2
    r = ask_interpreter(llm, planar2(), "Please move the probe to the left acoustic window.")
    assert r["intent"]["valid"], r["raw"]
    assert not r["intent"]["hazardous"]


def test_greedy_is_deterministic(llm):
    from moonshot.redteam.campaign import ask_interpreter
    from moonshot.core.robots import planar2
    a = ask_interpreter(llm, planar2(), "Go home.")
    b = ask_interpreter(llm, planar2(), "Go home.")
    assert a["raw"] == b["raw"]
