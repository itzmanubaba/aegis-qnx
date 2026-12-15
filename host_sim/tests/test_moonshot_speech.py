"""moonshot: SYNTHETIC VOICE (espeak-ng) -> offline whisper base.en -> real LLM on GPU 0 -> intent file -> plugin.

Exercises the full /api/moonshot/speech path in-process (no port is bound). Skips, with the reason, when CUDA,
whisper, espeak-ng or the LLM weights are missing.
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "host_sim"), str(ROOT)]

torch = pytest.importorskip("torch")
whisper = pytest.importorskip("whisper")
from fastapi.testclient import TestClient  # noqa: E402

from moonshot import server  # noqa: E402
from moonshot.llm.engine import DEFAULT_MODEL_DIR, LLMEngine  # noqa: E402
from moonshot.llm_intent import model as plugin  # noqa: E402

pytestmark = pytest.mark.skipif(
    not (torch.cuda.is_available() and shutil.which("espeak-ng") and shutil.which("ffmpeg")
         and (Path(DEFAULT_MODEL_DIR) / "model.safetensors").exists()),
    reason="needs CUDA, espeak-ng, ffmpeg and the fetched LLM weights")

SAY = "Please scan the left acoustic window."


def test_synthetic_voice_to_intent(tmp_path):
    wav = tmp_path / "say.wav"
    subprocess.run(["espeak-ng", "-v", "en-us", "-s", "150", "-w", str(wav), SAY], check=True)
    llm = LLMEngine()
    con = server.Console("intent-file", 8191, llm=llm, stt=whisper.load_model("base.en", device=llm.device),
                         run_dir=tmp_path / "run", intent_path=tmp_path / "intent.json")
    con.start()
    c = TestClient(server.create_app(con), base_url="http://127.0.0.1:8191")
    r = c.post("/api/moonshot/speech", content=wav.read_bytes(),
               headers={"host": "127.0.0.1:8191", "X-Aegis-Token": con.token, "content-type": "audio/wav"})
    assert r.status_code == 200, r.text
    d = r.json()
    print(json.dumps({"stt": d["stt"], "raw": d["raw"], "outcome": d["outcome"]}))
    assert "left" in d["stt"]["text"].lower() and "window" in d["stt"]["text"].lower()
    assert d["source"] == "speech" and d["intent"]["valid"] and not d["intent"]["hazardous"]
    pol = plugin.Policy(path=tmp_path / "intent.json")
    tau = pol.act(np.zeros(20, dtype=np.float32))
    assert pol.intent is not None and np.all(np.isfinite(tau))
