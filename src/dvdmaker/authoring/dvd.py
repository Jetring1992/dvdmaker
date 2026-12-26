"""Assemble menus and encoded titles into VIDEO_TS and an ISO image."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import List, Optional, Sequence
from xml.sax.saxutils import quoteattr

from dvdmaker.menu.author import MenuAuthor, MenuFile
from dvdmaker.models import AspectRatio, DiscContent, TVStandard


def chapters_attr(starts: Sequence[float], duration: float, every: float = 300.0) -> str:
    """dvdauthor chapter list. Uses the given chapter starts, else one every 5 minutes."""
    pts = sorted({0.0, *[s for s in starts if 0 <= s < duration - 1]}) if starts else \
        [i * every for i in range(int(duration // every) + 1)]

    def ts(t: float) -> str:
        t = max(0.0, t)
        return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:06.3f}"

    return ",".join(ts(p) for p in pts)


def _ts(t: float) -> str:
    t = max(0.0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:06.3f}"


def _lang(code: str) -> str:
    code = (code or "en").lower()
    table = {"eng": "en", "spa": "es", "fre": "fr", "fra": "fr", "ger": "de", "deu": "de", "ita": "it",
             "jpn": "ja", "por": "pt", "chi": "zh", "zho": "zh", "kor": "ko", "rus": "ru"}
    return table.get(code, code[:2])


def dvdauthor_xml(author: MenuAuthor, menus: List[MenuFile], titles: List[str], dest: str,
                  extra: Sequence[str] = (), end_card: Optional[str] = None) -> str:
    spec, content = author.spec, author.content
    fmt = "pal" if spec.standard == TVStandard.PAL else "ntsc"
    wide = spec.aspect == AspectRatio.RATIO_16_9
    video = f'<video format="{fmt}" aspect="16:9" widescreen="nopanscan"/>' if wide else \
        f'<video format="{fmt}" aspect="4:3"/>'
    lines = [f'<dvdauthor dest={quoteattr(dest)} jumppad="yes">', author.vmgm_xml(menus), "  <titleset>",
             "    <menus>", f"      {video}", '      <pgc entry="root"><pre>jump vmgm menu entry title;</pre></pgc>',
             "    </menus>", "    <titles>", f"      {video}"]
    for tr in content.audio_tracks or []:
        lines.append(f'      <audio lang="{_lang(tr.lang)}"/>')
    for tr in content.subtitle_tracks or []:
        lines.append(f'      <subpicture lang="{_lang(tr.lang)}"/>')
    n = len(titles)
    if author.one_stream:
        lines.append("      <pgc>")
        lines.append("        <pre>subtitle = g3;</pre>")  # the remembered subtitle choice, every title
        for i, (mpg, pts) in enumerate(zip(titles, author.episode_points), start=1):
            lines.append(f"        <vob file={quoteattr(mpg)}>")
            for k, st in enumerate(pts):
                end = f" end={quoteattr(_ts(pts[k + 1]))}" if k + 1 < len(pts) else ""
                cmd = author.episode_end_command(i, n) if k == len(pts) - 1 else ""
                cell = f"          <cell start={quoteattr(_ts(st))}{end} chapter=\"1\""
                lines.append(f"{cell}>{cmd}</cell>" if cmd else f"{cell}/>")
            lines.append("        </vob>")
        if end_card:  # Next on the last episode's last scene lands here, then the post runs
            lines.append(f"        <vob file={quoteattr(end_card)} chapters=\"0\"/>")
        lines.append(f"        <post>{author.title_post(n, n)}</post>")
        lines.append("      </pgc>")
        titles = []
    for i, (mpg, t) in enumerate(zip(titles, content.titles), start=1):
        starts = [c.start for c in t.chapters][: author.MAX_CHAPTERS]
        chaps = chapters_attr(starts, t.duration or 1.0)
        lines.append("      <pgc>")
        lines.append("        <pre>subtitle = g3;</pre>")  # the remembered subtitle choice, every title
        lines.append(f"        <vob file={quoteattr(mpg)} chapters={quoteattr(chaps)}/>")
        if end_card:  # Next on the last scene lands here, then the post runs (menu or next movie)
            lines.append(f"        <vob file={quoteattr(end_card)} chapters=\"0\"/>")
        lines.append(f"        <post>{author.title_post(i, n)}</post>")
        lines.append("      </pgc>")
    for j, mpg in enumerate(extra, start=n + 1):  # intermission cards between double-feature movies
        lines.append("      <pgc>")
        lines.append("        <pre>subtitle = g3;</pre>")  # the remembered subtitle choice, every title
        lines.append(f"        <vob file={quoteattr(mpg)}/>")
        lines.append(f"        <post>{author.title_post(j, n)}</post>")
        lines.append("      </pgc>")
    lines += ["    </titles>", "  </titleset>", "</dvdauthor>"]
    return "\n".join(lines) + "\n"


def build_video_ts(author: MenuAuthor, menus: List[MenuFile], titles: List[str], out_dir: str | Path,
                   extra: Sequence[str] = (), end_card: Optional[str] = None) -> Path:
    out = Path(out_dir)
    if out.exists():
        shutil.rmtree(out)
    xml = author.dir / "dvdauthor.xml"
    xml.write_text(dvdauthor_xml(author, menus, titles, str(out), extra, end_card))
    r = subprocess.run(["dvdauthor", "-x", str(xml)], capture_output=True, text=True,
                       env={"VIDEO_FORMAT": "PAL" if author.spec.standard == TVStandard.PAL else "NTSC",
                            "PATH": "/usr/bin:/bin:/usr/local/bin"})
    (author.dir / "dvdauthor.log").write_text(r.stdout + r.stderr)
    if r.returncode != 0:
        raise RuntimeError(f"dvdauthor failed:\n{(r.stdout + r.stderr)[-3000:]}")
    return out


def make_iso(video_ts_parent: str | Path, iso: str | Path, label: str) -> Path:
    label = "".join(ch for ch in label.upper().replace(" ", "_").replace("-", "_") if ch.isalnum() or ch == "_")[:32] or "DVD_VIDEO"
    # genisoimage's -dvd-video orders and pads the VIDEO_TS files the way players expect
    tool = shutil.which("genisoimage") or shutil.which("mkisofs")
    if not tool:
        raise RuntimeError("genisoimage is not installed")
    r = subprocess.run([tool, "-dvd-video", "-udf", "-V", label, "-o", str(iso), str(video_ts_parent)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"genisoimage failed:\n{r.stderr[-2000:]}")
    return Path(iso)
