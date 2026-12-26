"""Double features: a poster menu, each movie's own menus, Play All with an intermission."""

import shutil
import subprocess

import pytest
from PIL import Image

from dvdmaker.menu.author import MenuAuthor
from dvdmaker.menu.render import MenuRenderer
from dvdmaker.menu.spec import MenuSpec
from dvdmaker.models import Chapter, DiscContent, DiscTitle, Track

TOOLS = all(shutil.which(t) for t in ("ffmpeg", "ffprobe", "dvdauthor", "spumux"))
ISO_TOOL = shutil.which("genisoimage") or shutil.which("mkisofs")


def _feature(art, sources=(None, None), n=2):
    colors = [(170, 40, 40), (40, 120, 60), (40, 60, 160), (160, 140, 40)]
    titles = []
    for k in range(n):
        p = art / f"poster{k}.jpg"
        Image.new("RGB", (1000, 1500), colors[k]).save(p)
        titles.append(DiscTitle(name=["Shrek", "Shrek 2", "Shrek the Third", "Shrek Forever After"][k],
                                year=str(2001 + 3 * k), duration=5400, source=sources[k] if k < len(sources) else None,
                                poster=str(p), backdrop=str(art / "backdrop.jpg"),
                                chapters=[Chapter(start=i * 600, thumb=str(art / f"thumb{i}.jpg")) for i in range(9)]))
    return DiscContent(title="Double Feature", features=True, backdrop=str(art / "backdrop.jpg"), titles=titles,
                       audio_tracks=[Track(lang="en", label="English")], subtitle_tracks=[Track(lang="en", label="English")])


def test_pages_and_buttons(art):
    c = _feature(art)
    r = MenuRenderer(MenuSpec.from_template("double_feature"), c)
    ids = [p.id for p in r.plans]
    assert ids[0] == "main" and "movie-0" in ids and "movie-1" in ids
    assert "scenes-0-1" in ids and "scenes-1-2" in ids and ids[-1] == "setup"
    main = r.render(r.plans[0])
    acts = [(b.action.kind, b.action.arg) for b in main.buttons]
    assert acts[:2] == [("page", "movie-0"), ("page", "movie-1")] and ("play_all", 0) in acts
    m1 = r.render(next(p for p in r.plans if p.id == "movie-1"))
    acts = {(b.action.kind, str(b.action.arg)) for b in m1.buttons}
    assert ("play", "1") in acts and ("page", "scenes-1-1") in acts and ("page", "main") in acts  # All Movies
    sc = r.render(next(p for p in r.plans if p.id == "scenes-1-1"))
    acts = {(b.action.kind, str(b.action.arg)) for b in sc.buttons}
    assert ("scene", "1:1") in acts and ("page", "movie-1") in acts  # back to Shrek 2's menu
    # the labels the designer shows
    assert [r.page_label(p) for p in r.plans][:3] == ["Main menu", "Shrek", "Shrek · scenes 1"]


def test_navigation_commands(art, tmp_path):
    a = MenuAuthor(MenuSpec.from_template("double_feature"), _feature(art), tmp_path)
    r = a.renderer
    from dvdmaker.menu.render import Action, SpuButton
    btn = lambda act: SpuButton("b1", 0, 0, 1, 1, "b1", "b1", "b1", "b1", act)
    m1 = r.page_index("movie-1")
    assert a.command(btn(Action("play", 1)), m1) == f"g2 = {m1}; g1 = 0; jump title 2;"
    assert a.command(btn(Action("scene", "1:4")), 5).endswith("jump title 2 chapter 4;")
    assert a.command(btn(Action("play_all")), 1) == "g2 = 1; g1 = 1; jump title 1;"
    # Play All: Shrek -> intermission (title 3) -> Shrek 2 -> main menu
    assert a.title_post(1, 2) == "if (g1 == 1) jump title 3; call vmgm menu entry title;"
    assert a.title_post(3, 2) == "jump title 2;"
    assert a.title_post(2, 2) == "g1 = 0; call vmgm menu entry title;"
    a.spec.behaviour.intermission = False
    assert a.title_post(1, 2) == "if (g1 == 1) jump title 2; call vmgm menu entry title;"
    a.spec.behaviour.after_title = "next"  # "Start the next movie", however movie 1 was started
    assert a.title_post(1, 2) == "g1 = 1; jump title 2;" and a.title_post(2, 2) == "g1 = 0; call vmgm menu entry title;"


