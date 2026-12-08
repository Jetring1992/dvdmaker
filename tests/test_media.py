import httpx
import pytest

from dvdmaker.media.jellyfin import JellyfinServer
from dvdmaker.media.plex import PlexServer


def jf_handler(request: httpx.Request):
    p = request.url.path
    if p.endswith("/Users"):
        return httpx.Response(200, json=[{"Id": "u1", "Policy": {"IsAdministrator": True}}])
    if p.endswith("/Views"):
        return httpx.Response(200, json={"Items": [{"Id": "lib1", "Name": "Shows", "CollectionType": "tvshows"}]})
    if p.endswith("/Users/u1/Items"):
        return httpx.Response(200, json={"Items": [{
            "Id": "e1", "Type": "Episode", "Name": "Low Tide", "IndexNumber": 1, "SeriesName": "Harbor Lights",
            "RunTimeTicks": 46 * 60 * 10_000_000, "Path": "/data/tv/x.mkv", "ImageTags": {"Primary": "a"},
            "ParentBackdropItemId": "s1",
            "MediaStreams": [
                {"Type": "Video", "Width": 3840, "Height": 2160, "VideoRange": "HDR", "RealFrameRate": 23.976},
                {"Type": "Audio", "Language": "eng", "Channels": 6, "Codec": "eac3"},
                {"Type": "Subtitle", "Language": "eng", "Codec": "subrip", "IsForced": True}],
            "Chapters": [{"StartPositionTicks": 0, "Name": "Intro"}, {"StartPositionTicks": 6000000000, "Name": "Act 1"}]}]})
    return httpx.Response(404)


async def test_jellyfin_parses_items():
    s = JellyfinServer("http://jf:8096", "key", transport=httpx.MockTransport(jf_handler))
    libs = await s.libraries()
    assert libs[0].kind == "tvshows"
    [ep] = await s.items("lib1")
    assert ep.kind == "episode" and ep.hdr and ep.duration == 2760
    assert ep.audio[0].channels == 6 and ep.subtitles[0].forced
    assert ep.chapters[1].start == 600 and ep.chapters[1].name == "Act 1"
    assert "Backdrop" in ep.images["backdrop"] and "/Items/s1/" in ep.images["backdrop"]


async def test_emby_uses_emby_prefix():
    s = JellyfinServer("http://emby:8096", "key", kind="emby", transport=httpx.MockTransport(jf_handler))
    assert s.base.endswith("/emby")


def plex_handler(request: httpx.Request):
    if request.url.path == "/library/sections":
        return httpx.Response(200, json={"MediaContainer": {"Directory": [{"key": "1", "title": "Movies", "type": "movie"}]}})
    if request.url.path == "/library/sections/1/all":
        return httpx.Response(200, json={"MediaContainer": {"Metadata": [{
            "ratingKey": 9, "type": "movie", "title": "Charade", "year": 1963, "duration": 113 * 60000,
            "thumb": "/t", "art": "/a", "theme": "/th",
            "Media": [{"width": 1920, "height": 1080, "Part": [{"file": "/movies/Charade.mkv", "Stream": [
                {"streamType": 1, "frameRate": "23.976"}, {"streamType": 2, "languageCode": "eng", "channels": 2}]}]}],
            "Chapter": [{"startTimeOffset": 0, "tag": "Opening"}]}]}})
    return httpx.Response(404)


async def test_plex_parses_items():
    s = PlexServer("http://plex:32400", "tok", transport=httpx.MockTransport(plex_handler))
    assert (await s.libraries())[0].kind == "movies"
    [m] = await s.items("1")
    assert m.path == "/movies/Charade.mkv" and m.duration == 6780 and m.fps == pytest.approx(23.976)
    assert m.images["backdrop"].endswith("/a?X-Plex-Token=tok") and m.theme_song


def test_plex_artwork_choices():
    import asyncio

    import httpx

    from dvdmaker.media.plex import PlexServer

    def handler(req):
        if req.url.path.endswith("/arts"):
            return httpx.Response(200, json={"MediaContainer": {"Metadata": [
                {"key": "https://image.tmdb.org/t/p/original/a.jpg", "thumb": "https://image.tmdb.org/t/p/original/a.jpg"},
                {"key": "/library/metadata/5/file?url=upload%3A%2F%2Fart%2Fb", "selected": True}]}})
        return httpx.Response(200, json={"MediaContainer": {"Metadata": [{"thumb": "/library/metadata/5/thumb/1"}]}})

    arts = asyncio.run(PlexServer("http://plex:32400", "T", transport=httpx.MockTransport(handler)).artwork("5"))
    assert [a["kind"] for a in arts] == ["backdrop", "backdrop", "poster"]
    assert arts[0]["url"].startswith("https://image.tmdb.org")
    assert arts[1]["url"].endswith("&X-Plex-Token=T") and arts[1]["selected"]
    assert arts[2]["url"] == "http://plex:32400/library/metadata/5/thumb/1?X-Plex-Token=T"


