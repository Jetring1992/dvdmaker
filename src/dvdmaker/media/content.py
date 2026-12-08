"""Turn a movie or a TV season on a media server into DiscContent: artwork,
episode stills, chapter thumbnails, theme song and the files to encode.

Everything is downloaded into a folder so the menu renderer and encoder work
on local files. Anything the server doesn't have (chapter images, episode
stills) is grabbed from the video itself with ffmpeg.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import List, Optional

import httpx

from dvdmaker.media.base import Item, MediaServer, PathMapping, map_path
from dvdmaker.models import Chapter, DiscContent, DiscTitle, DiscType, Track
from dvdmaker.plan import DiscPlan, Priority, plan

MEDIA_ROOT = os.environ.get("DVDMAKER_MEDIA", "/media")

LANG_NAMES = {"en": "English", "eng": "English", "es": "Español", "spa": "Español", "fr": "Français",
              "fre": "Français", "fra": "Français", "de": "Deutsch", "ger": "Deutsch", "deu": "Deutsch",
              "it": "Italiano", "ita": "Italiano", "ja": "日本語", "jpn": "日本語", "pt": "Português",
              "por": "Português", "und": "Audio"}


def resolve_path(server_path: str, mappings: List[PathMapping], root: str = MEDIA_ROOT) -> str:
    """Where a file the media server reports lives inside DVD Maker.

    Uses the configured mappings first. Otherwise it tries the end of the
    server's path under the media root: for /data/movies/X/X.mkv it tries
    /media/data/movies/X/X.mkv, /media/movies/X/X.mkv, /media/X/X.mkv, ...
    so most setups need no mapping at all.
    """
    mapped = map_path(server_path, mappings)
    if os.path.exists(mapped):
        return mapped
    parts = [p for p in server_path.replace("\\", "/").split("/") if p]
    for i in range(len(parts)):
        candidate = os.path.join(root, *parts[i:])
        if os.path.exists(candidate):
            return candidate
    for i in range(len(parts)):  # same again, ignoring upper/lower case (/movies vs /Movies)
        candidate = _join_nocase(root, parts[i:])
        if candidate:
            return candidate
    raise FileNotFoundError(
        f"Can't find {server_path} inside DVD Maker. Check the /media mapping, or add a path mapping "
        f"(the folder Plex sees -> the folder under {root}).")


def _join_nocase(root: str, parts: List[str]) -> Optional[str]:
    cur = root
    for part in parts:
        exact = os.path.join(cur, part)
        if os.path.exists(exact):
            cur = exact
            continue
        try:
            match = next((e for e in os.listdir(cur) if e.lower() == part.lower()), None)
        except OSError:
            return None
        if match is None:
            return None
        cur = os.path.join(cur, match)
    return cur


def grab_frame(src: str, t: float, dest: str, hdr: bool = False) -> Optional[str]:
    """A 640x360 still from the video, for chapter / episode thumbnails."""
    tm = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,"
          "zscale=t=bt709:m=bt709:r=tv,format=yuv420p," if hdr else "")
    cmd = ["ffmpeg", "-hide_banner", "-v", "error", "-y", "-ss", f"{max(0.0, t):.2f}", "-i", src, "-frames:v", "1",
           "-vf", f"{tm}scale=640:360:force_original_aspect_ratio=increase,crop=640:360", "-q:v", "3", dest]
    try:
        if subprocess.run(cmd, capture_output=True, timeout=120).returncode == 0 and os.path.exists(dest):
            return dest
    except subprocess.SubprocessError:
        pass
    return None


async def _fetch(server: MediaServer, url: Optional[str], dest: Path) -> Optional[str]:
    if not url:
        return None
    if dest.exists() and dest.stat().st_size > 0:
        return str(dest)
    try:
        await server.download(url, str(dest))
        return str(dest) if dest.stat().st_size > 0 else None
    except (httpx.HTTPError, OSError):
        return None


def _track_label(lang: str, title: str, channels: int) -> str:
    name = LANG_NAMES.get((lang or "und").lower(), (lang or "Audio").upper())
    extra = "5.1" if channels >= 6 else ("Stereo" if channels == 2 else "Mono" if channels == 1 else "")
    if title and len(title) <= 24 and "(" not in title:
        return title
    return f"{name} {extra}".strip()


def _keyframes_near(src: str, targets: List[float], window: float) -> List[float]:
    """Keyframe times in the source near each target. Encoders put keyframes on scene cuts,
    so these are where a new shot starts. Reads only small windows of the file, so it's quick."""
    if not targets or not src or not os.path.exists(src):
        return []
    intervals = ",".join(f"{max(0.0, t - window):.2f}%+{2 * window:.2f}" for t in targets)
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-read_intervals", intervals,
                            "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", src],
                           capture_output=True, text=True, timeout=180)
    except (subprocess.SubprocessError, OSError):
        return []
    out = []
    for line in r.stdout.splitlines():
        parts = line.split(",")
        if len(parts) >= 2 and "K" in parts[1]:
            try:
                out.append(float(parts[0]))
            except ValueError:
                pass
    return sorted(set(out))