@pytest.mark.parametrize("n", [2, 3, 4])
def test_main_menu_fits_every_poster(art, n):
    r = MenuRenderer(MenuSpec.from_template("double_feature"), _feature(art, n=n))
    page = r.render(r.plans[0])
    tiles = [b for b in page.buttons if b.action.kind == "page" and str(b.action.arg).startswith("movie-")]
    assert len(tiles) == n
    for b in page.buttons:
        assert 0 <= b.x0 < b.x1 < 720 and 0 <= b.y0 < b.y1 < r.H
    xs = [b.x0 for b in tiles]
    assert xs == sorted(xs)  # left to right in the planner's order


@pytest.mark.skipif(not (TOOLS and ISO_TOOL), reason="needs ffmpeg, dvdauthor, spumux and genisoimage")
def test_build_a_double_feature_disc(tmp_path, art):
    from dvdmaker.pipeline import build_disc

    src = []
    for i in range(2):
        f = tmp_path / f"m{i}.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=24000/1001:d=8",
                        "-f", "lavfi", "-i", "sine=d=8:r=48000", "-c:v", "libx264", "-preset", "ultrafast",
                        "-c:a", "aac", "-shortest", str(f)], check=True)
        src.append(str(f))
    c = _feature(art, sources=src)
    for t in c.titles:
        t.duration = 8
        t.chapters = [Chapter(start=0, thumb=t.chapters[0].thumb), Chapter(start=4, thumb=t.chapters[1].thumb)]
    iso = build_disc(c, MenuSpec.from_template("double_feature"), tmp_path / "work", tmp_path / "d.iso", keep_workdir=True)
    xml = (tmp_path / "work" / "menus" / "dvdauthor.xml").read_text()
    assert xml.count("intermission-1.mpg") == 1 and "jump title 3;" in xml
    assert xml.count('end.mpg" chapters="0"') == 2  # each movie ends with the 2-second black chapter
    if shutil.which("lsdvd"):
        out = subprocess.run(["lsdvd", str(iso)], capture_output=True, text=True).stdout
        assert sum(line.startswith("Title: ") for line in out.splitlines()) == 3  # 2 movies + the intermission


def test_season_is_one_stream_so_next_crosses_episodes(art, tmp_path):
    from dvdmaker.authoring.dvd import dvdauthor_xml
    from dvdmaker.menu.render import Action, SpuButton

    eps = [DiscTitle(name=f"Ep {i}", number=i, duration=1320,
                     chapters=[Chapter(start=0), Chapter(start=440), Chapter(start=880)]) for i in range(1, 4)]
    c = DiscContent(title="Show", titles=eps, backdrop=str(art / "backdrop.jpg"))
    a = MenuAuthor(MenuSpec.from_template("classic"), c, tmp_path)
    assert a.one_stream and [a.episode_chapter(i) for i in range(3)] == [1, 4, 7]
    btn = SpuButton("b1", 0, 0, 1, 1, "b1", "b1", "b1", "b1", Action("play", 2))
    assert a.command(btn, 2).endswith("g1 = 0; jump title 1 chapter 7;")
    xml = dvdauthor_xml(a, [], ["e1.mpg", "e2.mpg", "e3.mpg"], str(tmp_path / "DVD"))
    titles = xml.split("<titles>")[1]
    assert titles.count("<pgc>") == 1 and titles.count("chapter=\"1\"") == 9
    # back to the menu after each episode unless Play All; nothing after the last (the post does it)
    bounce = a.bounce_menu
    assert bounce == len(a.renderer.plans) + 1 and xml.count(f"call vmgm menu {bounce};") == 2
    a.spec.behaviour.after_title = "next"
    xml = dvdauthor_xml(a, [], ["e1.mpg", "e2.mpg", "e3.mpg"], str(tmp_path / "DVD"))
    assert a.bounce_menu is None and f"call vmgm menu {bounce};" not in xml  # "Next episode": just keep playing


