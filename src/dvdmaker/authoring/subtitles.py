"""Put subtitles on the disc as DVD subpicture streams.

* Text subtitles (SRT, ASS, MP4 text) are rendered by spumux with a font.
* Blu-ray PGS subtitles are decoded, scaled to DVD size and turned into
  spumux images by the module adapted from DVDCompress (pgs.py).

Each subtitle becomes one stream (0, 1, ...), muxed into the title's MPEG
after encoding, so it works the same for every encoder.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import List

from dvdmaker.authoring.pgs import convert_pgs_to_spumux_xml
from dvdmaker.models import AspectRatio, TVStandard
from dvdmaker.probe import SubInfo

FONT_CANDIDATES = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/dejavu/DejaVuSans.ttf"]


def usable(subs: List[SubInfo]) -> List[SubInfo]:
    return [s for s in subs if s.kind == "text" or s.codec in ("hdmv_pgs_subtitle", "pgssub")]


def _spumux_font() -> str:
    """spumux looks for fonts in ~/.spumux."""
    home = Path(os.environ.get("HOME", "/root")) / ".spumux"
    home.mkdir(parents=True, exist_ok=True)
    for f in FONT_CANDIDATES:
        if os.path.exists(f):
            dest = home / os.path.basename(f)
            if not dest.exists():
                shutil.copy(f, dest)
            return dest.name
    raise RuntimeError("no font for subtitles (install fonts-dejavu-core)")


def _text_xml(srt: str, standard: TVStandard) -> str:
    pal = standard == TVStandard.PAL
    fps = "25" if pal else "29.97"
    height = 574 if pal else 478  # spumux needs 2 lines less than the frame
    return (f'<subpictures format="{"PAL" if pal else "NTSC"}"><stream><textsub filename="{srt}" characterset="UTF-8" '
            f'fontsize="26.0" font="{_spumux_font()}" horizontal-alignment="center" vertical-alignment="bottom" '
            f'left-margin="60" right-margin="60" top-margin="20" bottom-margin="36" subtitle-fps="{fps}" '
            f'movie-fps="{fps}" movie-width="720" movie-height="{height}" force="no"/></stream></subpictures>\n')


def add_subtitles(mpg: str, source: str, subs: List[SubInfo], standard: TVStandard, aspect: AspectRatio,
                  workdir: str | Path) -> int:
    """Mux subtitle streams into `mpg` in place. Returns how many were added."""
    work = Path(workdir)
    work.mkdir(parents=True, exist_ok=True)
    added = 0
    for sub in subs:
        xml = None
        if sub.kind == "text":
            srt = work / f"sub{sub.index}.srt"
            r = subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-y", "-i", source, "-map", f"0:s:{sub.index}",
                                "-c:s", "srt", str(srt)], capture_output=True)
            if r.returncode == 0 and srt.stat().st_size > 0:
                xml = work / f"sub{sub.index}.xml"
                xml.write_text(_text_xml(str(srt), standard))
        else:
            sup = work / f"sub{sub.index}.sup"
            r = subprocess.run(["ffmpeg", "-hide_banner", "-v", "error", "-y", "-i", source, "-map", f"0:s:{sub.index}",
                                "-c:s", "copy", str(sup)], capture_output=True)
            if r.returncode == 0 and sup.exists():
                out = convert_pgs_to_spumux_xml(str(sup), str(work / f"pgs{sub.index}"), f"s{sub.index}", standard, aspect)
                xml = Path(out) if out else None
        if xml is None:
            continue
        tmp = Path(str(mpg) + ".sub.mpg")
        with open(mpg, "rb") as fin, open(tmp, "wb") as fout:
            r = subprocess.run(["spumux", "-m", "dvd", "-s", str(added), str(xml)], stdin=fin, stdout=fout,
                               stderr=subprocess.PIPE, text=True)
        if r.returncode != 0:
            tmp.unlink(missing_ok=True)
            continue
        os.replace(tmp, mpg)
        added += 1
    return added
