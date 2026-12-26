"""From DiscContent + MenuSpec to a finished ISO: encode, menus, author, image."""

from __future__ import annotations

import os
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
from dvdmaker.models import DiscContent, DiscType, Track, TVStandard
from dvdmaker.plan import video_kbps
from dvdmaker.probe import probe

LANGS = {"eng": "English", "en": "English", "spa": "Español", "es": "Español", "fre": "Français", "fra": "Français",
         "fr": "Français", "ger": "Deutsch", "deu": "Deutsch", "de": "Deutsch", "ita": "Italiano", "it": "Italiano",
         "por": "Português", "pt": "Português", "jpn": "日本語", "ja": "日本語"}


def _lang_label(code: str, fallback: str = "Subtitles") -> str:
    return LANGS.get((code or "").lower(), code.upper() if code and code != "und" else fallback)


def _check_size(mpg: str, video_kbps: int, seconds: float, index: int) -> None:  # video_kbps: video + audio
    """Say in the log when a title came out much smaller or bigger than planned, which means the
    encoder didn't follow the plan (the picture is softer than promised, or the disc may not fit)."""
    from dvdmaker.logs import log

    try:
        got = os.path.getsize(mpg)
    except OSError:
        return
    if not seconds:
        return
    planned = video_kbps * 1000 / 8 * seconds  # video + audio; muxing adds a little on top
    ratio = got / planned
    msg = "Title %s: %.2f GB, %.0f%% of the planned size"
    if ratio < 0.75:
        log.warning(msg + " (the encoder used less than planned, so the picture is softer than expected)",
                    index, got / 1e9, ratio * 100)
    elif ratio > 1.25:
        log.warning(msg + " (bigger than planned; the disc may not fit)", index, got / 1e9, ratio * 100)
    else:
        log.info(msg, index, got / 1e9, ratio * 100)


def _rank(lang: str, prefs: Optional[List[str]]) -> int:
    """Position of a language in the preference list (2- and 3-letter codes match), else last."""
    if not prefs:
        return 0
    lang = (lang or "").lower()
    for i, p in enumerate(prefs):
        p = p.lower().strip()
        if lang == p or lang[:2] == p[:2] and LANGS.get(lang) == LANGS.get(p):
            return i
    return len(prefs)


Progress = Callable[[str, float], None]  # (stage, 0..1)


def _shorten(t, seconds: float) -> None:
    """Cut a title to its first `seconds` for a test disc. The chapters keep their order and count,
    squeezed into the shorter time (at least a second apart), so the scene menus look and work the same."""
    full = t.duration or 0
    if not full or full <= seconds:
        return
    from dvdmaker.models import Chapter
    out, last = [], -10.0
    for c in sorted(t.chapters, key=lambda c: c.start):
        start = round(c.start * seconds / full, 3)
        if start <= last + 1 or start >= seconds - 1:
            continue  # too close to the one before, or past the end
        out.append(Chapter(start=start, name=c.name, thumb=c.thumb))
        last = start
    t.chapters = out
    t.duration = float(seconds)


