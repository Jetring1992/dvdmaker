"""Where each title sits on a disc image, so a bad spot found by the disc check can be named
("Twice Upon a Christmas, around 1:12:30") instead of given as a percentage.

The map is made right after the image is written and kept in the config folder (not next to the
image, so the Media share only holds .iso files). The titles' video is laid down in the same order
as it was authored, and the encodes are constant bitrate, so a sector's place inside a title's
share of the video gives its time closely enough to find the spot.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import List, Optional, Tuple

from dvdmaker import config

SECTOR = 2048


def _dir() -> Path:
    d = config.CONFIG_DIR / "discmaps"
    d.mkdir(parents=True, exist_ok=True)
    return d


def path_for(iso: str | Path) -> Path:
    return _dir() / (Path(iso).stem + ".json")


def iso_files(iso: str | Path) -> List[Tuple[str, int, int]]:
    """(name, first sector, sectors) for each file in VIDEO_TS, from the image's file table."""
    tool = shutil.which("isoinfo")
    if not tool:
        return []
    r = subprocess.run([tool, "-l", "-i", str(iso)], capture_output=True, text=True)
    out = []
    for line in r.stdout.splitlines():
        m = re.search(r"\s(\d+)\s+\w{3}\s+\d+\s+\d{4}\s+\[\s*(\d+)\s+\d+\]\s+(\S+?)(;\d+)?\s*$", line)
        if m and m.group(3) not in (".", ".."):
            size, extent = int(m.group(1)), int(m.group(2))
            out.append((m.group(3).upper(), extent, (size + SECTOR - 1) // SECTOR))
    return out


def build(iso: str | Path, segments: List[dict]) -> dict:
    """segments: what was authored, in order - {"name", "seconds", "bytes"} per video file.
    Returns (and saves) the map: sector ranges for the menus, the index files and each segment."""
    files = iso_files(iso)
    parts = []
    for name, first, count in files:
        if name.endswith(".IFO") or name.endswith(".BUP"):
            parts.append({"name": "the disc's index files", "first": first, "last": first + count - 1})
        elif name == "VIDEO_TS.VOB" or re.fullmatch(r"VTS_\d\d_0\.VOB", name):
            parts.append({"name": "the menus", "first": first, "last": first + count - 1})
    vobs = sorted((f for f in files if re.fullmatch(r"VTS_\d\d_[1-9]\.VOB", f[0])), key=lambda f: f[1])
    if vobs and segments:
        start = vobs[0][1]
        total = sum(c for _, _, c in vobs)
        made = sum(max(1, s.get("bytes") or 0) for s in segments)
        at = start
        for i, s in enumerate(segments):
            share = total * max(1, s.get("bytes") or 0) / made
            last = start + total - 1 if i == len(segments) - 1 else int(at + share) - 1
            parts.append({"name": s["name"], "first": int(at), "last": last, "seconds": s.get("seconds") or 0})
            at = last + 1
    m = {"iso": Path(iso).name, "parts": sorted(parts, key=lambda p: p["first"])}
    try:
        path_for(iso).write_text(json.dumps(m, indent=1))
    except OSError:
        pass
    return m


def load(iso: str | Path) -> Optional[dict]:
    try:
        return json.loads(path_for(iso).read_text())
    except (OSError, ValueError):
        return None


def remove(iso: str | Path) -> None:
    path_for(iso).unlink(missing_ok=True)


def _clock(t: float) -> str:
    t = int(max(0, t))
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"


def describe(m: Optional[dict], sector: int) -> Optional[str]:
    """'Twice Upon a Christmas, around 1:12:30' for a sector, or None if the map doesn't cover it."""
    if not m:
        return None
    for p in m.get("parts", []):
        if p["first"] <= sector <= p["last"]:
            if p.get("seconds"):
                frac = (sector - p["first"]) / max(1, p["last"] - p["first"] + 1)
                return f"{p['name']}, around {_clock(frac * p['seconds'])}"
            return p["name"]
    return None
