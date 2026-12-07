"""Read what's inside a video file with ffprobe."""

from __future__ import annotations

import json
import subprocess
from fractions import Fraction
from typing import List, Optional

from pydantic import BaseModel, Field


class AudioInfo(BaseModel):
    index: int
    channels: int = 2
    lang: str = "und"
    codec: str = ""


TEXT_SUBS = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text"}
BITMAP_SUBS = {"hdmv_pgs_subtitle", "pgssub", "dvd_subtitle", "dvdsub", "dvb_subtitle"}


class SubInfo(BaseModel):
    index: int  # among the file's subtitle streams (0:s:N)
    codec: str = ""
    lang: str = "und"
    forced: bool = False

    @property
    def kind(self) -> str:
        return "text" if self.codec in TEXT_SUBS else ("bitmap" if self.codec in BITMAP_SUBS else "other")


class SourceInfo(BaseModel):
    duration: float = 0.0
    width: int = 0
    height: int = 0
    dar: float = 16 / 9
    fps: float = 0.0
    hdr: bool = False
    audio: List[AudioInfo] = Field(default_factory=list)
    subtitles: List[SubInfo] = Field(default_factory=list)
    chapters: List[float] = Field(default_factory=list)


def _frac(v: Optional[str]) -> float:
    try:
        return float(Fraction(v)) if v and v != "0/0" else 0.0
    except (ValueError, ZeroDivisionError):
        return 0.0


def probe(path: str) -> SourceInfo:
    r = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format",
                        "-show_chapters", path], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {path}: {r.stderr.strip()}")
    d = json.loads(r.stdout)
    info = SourceInfo(duration=float(d.get("format", {}).get("duration") or 0))
    a_i = s_i = 0
    for s in d.get("streams", []):
        if s.get("codec_type") == "video" and not info.width and s.get("disposition", {}).get("attached_pic") != 1:
            info.width, info.height = s.get("width", 0), s.get("height", 0)
            sar = _frac((s.get("sample_aspect_ratio") or "1:1").replace(":", "/")) or 1.0
            info.dar = (info.width * sar / info.height) if info.height else 16 / 9
            info.fps = _frac(s.get("avg_frame_rate")) or _frac(s.get("r_frame_rate"))
            info.hdr = s.get("color_transfer") in ("smpte2084", "arib-std-b67") or any(
                "DOVI" in (sd.get("side_data_type") or "").upper() or "Dolby Vision" in (sd.get("side_data_type") or "")
                for sd in s.get("side_data_list", []))
        elif s.get("codec_type") == "subtitle":
            info.subtitles.append(SubInfo(index=s_i, codec=s.get("codec_name", ""),
                                          lang=(s.get("tags") or {}).get("language", "und"),
                                          forced=bool((s.get("disposition") or {}).get("forced"))))
            s_i += 1
        elif s.get("codec_type") == "audio":
            info.audio.append(AudioInfo(index=a_i, channels=s.get("channels", 2),
                                        lang=(s.get("tags") or {}).get("language", "und"), codec=s.get("codec_name", "")))
            a_i += 1
    info.chapters = [float(c.get("start_time", 0)) for c in d.get("chapters", [])]
    return info
