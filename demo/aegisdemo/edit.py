"""Final cut of an archived take: trim the prelude, insert a labelled native replay, overlay the
receipts card rendered from the final verdict, burn captions, mix the labelled synthetic voice-over,
and check the runtime with ffprobe.

    python demo/edit_take.py demo/out/takes/<run_id>_GOOD [--no-replay] [--no-voice]

Inputs are only files of the take directory. Outputs: final.mp4, captions.vtt/.srt, narration.json,
youtube.md, devpost.md, edit.json (with sha256 of master and final).
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import cards, captions, cutplan, narration, publish
from .storyboard import Storyboard

ROOT = Path(__file__).resolve().parents[2]
VENV_PY = Path(os.environ.get("AEGIS_PY", ROOT / "host_sim" / ".venv" / "bin" / "python"))
if not VENV_PY.exists():
    VENV_PY = Path("/home/cc/work/aegis-qnx/host_sim/.venv/bin/python")
MAX_RUNTIME_S = 175.0          # contract §11.3: final cut < 2:55
FPS = 30
W, H = 1920, 1080
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def probe(p: Path) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "format=duration:stream=codec_name,width,height,r_frame_rate,pix_fmt,codec_type",
                        "-of", "json", str(p)], capture_output=True, text=True, check=True)
    return json.loads(r.stdout)


def run(cmd: list[str], **kw) -> None:
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed ({r.returncode}): {r.stderr[-2000:]}")


# ------------------------------------------------------------------------------ replay (Tier B)
def render_replay(take: Path, verdict: dict, work: Path, speed: float) -> tuple[Path | None, dict]:
    """Native MuJoCo replay (host_sim/render_native.py, EGL on GPU 1) of the recorded samples around
    the failover, slowed to `speed`. Returns (clip, info); clip None when there is nothing to replay."""
    fo = (verdict.get("measured") or {}).get("failover") or {}
    t_fo = fo.get("failover_sim_t")
    traj = take / "trajectory.jsonl"
    if t_fo is None or not traj.exists():
        return None, {"skipped": "no failover edge or no trajectory"}
    frames = [json.loads(x) for x in traj.read_text().splitlines() if x]
    win = [f for f in frames if t_fo - 1.0 <= f["t"] <= t_fo + 2.0]
    if len(win) < 30:
        return None, {"skipped": f"only {len(win)} samples in the window"}
    rd = work / "replay_run"
    rd.mkdir(parents=True, exist_ok=True)
    t0 = win[0]["t"]
    with open(rd / "trajectory.jsonl", "w") as f:
        for fr in win:
            f.write(json.dumps({**fr, "t": round(fr["t"] - t0, 4)}) + "\n")
    (rd / "result.json").write_text(json.dumps({"target": verdict["facts"].get("target_label")}))
    env = dict(os.environ, MUJOCO_GL="egl", MUJOCO_EGL_DEVICE_ID=os.environ.get("AEGIS_GPU_RENDER", "1"))
    t_start = time.monotonic()
    run([str(VENV_PY), str(ROOT / "host_sim" / "render_native.py"), "render", "--run", str(rd),
         "--width", str(W), "--height", str(H)], env=env)
    src = rd / "aegis_native_replay.mp4"
    label = work / "replay_label.txt"
    label.write_text(f"REPLAY of run {verdict['run_id']} · {speed:g}x · rendered from this take's samples")
    out = work / "replay_slow.mp4"
    vf = (f"setpts={1 / speed:.4f}*PTS,fps={FPS},"
          f"drawbox=x=0:y=ih-150:w=iw:h=70:color=black@0.75:t=fill,"
          f"drawtext=fontfile={FONT}:textfile={label}:fontcolor=0xFBB315:fontsize=30:x=40:y=h-133")
    run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf", vf, "-an", "-c:v", "libx264", "-crf", "18",
         "-pix_fmt", "yuv420p", str(out)])
    meta = json.loads((rd / "render_meta.json").read_text()) if (rd / "render_meta.json").exists() else {}
    return out, {"source_samples": len(win), "window_sim_t": [win[0]["t"], win[-1]["t"]], "speed": speed,
                 "duration_s": probe(out)["format"]["duration"], "render": meta,
                 "render_wall_s": round(time.monotonic() - t_start, 1)}


# ------------------------------------------------------------------------------ card (final verdict)
def render_card_png(verdict: dict, out_png: Path) -> None:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": W, "height": H})
        pg.goto((ROOT / "demo" / "director.html").as_uri())
        pg.evaluate("(c) => window.director.card(c)", cards.card_data(verdict, provisional=False))
        pg.screenshot(path=str(out_png))
        b.close()


def ass(cs: list[captions.Cue]) -> str:
    """Captions burned into the left column above the director's caption pane (y ≈ 690)."""
    def ts(t: float) -> str:
        h, r = divmod(max(t, 0.0), 3600)
        m, s = divmod(r, 60)
        return f"{int(h)}:{int(m):02d}:{s:05.2f}"
    head = ("[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\nWrapStyle: 0\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, "
            "Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Cap,DejaVu Sans,34,&H00FFFFFF,&H00FFFFFF,&H00000000,&HC0000000,1,0,0,0,100,100,0,0,3,"
            "10,0,1,40,744,340,1\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, "
            "Effect, Text\n")
    body = "".join(f"Dialogue: 0,{ts(c.start)},{ts(c.end)},Cap,,0,0,0,,{c.text.replace(chr(10), ' ')}\n" for c in cs)
    return head + body