def scene_marks(src: str, duration: float, existing: List[tuple], every: float) -> List[tuple]:
    """Scene points through the whole video: the file's/server's chapters, plus one about every
    `every` seconds wherever they're further apart, each moved to the nearest shot change.

    `existing` and the result are (start, name, thumb_url) tuples."""
    marks = sorted(existing, key=lambda m: m[0]) or [(0.0, None, None)]
    if marks[0][0] > 30:
        marks.insert(0, (0.0, None, None))
    if every <= 0 or duration <= 0:
        return marks
    end = max(duration - 90.0, marks[-1][0])  # no scene in the last minute and a half
    bounds = [m[0] for m in marks if m[0] < end] + [end]
    targets = []
    for a, b in zip(bounds, bounds[1:]):
        if b - a > every * 1.5:
            k = round((b - a) / every)
            targets += [a + j * (b - a) / k for j in range(1, k)]
    if not targets:
        return marks
    window = min(20.0, every / 4)
    keys = _keyframes_near(src, targets, window)
    added = []
    for t in targets:
        near = min(keys, key=lambda k: abs(k - t), default=None)
        added.append((near if near is not None and abs(near - t) <= window else t, None, None))
    return sorted(marks + added, key=lambda m: m[0])


async def _chapters(server: MediaServer, it: Item, src: str, art: Path, tag: str, every: float = 300.0) -> List[Chapter]:
    """Scene points with thumbnails: the server's chapters plus automatic ones (see scene_marks)."""
    starts = scene_marks(src, it.duration, [(c.start, c.name, c.thumb) for c in it.chapters], every)
    out = []
    for n, (start, name, thumb_url) in enumerate(starts, start=1):
        dest = art / f"{tag}-ch{n:02d}.jpg"
        thumb = await _fetch(server, thumb_url, dest) or grab_frame(src, start + 8, str(dest), it.hdr)
        if name and name.lower().startswith("chapter "):
            name = None
        out.append(Chapter(start=start, name=name, thumb=thumb))
    return out


def _episode_chapters(src: str, it: Item, every: float) -> List[Chapter]:
    return [Chapter(start=st, name=n) for st, n, _ in
            scene_marks(src, it.duration, [(c.start, c.name, None) for c in it.chapters], every)]