def test_scene_marks_fill_the_gaps(monkeypatch):
    from dvdmaker.media import content

    # a 100-minute film whose file only marks the start and the end credits
    monkeypatch.setattr(content, "_keyframes_near", lambda src, ts, w: [t + 3.2 for t in ts])
    marks = content.scene_marks("film.mkv", 6000, [(0.0, None, None), (5700.0, "End Credits", None)], 300)
    starts = [m[0] for m in marks]
    assert starts[0] == 0 and marks[-1] == (5700.0, "End Credits", None)
    assert 18 <= len(marks) <= 21
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert max(gaps) < 330 and min(gaps) > 270
    assert abs(starts[1] - (300 + 3.2)) < 15  # moved onto the nearby shot change
    # off: just the file's chapters
    assert content.scene_marks("film.mkv", 6000, [(0.0, None, None)], 0) == [(0.0, None, None)]
    # a 22-minute episode with no chapters gets about one every 5 minutes
    ep = content.scene_marks("ep.mkv", 1320, [], 300)
    assert [round(m[0]) for m in ep] == [0, 311, 618, 926]  # 1230 s split in 4, each + 3.2 s


def test_keyframes_found_in_a_real_file(tmp_path):
    import shutil
    import subprocess

    import pytest

    from dvdmaker.media import content

    if not shutil.which("ffmpeg"):
        pytest.skip("no ffmpeg")
    f = tmp_path / "v.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=24:d=120",
                    "-c:v", "mpeg4", "-g", "48", str(f)], check=True)  # a keyframe every 2 s
    keys = content._keyframes_near(str(f), [30.0, 61.0], 5)
    assert 30.0 in keys and 60.0 in keys and 62.0 in keys and all(24 <= k <= 67 for k in keys)


def test_plex_posters_are_fetched_resized():
    from urllib.parse import parse_qs, urlsplit

    from dvdmaker import api, config

    srv = config.ServerConfig(id="p", kind="plex", name="Plex", url="http://plex:32400", token="T")
    u = api._plex_resized(srv, "http://plex:32400/library/metadata/9/thumb/170?X-Plex-Token=T", 300)
    q = parse_qs(urlsplit(u).query)
    assert u.startswith("http://plex:32400/photo/:/transcode?")
    assert q["url"] == ["/library/metadata/9/thumb/170"] and q["width"] == ["300"] and q["X-Plex-Token"] == ["T"]


def test_search_finds_titles_the_way_people_type_them():
    from dvdmaker.media.search import matches, normalize

    assert normalize("One Hundred and One Dalmatians") == "101 dalmatians"
    assert normalize("Twenty Thousand Leagues") == "20000 leagues"
    assert matches("101", ["One Hundred and One Dalmatians"])
    assert matches("101 dal", ["One Hundred and One Dalmatians"])
    assert matches("spiderman", ["Spider-Man: Into the Spider-Verse"])
    assert matches("patchs", ["101 Dalmatians 2: Patch's London Adventure"])
    assert matches("101", ["Something Else", "101 Dalmatians (1961)"])  # the folder name counts
    assert matches("1961", ["One Hundred and One Dalmatians", "1961"])
    assert not matches("102", ["One Hundred and One Dalmatians"])
    assert matches("one", ["One Piece"]) and not matches("toy", ["Cars"])
    assert matches("king 2", ["Swamp King 2", "2004"]) and not matches("king 2", ["Swamp King", "2001"])
    assert matches("10", ["One Hundred and One Dalmatians"])  # still typing "101"


def test_plex_items_carry_other_names():
    from dvdmaker.media.plex import PlexServer

    it = PlexServer("http://plex:32400", "T")._item({
        "ratingKey": 7, "type": "movie", "title": "One Hundred and One Dalmatians", "titleSort": "101 Dalmatians",
        "Media": [{"Part": [{"file": "/media/Movies Kids/101 Dalmatians (1961)/101 Dalmatians.mkv"}]}]})
    assert "101 Dalmatians (1961)" in it.aka and "101 Dalmatians" in it.aka