# ------------------------------------------------------------------------------ main
def edit(take: Path, sb: Storyboard, replay: bool = True, voice: bool = True, speed: float = 0.25) -> dict:
    verdict = json.loads((take / "verdict.json").read_text())
    raw = take / "raw.webm"
    if not raw.exists():
        raise FileNotFoundError(f"{raw}: take has no video (recorded with --no-video?)")
    work = take / "edit"
    work.mkdir(exist_ok=True)
    info: dict = {"take": take.name, "master": "raw.webm", "master_sha256": sha256(raw),
                  "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    clip, rinfo = (render_replay(take, verdict, work, speed) if replay else (None, {"skipped": "--no-replay"}))
    info["replay"] = rinfo
    segs = cutplan.plan(verdict, float(rinfo["duration_s"]) if clip else None)
    for s in segs:
        if s.kind == "replay":
            s.label = f"REPLAY of run {verdict['run_id']} · {speed:g}x"
    total = cutplan.total(segs)
    info["segments"] = [vars(s) for s in segs]
    cs, skipped = captions.cues(verdict, sb, segs)
    (take / "captions.vtt").write_text(captions.vtt(cs))
    (take / "captions.srt").write_text(captions.srt(cs))
    # the replay clip carries its own burned-in REPLAY label; the ASS burn skips that cue
    (work / "captions.ass").write_text(ass([c for c in cs if not c.text.startswith("REPLAY of run")]))
    info["captions"] = {"cues": len(cs), "skipped": skipped}

    card_png = work / "card_final.png"
    render_card_png(verdict, card_png)
    card_beat = next((b for b in verdict["beats"] if b["id"] == verdict.get("card_beat") and b["status"] == "played"), None)
    card_from = cutplan.out_time(segs, card_beat["t_start"]) if card_beat else None

    vo_plan, vo_wav = [], None
    if voice:
        vo_plan = narration.synthesize(verdict, sb, segs, work / "vo")
        vo_wav = narration.mix(vo_plan, total, work / "voice.wav")
    (take / "narration.json").write_text(json.dumps(vo_plan, indent=2) + "\n")

    off = float(verdict["video_offset_s"])
    banner = work / "banner.txt"
    banner.write_text("Recorded live · edited for length" + (" · SYNTHETIC VOICE" if vo_wav else ""))
    inputs = ["-i", str(raw)]
    if clip:
        inputs += ["-i", str(clip)]
    inputs += ["-loop", "1", "-i", str(card_png)]
    card_idx = 2 if clip else 1
    if vo_wav:
        inputs += ["-i", str(vo_wav)]
    parts, labels = [], []
    for i, s in enumerate(segs):
        if s.kind == "take":
            parts.append(f"[0:v]trim=start={s.t0 + off:.3f}:end={s.t1 + off:.3f},setpts=PTS-STARTPTS,"
                         f"fps={FPS},scale={W}:{H},setsar=1[s{i}]")
        else:
            parts.append(f"[1:v]fps={FPS},scale={W}:{H},setsar=1,setpts=PTS-STARTPTS[s{i}]")
        labels.append(f"[s{i}]")
    parts.append(f"{''.join(labels)}concat=n={len(segs)}:v=1:a=0[cat]")
    chain = "[cat]"
    if card_from is not None:
        parts.append(f"[{card_idx}:v]scale={W}:{H},format=yuva420p[card]")
        parts.append(f"{chain}[card]overlay=0:0:enable='gte(t,{card_from + 0.6:.3f})':shortest=1[withcard]")
        chain = "[withcard]"
    sub = str(work / "captions.ass").replace(":", r"\:")
    parts.append(f"{chain}subtitles='{sub}',"
                 f"drawtext=fontfile={FONT}:textfile={banner}:fontcolor=white:fontsize=22:box=1:"
                 f"boxcolor=black@0.85:boxborderw=10:x=w-text_w-22:y=h-text_h-18,"
                 f"trim=duration={total:.3f}[vout]")
    final = take / "final.mp4"
    cmd = ["ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex", ";".join(parts), "-map", "[vout]"]
    if vo_wav:
        cmd += ["-map", f"{card_idx + 1}:a", "-c:a", "aac", "-b:a", "160k"]
    cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p", "-r", str(FPS),
            "-movflags", "+faststart", "-t", f"{total:.3f}", str(final)]
    t0 = time.monotonic()
    run(cmd)
    info["encode_wall_s"] = round(time.monotonic() - t0, 1)
    pr = probe(final)
    dur = float(pr["format"]["duration"])
    info.update({"final": "final.mp4", "final_sha256": sha256(final), "final_duration_s": round(dur, 3),
                 "planned_duration_s": round(total, 3), "runtime_ok": dur < MAX_RUNTIME_S,
                 "max_runtime_s": MAX_RUNTIME_S, "ffprobe": pr, "voice": bool(vo_wav),
                 "voice_engine": f"flite ({narration.VOICE})" if vo_wav else None,
                 "card_from_s": card_from})
    (take / "youtube.md").write_text(publish.youtube(verdict, sb, segs, info))
    (take / "devpost.md").write_text(publish.devpost(verdict, info))
    (take / "edit.json").write_text(json.dumps(info, indent=2) + "\n")
    return info
