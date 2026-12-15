"""H.264 (yuv420p) MP4 encoding through a system ffmpeg pipe, and ffprobe verification.

ffmpeg comes from apt (``/usr/bin/ffmpeg``, measured 6.1.1 with libx264). ``AEGIS_FFMPEG``/``AEGIS_FFPROBE`` may
point elsewhere. There is no fallback encoder: a missing ffmpeg is an error.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import numpy as np


class EncodeError(RuntimeError):
    pass


def _exe(name: str) -> str:
    p = os.environ.get(f"AEGIS_{name.upper()}") or shutil.which(name)
    if not p:
        raise EncodeError(f"{name} not found (sudo apt-get install ffmpeg)")
    return p


def ffmpeg_version() -> str:
    return subprocess.run([_exe("ffmpeg"), "-version"], capture_output=True, text=True, check=True
                          ).stdout.splitlines()[0]


class Mp4Writer:
    """Write RGB uint8 frames of a fixed size to ``out`` (written to ``out.part`` then renamed)."""

    def __init__(self, out: str | Path, width: int, height: int, fps: float, crf: int = 18,
                 preset: str = "medium"):
        if width % 2 or height % 2:
            raise EncodeError("yuv420p needs even width and height")
        self.out = Path(out)
        self.tmp = self.out.with_name(self.out.name + ".part.mp4")
        self.w, self.h, self.n = width, height, 0
        self.cmd = [_exe("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}", "-r", f"{fps:g}", "-i", "-",
                    "-an", "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart", str(self.tmp)]
        self.p = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    def write(self, frame: np.ndarray) -> None:
        if frame.shape != (self.h, self.w, 3) or frame.dtype != np.uint8:
            raise EncodeError(f"frame {frame.shape} {frame.dtype}, expected ({self.h}, {self.w}, 3) uint8")
        try:
            self.p.stdin.write(np.ascontiguousarray(frame).tobytes())
        except BrokenPipeError as exc:
            raise EncodeError(f"ffmpeg died: {self.p.stderr.read().decode(errors='replace')}") from exc
        self.n += 1

    def close(self) -> Path:
        self.p.stdin.close()
        err = self.p.stderr.read().decode(errors="replace")
        rc = self.p.wait()
        if rc != 0:
            raise EncodeError(f"ffmpeg exit {rc}: {err}")
        os.replace(self.tmp, self.out)
        return self.out

    def abort(self) -> None:
        try:
            self.p.kill()
        finally:
            self.p.wait()
            if self.tmp.exists():
                self.tmp.unlink()


def ffprobe(path: str | Path) -> dict:
    out = subprocess.run([_exe("ffprobe"), "-v", "error", "-select_streams", "v:0", "-count_frames",
                          "-show_entries", "stream=codec_name,pix_fmt,width,height,r_frame_rate,nb_read_frames,"
                          "duration:format=duration", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True).stdout
    j = json.loads(out)
    st = j["streams"][0]
    num, den = st["r_frame_rate"].split("/")
    return {"codec": st["codec_name"], "pix_fmt": st["pix_fmt"], "width": int(st["width"]),
            "height": int(st["height"]), "fps": float(num) / float(den), "frames": int(st["nb_read_frames"]),
            "duration_s": float(j["format"]["duration"])}