async def movie_content(server: MediaServer, item_id: str, folder: str | Path,
                        mappings: List[PathMapping] = (), max_audio: int = 2, scene_every: float = 300.0) -> DiscContent:
    art = Path(folder)
    art.mkdir(parents=True, exist_ok=True)
    it = await server.item(item_id)
    src = resolve_path(it.path or "", list(mappings))
    chapters = await _chapters(server, it, src, art, "movie", scene_every)
    return DiscContent(
        title=it.name, year=str(it.year) if it.year else None, synopsis=it.overview,
        backdrop=await _fetch(server, it.images.get("backdrop"), art / "backdrop.jpg"),
        poster=await _fetch(server, it.images.get("poster"), art / "poster.jpg"),
        logo=await _fetch(server, it.images.get("logo"), art / "logo.png"),
        theme_song=await _fetch(server, it.theme_song, art / "theme.mp3"),
        titles=[DiscTitle(name=it.name, duration=it.duration, source=src, chapters=chapters)],
        audio_tracks=[Track(lang=a.lang, label=_track_label(a.lang, a.title, a.channels)) for a in it.audio[:max_audio]],
    )


async def season_contents(server: MediaServer, show_id: str, season: int, folder: str | Path,
                          mappings: List[PathMapping] = (), disc_type: DiscType = DiscType.DVD5,
                          priority: Priority = Priority.BALANCED, max_audio: int = 2,
                          scene_every: float = 300.0) -> tuple[List[DiscContent], DiscPlan]:
    """One DiscContent per disc for a season, split by the planner."""
    art = Path(folder)
    art.mkdir(parents=True, exist_ok=True)
    show = await server.item(show_id)
    seasons = [s for s in await server.children(show_id) if s.kind == "season"]
    match = next((s for s in seasons if s.index == season), None)
    if not match:
        have = ", ".join(str(s.index) for s in seasons if s.index is not None)
        raise LookupError(f"{show.name} has no season {season} on the server (seasons: {have}).")
    episodes = sorted([e for e in await server.children(match.id) if e.kind == "episode"], key=lambda e: e.index or 0)
    episodes = [await server.item(e.id) for e in episodes]  # full metadata: streams, chapters
    backdrop = await _fetch(server, show.images.get("backdrop"), art / "backdrop.jpg")
    poster = await _fetch(server, match.images.get("poster") or show.images.get("poster"), art / "poster.jpg")
    logo = await _fetch(server, show.images.get("logo"), art / "logo.png")
    theme = await _fetch(server, show.theme_song, art / "theme.mp3")

    titles = []
    for e in episodes:
        src = resolve_path(e.path or "", list(mappings))
        thumb = await _fetch(server, e.images.get("thumb"), art / f"e{e.index or 0:02d}.jpg") or \
            grab_frame(src, max(30.0, e.duration * 0.12), str(art / f"e{e.index or 0:02d}.jpg"), e.hdr)
        titles.append(DiscTitle(name=e.name, number=e.index, duration=e.duration, source=src, thumb=thumb,
                                chapters=_episode_chapters(src, e, scene_every)))
    audio = episodes[0].audio[:max_audio] if episodes else []
    disc_plan = plan([t.duration for t in titles], disc_type, priority)
    contents = []
    for n, d in enumerate(disc_plan.discs, start=1):
        contents.append(DiscContent(
            title=show.name, subtitle=match.name or f"Season {season}", year=str(show.year) if show.year else None,
            synopsis=match.overview or show.overview, disc_index=n, disc_count=len(disc_plan.discs),
            backdrop=backdrop, poster=poster, logo=logo, theme_song=theme,
            titles=[titles[i] for i in d.titles],
            audio_tracks=[Track(lang=a.lang, label=_track_label(a.lang, a.title, a.channels)) for a in audio],
        ))
    return contents, disc_plan


