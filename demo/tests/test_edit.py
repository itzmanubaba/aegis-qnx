"""Edit pipeline on a SYNTHETIC TEST CLIP (ffmpeg testsrc, not a take): trims the offset, overlays
the card, burns captions, mixes the flite voice, and the ffprobe runtime matches the plan."""
import json
import shutil
import subprocess

import pytest

from aegisdemo import edit, storyboard_v1

from fixtures import synthetic_verdict

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("flite")), reason="ffmpeg/flite missing")


def test_edit_synthetic_clip(tmp_path):
    v = synthetic_verdict()
    # shorten: 7 beats x 4 s
    for i, b in enumerate(v["beats"]):
        b["t_start"], b["t_end"] = i * 4.0, i * 4.0 + 4.0
    # B4's line (about 4 s of speech) gets room; the other lines are too long for 4 s beats and
    # must be reported as too_long, never cut
    v["beats"][4]["t_end"] = 24.0
    for b in v["beats"][5:]:
        b["t_start"] += 4.0
        b["t_end"] += 4.0
    v["take_end_s"] = 33.0
    v["video_offset_s"] = 1.0
    take = tmp_path / "SYNTHETIC_TEST_TAKE"
    take.mkdir()
    (take / "verdict.json").write_text(json.dumps(v))
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=1920x1080:rate=25:duration=35",
                    "-c:v", "libvpx", "-b:v", "1M", str(take / "raw.webm")], check=True)
    info = edit.edit(take, storyboard_v1.storyboard(), replay=False, voice=True)
    assert info["runtime_ok"]
    assert abs(info["final_duration_s"] - 33.0) < 0.2
    assert info["voice"] is True
    vo = json.loads((take / "narration.json").read_text())
    assert [x["beat"] for x in vo if x["status"] == "ok"] == ["B4"]
    assert all(x["status"] in ("ok", "too_long") for x in vo)
    pr = info["ffprobe"]
    kinds = sorted(s["codec_type"] for s in pr["streams"])
    assert kinds == ["audio", "video"]
    vs = [s for s in pr["streams"] if s["codec_type"] == "video"][0]
    assert (vs["codec_name"], vs["pix_fmt"], vs["width"]) == ("h264", "yuv420p", 1920)
    yt = (take / "youtube.md").read_text()
    assert "SYNTHETIC VOICE" in yt and "edited for length" in yt and info["master_sha256"] in yt
    assert "unedited" not in yt.lower()