def build_disc(content: DiscContent, spec: MenuSpec, workdir: str | Path, iso_path: str | Path,
               disc_type: DiscType = DiscType.DVD5, encoder: Optional[Encoder] = None,
               max_audio_tracks: int = 2, progress: Optional[Progress] = None,
               keep_workdir: bool = False, label: Optional[str] = None, max_subtitles: int = 2,
               audio_langs: Optional[List[str]] = None, subtitle_langs: Optional[List[str]] = None,
               test_seconds: Optional[float] = None) -> Path:
    """test_seconds: build a short test disc - the same menus, but only the first test_seconds
    of each title, with the chapters squeezed into that time so every scene button still works."""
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
    if test_seconds:
        for t in content.titles:
            _shorten(t, test_seconds)
    total = sum(t.duration for t in content.titles)
    n_audio = max(1, min(max_audio_tracks, min((len(i.audio) for i in infos), default=1)))
    # preferred languages first, then the file's own order
    first = infos[0].audio if infos else []
    order = sorted(range(len(first)), key=lambda a: (_rank(first[a].lang, audio_langs), a))[:n_audio] or [0]
    n_audio = len(order)
    audio_kbps = sum(448 if (first and first[a].channels >= 6) else 192 for a in order)
    content.audio_tracks = [Track(lang=first[a].lang, label=_lang_label(first[a].lang, "Audio")
                                  + (" 5.1" if first[a].channels >= 6 else "")) for a in order] if first else content.audio_tracks
    kbps = video_kbps(total, disc_type, audio_kbps + 30)

    # subtitles: the first title's usable tracks, in order (same streams on every title)
    from dvdmaker.authoring.subtitles import add_subtitles, usable
    sub_tracks = sorted(usable(infos[0].subtitles), key=lambda x: (_rank(x.lang, subtitle_langs), x.forced, x.index)) \
        if infos and max_subtitles else []
    if subtitle_langs:  # only the languages asked for, not a fallback to something else
        sub_tracks = [x for x in sub_tracks if _rank(x.lang, subtitle_langs) < len(subtitle_langs)]
    sub_tracks = sub_tracks[:max_subtitles]
    content.subtitle_tracks = [Track(lang=s.lang, label=_lang_label(s.lang) + (" (forced)" if s.forced else ""))
                               for s in sub_tracks]

    where = {Encoder.QSV: "Intel GPU (whole encode)", Encoder.NVIDIA: "NVIDIA GPU decode + CPU encode",
             Encoder.NVIDIA_QSV: "NVIDIA decode + Intel encode", Encoder.CPU: "CPU"}[enc]

    from dvdmaker.logs import log
    log.info("Disc: %s title(s), %.0f min in all, %s, video %s kb/s, encoding on %s", len(content.titles), total / 60,
             disc_type.value, kbps, where)
    log.info("Audio kept: %s · Subtitles kept: %s", ", ".join(t.label for t in content.audio_tracks) or "none",
             ", ".join(t.label for t in content.subtitle_tracks) or "none")
    for i, (t, info) in enumerate(zip(content.titles, infos), start=1):
        log.info("Title %s: %s · %.0f min · %s fps%s · audio %s · subtitles %s", i, t.source, t.duration / 60,
                 f"{info.fps:.3f}" if info.fps else "?", " · HDR" if info.hdr else "",
                 ", ".join(f"{a.lang or 'und'} {a.channels}ch" for a in info.audio) or "none",
                 ", ".join(f"{x.lang or 'und'} ({x.kind})" for x in info.subtitles) or "none")

    mpgs: List[str] = []
    for i, (t, info) in enumerate(zip(content.titles, infos), start=1):
        tdir = work / f"title{i:02d}"
        tdir.mkdir(exist_ok=True)
        job = EncodeJob(
            source=t.source, standard=spec.standard, aspect=spec.aspect, video_kbps=kbps,
            # each title picks its own tracks (mixes combine files with different track layouts)
            audio=[AudioOut(a, channels=info.audio[a].channels)
                   for a in sorted(range(len(info.audio)), key=lambda a: (_rank(info.audio[a].lang, audio_langs), a))[:n_audio]]
            or [AudioOut(0)],
            src_dar=info.dar, hdr=info.hdr, film=spec.standard == TVStandard.NTSC and is_film_rate(info.fps),
            encoder=enc, intel_device=hw.intel_device,
            duration=t.duration if test_seconds else None,
        )
        out = str(work / f"title{i:02d}.mpg")
        run_commands(build_title_commands(job, out, str(tdir)), duration=t.duration,
                     progress=lambda f, i=i: report(f"Encoding title {i} of {len(infos)} · {where}", f))
        audio_kbps = sum(448 if a.channels >= 6 else 192 for a in job.audio)
        _check_size(out, kbps + audio_kbps, t.duration or info.duration, i)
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
    extra = author.intermission_clips(n_audio)
    if extra:
        log.info("Added %s intermission card(s) between the movies", len(extra))
    end = author.end_card(n_audio)  # a 2-second black last chapter, so Next at the end goes on
    report("Authoring disc", 0.0)
    vts = build_video_ts(author, menus, mpgs, work / "DVD", extra, end)
    report("Writing disc image", 0.0)
    label = label or f"{content.title} {content.subtitle or ''} D{content.disc_index}"
    if test_seconds:
        label = f"TEST {label}"
    iso = make_iso(vts, iso_path, label)
    try:  # remember where each title sits, so the disc check can name a bad spot
        from dvdmaker import discmap
        size = lambda f: Path(f).stat().st_size if f and Path(f).exists() else 0
        end_seg = {"name": "the 2-second end card", "seconds": 2, "bytes": size(end)} if end else None
        segs = []
        for t, mpg in zip(content.titles, mpgs):
            segs.append({"name": t.name, "seconds": t.duration, "bytes": size(mpg)})
            if end_seg and not author.one_stream:
                segs.append(dict(end_seg))
        if end_seg and author.one_stream:
            segs.append(end_seg)
        segs += [{"name": "the intermission", "seconds": 0, "bytes": size(x)} for x in extra]
        discmap.build(iso, segs)
    except Exception as e:  # a missing map only makes the check's report less specific
        log.warning("Couldn't map the titles on the disc image: %s", e)
    if not keep_workdir:
        shutil.rmtree(work, ignore_errors=True)
    report("Done", 1.0)
    return iso
