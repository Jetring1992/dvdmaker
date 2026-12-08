"""Build DiscContent from a fake Plex server: artwork download, path resolution, season split."""

import io
import shutil
import subprocess

import httpx
import pytest
from PIL import Image

from dvdmaker.media.content import movie_content, resolve_path, season_contents
from dvdmaker.media.plex import PlexServer
from dvdmaker.models import DiscType
from dvdmaker.plan import Priority


def png(color):
    buf = io.BytesIO()
    Image.new("RGB", (320, 180), color).save(buf, "JPEG")
    return buf.getvalue()


def make_handler():
    eps = [{"ratingKey": 100 + i, "type": "episode", "title": f"Episode {i}", "index": i, "parentIndex": 2,
            "parentRatingKey": 20, "grandparentRatingKey": 10, "duration": 44 * 60000, "thumb": f"/ep{i}.jpg",
            "Media": [{"Part": [{"file": f"/tv/Show/Season 02/Show S02E{i:02d}.mkv",
                                "Stream": [{"streamType": 1, "frameRate": "23.976"},
                                           {"streamType": 2, "languageCode": "eng", "channels": 6}]}]}]}
           for i in range(1, 14)]

    def handler(request: httpx.Request):
        path = request.url.path
        if path.endswith(".jpg") or path.endswith("/theme"):
            return httpx.Response(200, content=png((40, 60, 90)))
        meta = {"/library/sections": {"Directory": [{"key": "1", "title": "TV", "type": "show"},
                                                    {"key": "2", "title": "Movies", "type": "movie"}]},
                "/library/sections/1/all": {"Metadata": [{"ratingKey": 10, "type": "show", "title": "Harbor Lights",
                                                          "year": 2024, "art": "/art.jpg", "thumb": "/poster.jpg",
                                                          "theme": "/library/metadata/10/theme"}]},
                "/library/sections/2/all": {"Metadata": [{"ratingKey": 30, "type": "movie", "title": "Charade",
                                                          "year": 1963, "art": "/m-art.jpg", "thumb": "/m-poster.jpg",
                                                          "duration": 113 * 60000,
                                                          "Media": [{"Part": [{"file": "/movies/Charade (1963)/Charade.mkv",
                                                                               "Stream": [{"streamType": 2, "languageCode": "eng",
                                                                                           "channels": 2}]}]}],
                                                          "Chapter": [{"startTimeOffset": 0, "tag": "Opening", "thumb": "/c1.jpg"},
                                                                      {"startTimeOffset": 600000, "tag": "Paris", "thumb": "/c2.jpg"}]}]},
                "/library/metadata/10": {"Metadata": [{"ratingKey": 10, "type": "show", "title": "Harbor Lights", "year": 2024,
                                                       "art": "/art.jpg", "thumb": "/poster.jpg",
                                                       "theme": "/library/metadata/10/theme"}]},
                "/library/metadata/10/children": {"Metadata": [{"ratingKey": 20, "type": "season", "title": "Season 2",
                                                                "index": 2, "thumb": "/s2.jpg"}]},
                "/library/metadata/20/children": {"Metadata": eps},
                "/library/metadata/30": None}
        if path in meta and meta[path] is not None:
            return httpx.Response(200, json={"MediaContainer": meta[path]})
        if path == "/library/metadata/30":
            return httpx.Response(200, json={"MediaContainer": meta["/library/sections/2/all"]})
        if path.startswith("/library/metadata/1") and path[len("/library/metadata/"):].isdigit():
            n = int(path.rsplit("/", 1)[1]) - 100
            return httpx.Response(200, json={"MediaContainer": {"Metadata": [eps[n - 1]]}})
        return httpx.Response(404)

    return handler


@pytest.fixture
def media(tmp_path):
    root = tmp_path / "media"
    for i in range(1, 14):
        f = root / "TV" / "Show" / "Season 02" / f"Show S02E{i:02d}.mkv"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")
    m = root / "Movies" / "Charade (1963)" / "Charade.mkv"
    m.parent.mkdir(parents=True)
    m.write_bytes(b"x")
    return root


def test_resolve_path_without_mapping(media):
    # Plex sees /movies/..., DVD Maker has the share at /media with a "Movies" folder: no exact match,
    # but the tail of the path is found.
    assert resolve_path("/data/Movies/Charade (1963)/Charade.mkv", [], str(media)).endswith("Movies/Charade (1963)/Charade.mkv")
    with pytest.raises(FileNotFoundError):
        resolve_path("/nowhere/x.mkv", [], str(media))


async def test_season_from_plex(tmp_path, media, monkeypatch):
    monkeypatch.setattr("dvdmaker.media.content.MEDIA_ROOT", str(media))
    # Plex reports /tv/Show/...; the share has TV/Show/...: map it.
    from dvdmaker.media.base import PathMapping
    maps = [PathMapping(server_prefix="/tv", local_prefix=str(media / "TV"))]
    plex = PlexServer("http://plex:32400", "tok", transport=httpx.MockTransport(make_handler()))
    found = await plex.find("Harbor Lights")
    assert found[0].kind == "series"
    contents, p = await season_contents(plex, found[0].id, 2, tmp_path / "art", maps, DiscType.DVD5, Priority.BALANCED)
    assert len(contents) == len(p.discs) >= 3
    assert sum(len(c.titles) for c in contents) == 13
    c = contents[0]
    assert c.subtitle == "Season 2" and c.disc_count == len(contents)
    assert c.backdrop and c.poster and c.theme_song
    assert all(t.thumb for t in c.titles)  # episode stills downloaded
    assert c.audio_tracks[0].label == "English 5.1"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
async def test_movie_from_plex_with_chapter_images(tmp_path, media, monkeypatch):
    plex = PlexServer("http://plex:32400", "tok", transport=httpx.MockTransport(make_handler()))
    monkeypatch.setattr("dvdmaker.media.content.MEDIA_ROOT", str(media))
    import dvdmaker.media.content as content
    real = content.resolve_path
    monkeypatch.setattr(content, "resolve_path", lambda p, m, root=str(media): real(p, m, root))
    [movie] = [i for i in await plex.find("Charade") if i.kind == "movie"]
    c = await movie_content(plex, movie.id, tmp_path / "art", scene_every=0)  # only Plex's chapters
    assert c.titles[0].source.endswith("Charade.mkv")
    assert [ch.name for ch in c.titles[0].chapters] == ["Opening", "Paris"]
    assert all(ch.thumb for ch in c.titles[0].chapters)
    # with automatic scene marks, Plex's named chapters stay and more are added between them, all with pictures
    c = await movie_content(plex, movie.id, tmp_path / "art2", scene_every=300)
    names = [ch.name for ch in c.titles[0].chapters]
    assert "Opening" in names and "Paris" in names and len(names) > 2
    assert all(ch.thumb for ch in c.titles[0].chapters if ch.name)  # (the test file is too short for the rest)
