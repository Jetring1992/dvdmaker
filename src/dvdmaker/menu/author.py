"""Build DVD menu files from rendered pages and write the disc's navigation.

For each page:

1. ``ffmpeg`` turns the picture (or a looping clip from the video with the
   page laid over it) plus menu music into a short MPEG-2 menu file;
2. ``spumux`` adds the button highlights as a subpicture stream. On 16:9
   discs a second, letterboxed copy is added so highlights line up on old
   4:3 TVs too;
3. the page becomes a menu PGC in ``dvdauthor.xml`` whose buttons run DVD VM
   commands (play, play all, jump to page, choose audio/subtitles).

Registers used on the disc:
  g1 = 1 while "Play All" is running, g2 = the menu page to return to.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import List, Optional
from xml.sax.saxutils import quoteattr

from PIL import Image

from dvdmaker.menu.render import MenuRenderer, RenderedPage, SpuButton
from dvdmaker.menu.spec import AfterTitle, AudioKind, BackgroundKind, MenuSpec, OnInsert
from dvdmaker.models import AspectRatio, DiscContent, TVStandard


@dataclass
class MenuFile:
    page_id: str
    index: int  # 1-based menu number
    mpg: str
    buttons: List[SpuButton]
    loops: bool
    timeout_to_play_all: bool


def _run(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode != 0:
        raise RuntimeError(f"{cmd[0] if isinstance(cmd, list) else cmd} failed:\n{r.stderr[-2000:]}")
    return r


def _letterbox(img: Image.Image, h: int) -> Image.Image:
    """A 16:9 highlight layer as it appears letterboxed on a 4:3 TV."""
    lb_h = h * 3 // 4
    small = img.resize((img.width, lb_h), Image.NEAREST)
    out = Image.new("RGBA", img.size, (0, 0, 0, 0))
    out.paste(small, (0, (h - lb_h) // 2))
    return out


def _letterbox_button(b: SpuButton, h: int) -> SpuButton:
    off = (h - h * 3 // 4) // 2

    def y(v):
        return off + v * 3 // 4

    y0 = y(b.y0) & ~1
    y1 = y(b.y1) | 1
    return SpuButton(b.name, b.x0, y0, b.x1, y1, b.up, b.down, b.left, b.right, b.action)


def _spumux_xml(standard: TVStandard, hl: str, sel: str, buttons: List[SpuButton]) -> str:
    fmt = "PAL" if standard == TVStandard.PAL else "NTSC"
    rows = "\n".join(
        f'      <button name="{b.name}" x0="{b.x0}" y0="{b.y0}" x1="{b.x1}" y1="{b.y1}" '
        f'up="{b.up}" down="{b.down}" left="{b.left}" right="{b.right}"/>'
        for b in buttons
    )
    return (f'<subpictures format="{fmt}">\n  <stream>\n'
            f'    <spu start="00:00:00.00" force="yes" highlight={quoteattr(hl)} select={quoteattr(sel)}>\n'
            f"{rows}\n    </spu>\n  </stream>\n</subpictures>\n")


class MenuAuthor:
    def __init__(self, spec: MenuSpec, content: DiscContent, workdir: str | Path,
                 motion_source: Optional[str] = None):
        self.spec = spec
        self.content = content
        self.dir = Path(workdir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.renderer = MenuRenderer(spec, content)
        self.motion_source = motion_source
        self.wide = spec.aspect == AspectRatio.RATIO_16_9
        self.H = self.renderer.H

    # ---- audio for the menu loop

    def _audio_source(self) -> Optional[str]:
        a = self.spec.audio
        if a.kind == AudioKind.THEME:
            if not self.content.theme_song and not getattr(self, "_told_no_theme", False):
                from dvdmaker.logs import log
                log.warning("No theme song from the media server for %s, so the menus are silent. "
                            "Pick 'Your own music' in the Menu Designer to add some.", self.content.title)
                self._told_no_theme = True
            return self.content.theme_song
        if a.kind == AudioKind.FILE:
            return a.file
        return None

    def _duration(self, is_main: bool) -> float:
        b = self.spec.behaviour
        if is_main and b.timeout:
            return float(b.timeout)
        if self.spec.background.kind == BackgroundKind.MOTION and self.motion_source:
            return self.spec.background.motion_length
        if self._audio_source() or (self.spec.audio.kind == AudioKind.CLIP and self.motion_source):
            return self.spec.audio.length
        return 1.0

    # ---- one page

    def _menu_video(self, page: RenderedPage, out: Path, duration: float):
        pal = self.spec.standard == TVStandard.PAL
        fps = "25" if pal else "30000/1001"
        aspect = "16:9" if self.wide else "4:3"
        sar = ("64/45" if self.wide else "16/15") if pal else ("32/27" if self.wide else "8/9")
        still = self.dir / f"{page.id}.png"
        page.still.save(still)
        motion = self.spec.background.kind == BackgroundKind.MOTION and self.motion_source
        cmd = ["ffmpeg", "-hide_banner", "-y", "-nostdin"]
        if motion:
            overlay = self.dir / f"{page.id}-overlay.png"
            page.overlay.save(overlay)
            dw = self.renderer.DW
            cmd += ["-ss", str(self.spec.background.motion_start), "-t", str(duration), "-i", self.motion_source,
                    "-loop", "1", "-i", str(overlay)]
            blur = self.spec.background.blur
            bl = f",gblur=sigma={blur}" if blur else ""
            vf = (f"[0:v]scale={dw}:{self.H}:force_original_aspect_ratio=increase,crop={dw}:{self.H}{bl},"
                  f"scale=720:{self.H},setsar=1[bg];[bg][1:v]overlay=shortest=1,setsar={sar},format=yuv420p[v]")
            vmap = ["-filter_complex", vf, "-map", "[v]"]
            next_input = 2
        else:
            cmd += ["-loop", "1", "-framerate", fps, "-i", str(still)]
            vmap = ["-map", "0:v", "-vf", f"setsar={sar},format=yuv420p"]
            next_input = 1
        src = self._audio_source()
        a = self.spec.audio
        afilters = [f"volume={a.volume:.2f}"]
        if a.fade and duration > 4:
            afilters += [f"afade=t=in:d=1.5", f"afade=t=out:st={max(0.0, duration - 2):.2f}:d=2"]
        if src:
            cmd += ["-stream_loop", "-1", "-i", src]
            amap = ["-map", f"{next_input}:a:0", "-af", ",".join(afilters)]
        elif a.kind == AudioKind.CLIP and motion:
            amap = ["-map", "0:a:0?", "-af", ",".join(afilters)]
        else:
            cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
            amap = ["-map", f"{next_input}:a:0"]
        cmd += vmap + amap + [
            "-t", f"{duration:.3f}", "-r", fps,
            "-c:v", "mpeg2video", "-b:v", "7000k" if motion else "4000k", "-maxrate", "8000k", "-bufsize", "1835k",
            "-g", "12" if pal else "15", "-aspect", aspect,
            "-c:a", "ac3", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-f", "dvd", "-muxrate", "10080000", "-packetsize", "2048", str(out),
        ]
        _run(cmd)

    def _spumux(self, page: RenderedPage, src: Path, out: Path):
        hl, sel = self.dir / f"{page.id}-hl.png", self.dir / f"{page.id}-sel.png"
        page.highlight.save(hl)
        page.select.save(sel)
        streams = [(page.buttons, hl, sel)]
        if self.wide:
            hl_lb, sel_lb = self.dir / f"{page.id}-hl-lb.png", self.dir / f"{page.id}-sel-lb.png"
            _letterbox(page.highlight, self.H).save(hl_lb)
            _letterbox(page.select, self.H).save(sel_lb)
            streams.append(([_letterbox_button(b, self.H) for b in page.buttons], hl_lb, sel_lb))
        cur = src
        for sid, (buttons, h, s) in enumerate(streams):
            xml = self.dir / f"{page.id}-spu{sid}.xml"
            xml.write_text(_spumux_xml(self.spec.standard, str(h), str(s), buttons))
            nxt = self.dir / f"{page.id}-s{sid}.mpg" if sid < len(streams) - 1 else out
            with open(cur, "rb") as fin, open(nxt, "wb") as fout:
                r = subprocess.run(["spumux", "-m", "dvd", "-s", str(sid), str(xml)], stdin=fin, stdout=fout,
                                   stderr=subprocess.PIPE, text=True)
            if r.returncode != 0:
                raise RuntimeError(f"spumux failed:\n{r.stderr[-2000:]}")
            if cur != src:
                os.remove(cur)
            cur = nxt

    def build(self) -> List[MenuFile]:
        files = []
        pages = self.renderer.render_all()
        for i, page in enumerate(pages, start=1):
            is_main = page.id == "main"
            duration = self._duration(is_main)
            raw = self.dir / f"{page.id}-raw.mpg"
            final = self.dir / f"menu-{i:02d}-{page.id}.mpg"
            self._menu_video(page, raw, duration)
            self._spumux(page, raw, final)
            raw.unlink(missing_ok=True)
            page.preview.save(self.dir / f"preview-{i:02d}-{page.id}.png")
            files.append(MenuFile(page.id, i, str(final), page.buttons, loops=duration > 1.0,
                                  timeout_to_play_all=is_main and self.spec.behaviour.timeout > 0))
        return files

    # ---- navigation

    def command(self, b: SpuButton, page_index: int) -> str:
        a = b.action
        back = f"g2 = {page_index}; "
        if a.kind == "play_all":
            return back + "g1 = 1; jump title 1;"
        if a.kind == "play":
            if self.one_stream:
                return back + f"g1 = 0; jump title 1 chapter {self.episode_chapter(int(a.arg))};"
            return back + f"g1 = 0; jump title {int(a.arg) + 1};"
        if a.kind == "scene":
            if isinstance(a.arg, str) and ":" in a.arg:  # double features: "movie:chapter"
                k, ch = a.arg.split(":")
                return back + f"g1 = 0; jump title {int(k) + 1} chapter {int(ch)};"
            return back + f"g1 = 0; jump title 1 chapter {int(a.arg)};"
        if a.kind == "page":
            return f"jump menu {self.renderer.page_index(str(a.arg))};"
        if a.kind == "audio":
            return f"audio = {int(a.arg)}; jump menu {page_index};"
        if a.kind == "subtitle":
            n = int(a.arg)
            v = 0 if n < 0 else 64 + n  # g3 remembers it, so each title can set it again when it starts
            return f"g3 = {v}; subtitle = g3; jump menu {page_index};"
        raise ValueError(a.kind)

    def vmgm_xml(self, files: List[MenuFile]) -> str:
        """The VMGM section: first-play behaviour plus every menu page."""
        s = self.spec
        fmt = "pal" if s.standard == TVStandard.PAL else "ntsc"
        video = f'<video format="{fmt}" aspect="16:9" widescreen="nopanscan"/>' if self.wide else \
            f'<video format="{fmt}" aspect="4:3"/>'
        subp = '<subpicture><stream id="0" mode="widescreen"/><stream id="1" mode="letterbox"/></subpicture>' \
            if self.wide else ""
        fpc = {
            OnInsert.MENU: "g1 = 0; g2 = 0; jump menu 1;",
            OnInsert.PLAY: "g1 = 0; g2 = 0; jump title 1;",
            OnInsert.PLAY_ALL: "g1 = 1; g2 = 0; jump title 1;",
        }[s.behaviour.on_insert]
        # Set the subtitle state ourselves: otherwise many players switch subtitles on when their
        # language matches the player's own language setting. 64 = show stream 0; 0 = stream 0, hidden.
        # g3 keeps the choice, and every title sets subtitle = g3 as it starts, because some players
        # switch subtitles back on by themselves at the start of a title.
        fpc = ("g3 = 64; " if s.behaviour.subtitles_on else "g3 = 0; ") + "subtitle = g3; " + fpc
        out = [f"  <vmgm>", f"    <fpc>{fpc}</fpc>", "    <menus>", f"      {video}",
               '      <audio format="ac3" lang="en"/>']
        if subp:
            out.append(f"      {subp}")
        for f in files:
            entry = ' entry="title"' if f.index == 1 else ""
            out.append(f"      <pgc{entry}>")
            if f.index == 1 and len(files) > 1:
                # come back to the page the viewer started playback from
                jumps = " ".join(f"if (g2 == {m.index}) {{ g2 = 0; jump menu {m.index}; }}" for m in files[1:])
                out.append(f"        <pre>{jumps}</pre>")
            for b in f.buttons:
                out.append(f'        <button name="{b.name}">{self.command(b, f.index)}</button>')
            if f.loops:
                out.append(f'        <vob file={quoteattr(f.mpg)}/>')
                post = "g1 = 1; g2 = 0; jump title 1;" if f.timeout_to_play_all else "jump cell 1;"
                out.append(f"        <post>{post}</post>")
            else:
                out.append(f'        <vob file={quoteattr(f.mpg)} pause="inf"/>')
            out.append("      </pgc>")
        if self.bounce_menu:
            # where an episode's last cell goes: carry on with Play All, otherwise show the menu
            out += ["      <pgc>", "        <pre>if (g1 == 1) resume; jump menu 1;</pre>", "      </pgc>"]
        out += ["    </menus>", "  </vmgm>"]
        return "\n".join(out)

    # ---- episodes in one stream: the remote's Next button goes from the last scene of an
    # episode to the start of the next one. Each episode starts a chapter; a command on its last
    # cell goes back to the menu unless Play All (g1 = 1) or "Next episode" is on.

    MAX_CHAPTERS = 98  # DVD limit per title is 99; one is kept for the 2-second end chapter

    @property
    def one_stream(self) -> bool:
        return self.content.is_series and len(self.content.titles) <= self.MAX_CHAPTERS

    @cached_property
    def episode_points(self) -> List[List[float]]:
        """Chapter start times for each episode (the first is 0), at most 99 in all."""
        eps = []
        for t in self.content.titles:
            d = t.duration or 1.0
            eps.append(sorted({0.0, *[c.start for c in t.chapters if 0 <= c.start < d - 1]}))
        if sum(map(len, eps)) > self.MAX_CHAPTERS:  # keep every episode's start, thin the scene marks evenly
            per = max(0, (self.MAX_CHAPTERS - len(eps)) // len(eps))
            thin = lambda xs: [xs[round(j * len(xs) / per)] for j in range(per)] if per and len(xs) > per else xs[:per]
            eps = [[p[0]] + thin(p[1:]) for p in eps]
        return eps

    def episode_chapter(self, i: int) -> int:
        """The chapter where episode i (0-based) starts."""
        return 1 + sum(len(p) for p in self.episode_points[:i])

    @property
    def bounce_menu(self) -> Optional[int]:
        """A command-only VMGM menu after the real pages. A cell command can only be one VM
        instruction, so an episode's last cell calls this, and it decides: Play All carries on
        (resume), otherwise the menu."""
        if not self.one_stream or len(self.content.titles) < 2 or self.spec.behaviour.after_title == AfterTitle.NEXT:
            return None
        return len(self.renderer.plans) + 1

    def episode_end_command(self, index: int, count: int) -> str:
        """Command on the last cell of episode `index` (1-based) in the one-stream layout.
        Pressing Next skips cell commands, so Next always goes on to the next episode."""
        if index == count or not self.bounce_menu:
            return ""
        return f"call vmgm menu {self.bounce_menu};"

    @property
    def intermissions(self) -> bool:
        c = self.content
        return c.features and len(c.titles) > 1 and self.spec.behaviour.intermission

    def intermission_clips(self, audio_streams: int = 1, seconds: float = 8.0) -> List[str]:
        """Double features: one short card per gap between movies ("Intermission · Up next").
        They become extra titles after the movies, with as many (silent) audio streams as the movies."""
        if not self.intermissions:
            return []
        out = []
        for k in range(1, len(self.content.titles)):
            still = self.dir / f"intermission-{k}.png"
            self.renderer.intermission(k).save(still)
            out.append(self._still_clip(still, self.dir / f"intermission-{k}.mpg", seconds, audio_streams))
        return out

    def end_card(self, audio_streams: int = 1, seconds: float = 2.0) -> str:
        """Two seconds of black (silent) added as a last chapter to every title. Pressing Next on
        the final real chapter lands here, it ends at once, and the disc moves on: to the menu,
        or to the next movie. Players won't skip past a title's last chapter by themselves."""
        from PIL import Image

        still = self.dir / "end.png"
        Image.new("RGB", (720, self.renderer.H), (0, 0, 0)).save(still)
        return self._still_clip(still, self.dir / "end.mpg", seconds, audio_streams)

    def _still_clip(self, still: Path, mpg: Path, seconds: float, audio_streams: int) -> str:
        """A still picture as a DVD title clip, with as many silent audio streams as the movies."""
        pal = self.spec.standard == TVStandard.PAL
        fps = "25" if pal else "30000/1001"
        sar = ("64/45" if self.wide else "16/15") if pal else ("32/27" if self.wide else "8/9")
        cmd = ["ffmpeg", "-hide_banner", "-y", "-nostdin", "-loop", "1", "-framerate", fps, "-i", str(still)]
        for _ in range(max(1, audio_streams)):
            cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
        cmd += ["-map", "0:v"] + sum((["-map", f"{i + 1}:a"] for i in range(max(1, audio_streams))), [])
        cmd += ["-vf", f"setsar={sar},format=yuv420p", "-t", f"{seconds:.2f}", "-r", fps,
                "-c:v", "mpeg2video", "-b:v", "4000k", "-maxrate", "8000k", "-bufsize", "1835k",
                "-g", "12" if pal else "15", "-aspect", "16:9" if self.wide else "4:3",
                "-c:a", "ac3", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-f", "dvd", "-muxrate", "10080000", "-packetsize", "2048", str(mpg)]
        _run(cmd)
        return str(mpg)

    def title_post(self, index: int, count: int) -> str:
        """What happens when title `index` (1-based) ends."""
        c = self.content
        if c.features:
            n = len(c.titles)
            if index > n:  # an intermission card: on to the next movie
                return f"jump title {index - n + 1};"
            if index == n:
                return "g1 = 0; call vmgm menu entry title;"
            nxt = n + index if self.intermissions else index + 1
            if self.spec.behaviour.after_title == AfterTitle.NEXT:  # always on to the next movie
                return f"g1 = 1; jump title {nxt};"
            return f"if (g1 == 1) jump title {nxt}; call vmgm menu entry title;"
        last = index == count
        if self.spec.behaviour.after_title == AfterTitle.NEXT and not last:
            return f"jump title {index + 1};"
        if last:
            return "g1 = 0; call vmgm menu entry title;"
        return f"if (g1 == 1) jump title {index + 1}; call vmgm menu entry title;"