async def _features_content(clients: dict, items: List[tuple], art: Path, mappings: List[PathMapping],
                            title: Optional[str], scene_every: float) -> DiscContent:
    """A double (triple, ...) feature: every movie keeps its own artwork, scenes and scene pictures."""
    titles = []
    for n, (sid, it) in enumerate(items, start=1):
        srv, tag = clients[sid], f"f{n:02d}"
        src = resolve_path(it.path or "", list(mappings))
        backdrop = await _fetch(srv, it.images.get("backdrop"), art / f"{tag}-backdrop.jpg")
        titles.append(DiscTitle(
            name=it.name, duration=it.duration, source=src, year=str(it.year) if it.year else None,
            synopsis=it.overview, backdrop=backdrop, thumb=backdrop,
            poster=await _fetch(srv, it.images.get("poster"), art / f"{tag}-poster.jpg"),
            logo=await _fetch(srv, it.images.get("logo"), art / f"{tag}-logo.png"),
            chapters=await _chapters(srv, it, src, art, tag, scene_every)))
    first_sid, first = items[0]
    word = {2: "Double", 3: "Triple", 4: "Quadruple"}.get(len(items))
    return DiscContent(
        title=title or (f"{word} Feature" if word else "Movie Night"), features=True,
        backdrop=titles[0].backdrop, poster=titles[0].poster,
        theme_song=await _fetch(clients[first_sid], first.theme_song, art / "theme.mp3"),
        titles=titles,
        audio_tracks=[Track(lang=a.lang, label=_track_label(a.lang, a.title, a.channels)) for a in first.audio[:2]],
    )


async def entries_content(clients: dict, entries: List[tuple], folder: str | Path, mappings: List[PathMapping] = (),
                          title: Optional[str] = None, subtitle: Optional[str] = None, disc_index: int = 1,
                          disc_count: int = 1, mix: bool = False, scene_every: float = 300.0,
                          features: bool = False) -> DiscContent:
    """A disc made of chosen episodes and/or movies: (server_id, item_id) pairs, possibly from several shows.

    Season discs get the show's artwork; mixes use the first item's artwork and number nothing.
    """
    art = Path(folder)
    art.mkdir(parents=True, exist_ok=True)
    items = [(sid, await clients[sid].item(iid)) for sid, iid in entries]
    if features and len(items) > 1:
        return await _features_content(clients, items, art, mappings, title, scene_every)
    if len(items) == 1 and items[0][1].kind in ("movie", "video") and not mix:
        return await movie_content(clients[items[0][0]], items[0][1].id, art, mappings, scene_every=scene_every)
    first_sid, first = items[0]
    show = await clients[first_sid].item(first.grandparent_id) if first.kind == "episode" and first.grandparent_id else first
    titles = []
    for n, (sid, it) in enumerate(items, start=1):
        src = resolve_path(it.path or "", list(mappings))
        tag = f"t{n:02d}"
        thumb = await _fetch(clients[sid], it.images.get("thumb") or it.images.get("backdrop"), art / f"{tag}.jpg") or \
            grab_frame(src, max(30.0, it.duration * 0.12), str(art / f"{tag}.jpg"), it.hdr)
        if mix and it.kind == "episode":
            name = f"{it.parent_name or ''} S{(it.parent_index or 0):02d}E{(it.index or 0):02d} · {it.name}".strip()
        else:
            name = it.name
        titles.append(DiscTitle(name=name, number=None if mix else it.index, duration=it.duration, source=src, thumb=thumb,
                                chapters=_episode_chapters(src, it, scene_every)))
    srv = clients[first_sid]
    return DiscContent(
        title=title or (show.name if not mix else "Mix"), subtitle=subtitle,
        year=None if mix else (str(show.year) if show.year else None),
        synopsis=None if mix else show.overview, disc_index=disc_index, disc_count=disc_count,
        backdrop=await _fetch(srv, show.images.get("backdrop") or first.images.get("backdrop"), art / "backdrop.jpg"),
        poster=await _fetch(srv, show.images.get("poster"), art / "poster.jpg"),
        logo=None if mix else await _fetch(srv, show.images.get("logo"), art / "logo.png"),
        theme_song=None if mix else await _fetch(srv, show.theme_song, art / "theme.mp3"),
        titles=titles,
        audio_tracks=[Track(lang=a.lang, label=_track_label(a.lang, a.title, a.channels)) for a in first.audio[:2]],
    )