def test_too_many_scenes_are_thinned_to_99_chapters(tmp_path, art):
    eps = [DiscTitle(name=f"Ep {i}", number=i, duration=2700,
                     chapters=[Chapter(start=s) for s in range(0, 2700, 120)]) for i in range(1, 14)]  # 13 x 23
    a = MenuAuthor(MenuSpec.from_template("classic"), DiscContent(title="Show", titles=eps), tmp_path)
    pts = a.episode_points
    assert sum(map(len, pts)) <= 99 and all(p[0] == 0 for p in pts) and all(len(p) > 1 for p in pts)


def test_subtitles_start_hidden_unless_asked(art, tmp_path):
    c = _feature(art)
    a = MenuAuthor(MenuSpec.from_template("classic"), c, tmp_path)
    assert "<fpc>g3 = 0; subtitle = g3; " in a.vmgm_xml([])
    a.spec.behaviour.subtitles_on = True
    assert "<fpc>g3 = 64; subtitle = g3; " in a.vmgm_xml([])


def test_a_main_menu_picture_leaves_each_movie_its_own_art(art):
    spec = MenuSpec.from_template("double_feature")
    spec.background.kind = "image"
    spec.background.image = str(art / "backdrop.jpg")
    r = MenuRenderer(spec, _feature(art))
    assert r.movie(0).spec.background.kind == "art" and r.spec.background.kind == "image"


def test_music_upload(tmp_path, monkeypatch):
    import subprocess

    from fastapi.testclient import TestClient

    from dvdmaker import api

    monkeypatch.setattr(api, "MUSIC_DIR", tmp_path)
    mp3 = tmp_path / "t.mp3"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=d=2", str(mp3)], check=True)
    c = TestClient(api.app)
    r = c.post("/api/music/upload?name=Theme.mp3", content=mp3.read_bytes())
    assert r.status_code == 200 and r.json()["path"].endswith(".mp3") and r.json()["name"] == "Theme.mp3"
    assert c.post("/api/music/upload?name=x.mp3", content=b"not music").status_code == 400


def test_every_title_sets_the_remembered_subtitle_choice(art, tmp_path):
    """Some players switch subtitles back on at the start of each title; every title sets them again."""
    from dvdmaker.authoring.dvd import dvdauthor_xml

    eps = [DiscTitle(name=f"Ep {i}", number=i, duration=600, chapters=[Chapter(start=0)]) for i in (1, 2)]
    a = MenuAuthor(MenuSpec.from_template("classic"), DiscContent(title="Show", titles=eps), tmp_path)
    titles = dvdauthor_xml(a, [], ["e1.mpg", "e2.mpg"], str(tmp_path / "D"), end_card="end.mpg").split("<titles>")[1]
    assert titles.count("<pre>subtitle = g3;</pre>") == titles.count("<pgc>") >= 1
    fa = MenuAuthor(MenuSpec.from_template("double_feature"), _feature(art), tmp_path)
    titles = dvdauthor_xml(fa, [], ["m1.mpg", "m2.mpg"], str(tmp_path / "D"), ["i1.mpg"], "end.mpg").split("<titles>")[1]
    assert titles.count("<pre>subtitle = g3;</pre>") == titles.count("<pgc>") == 3
    from dvdmaker.menu.render import Action, SpuButton
    btn = SpuButton("b1", 0, 0, 1, 1, "b1", "b1", "b1", "b1", Action("subtitle", 0))
    assert a.command(btn, 4) == "g3 = 64; subtitle = g3; jump menu 4;"
