"""From DiscContent + MenuSpec to a finished ISO: encode, menus, author, image."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Callable, List, Optional

from dvdmaker.authoring.dvd import build_video_ts, make_iso
from dvdmaker.encode.ffmpeg import AudioOut, EncodeJob, build_title_commands
from dvdmaker.encode.hardware import Encoder, detect
from dvdmaker.encode.pulldown import is_film_rate
from dvdmaker.encode.run import run_commands
from dvdmaker.menu.author import MenuAuthor
from dvdmaker.menu.spec import BackgroundKind, MenuSpec
from dvdmaker.models import DiscContent, DiscType, TVStandard
from dvdmaker.plan import video_kbps
from dvdmaker.probe import probe

LANGS = {"eng": "English", "en": "English", "spa": "Español", "es": "Español", "fre": "Français", "fra": "Français",
         "fr": "Français", "ger": "Deutsch", "deu": "Deutsch", "de": "Deutsch", "ita": "Italiano", "it": "Italiano",
         "por": "Português", "pt": "Português", "jpn": "日本語", "ja": "日本語"}


def _lang_label(code: str) -> str:
    return LANGS.get((code or "").lower(), (code or "Subtitles").upper() if code and code != "und" else "Subtitles")


Progress = Callable[[str, float], None]  # (stage, 0..1)


def build_disc(content: DiscContent, spec: MenuSpec, workdir: str | Path, iso_path: str | Path,
               disc_type: DiscType = DiscType.DVD5, encoder: Optional[Encoder] = None,
               max_audio_tracks: int = 2, progress: Optional[Progress] = None,
               keep_workdir: bool = False, label: Optional[str] = None, max_subtitles: int = 2) -> Path:
    work = Path(workdir)
    work.mkdir(parents=True, exist_ok=True)
    hw = detect()
    enc = encoder or hw.best
    report = progress or (lambda stage, frac: None)

    infos = [probe(t.source) for t in content.titles]
    for t, info in zip(content.titles, infos):
        t.duration = t.duration or info.duration
        if not t.chapters and info.chapters:
            from dvdmaker.models import Chapter
            t.chapters = [Chapter(start=c) for c in info.chapters]
    total = sum(t.duration for t in content.titles)
    n_audio = max(1, min(max_audio_tracks, min((len(i.audio) for i in infos), default=1)))
    audio_kbps = sum(448 if (infos[0].audio[i].channels >= 6 if infos[0].audio else False) else 192
                     for i in range(n_audio))
    kbps = video_kbps(total, disc_type, audio_kbps + 30)

    # subtitles: the first title's usable tracks, in order (same streams on every title)
    from dvdmaker.authoring.subtitles import add_subtitles, usable
    from dvdmaker.models import Track
    sub_tracks = usable(infos[0].subtitles)[:max_subtitles] if infos and max_subtitles else []
    content.subtitle_tracks = [Track(lang=s.lang, label=_lang_label(s.lang) + (" (forced)" if s.forced else ""))
                               for s in sub_tracks]

    mpgs: List[str] = []
    for i, (t, info) in enumerate(zip(content.titles, infos), start=1):
        tdir = work / f"title{i:02d}"
        tdir.mkdir(exist_ok=True)
        job = EncodeJob(
            source=t.source, standard=spec.standard, aspect=spec.aspect, video_kbps=kbps,
            audio=[AudioOut(a, channels=info.audio[a].channels if a < len(info.audio) else 2) for a in range(n_audio)],
            src_dar=info.dar, hdr=info.hdr, film=spec.standard == TVStandard.NTSC and is_film_rate(info.fps),
            encoder=enc, intel_device=hw.intel_device,
        )
        out = str(work / f"title{i:02d}.mpg")
        run_commands(build_title_commands(job, out, str(tdir)), duration=t.duration,
                     progress=lambda f, i=i: report(f"Encoding title {i} of {len(infos)}", f))
        if sub_tracks:
            report(f"Adding subtitles to title {i}", 0.0)
            wanted = [next((x for x in info.subtitles if x.lang == s.lang and x.kind == s.kind), None) for s in sub_tracks]
            add_subtitles(out, t.source, [w for w in wanted if w], spec.standard, spec.aspect, tdir / "subs")
        if not keep_workdir:
            shutil.rmtree(tdir, ignore_errors=True)
        mpgs.append(out)

    report("Building menus", 0.0)
    motion = content.titles[0].source if spec.background.kind == BackgroundKind.MOTION else None
    author = MenuAuthor(spec, content, work / "menus", motion_source=motion)
    menus = author.build()
    report("Authoring disc", 0.0)
    vts = build_video_ts(author, menus, mpgs, work / "DVD")
    report("Writing disc image", 0.0)
    label = label or f"{content.title} {content.subtitle or ''} D{content.disc_index}"
    iso = make_iso(vts, iso_path, label)
    if not keep_workdir:
        shutil.rmtree(work, ignore_errors=True)
    report("Done", 1.0)
    return iso
