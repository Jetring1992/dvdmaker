"""Test discs, naming bad spots, the drive's blank size, burn-another-copy and printables."""

from pathlib import Path

from dvdmaker import discmap, labels
from dvdmaker.burn import Check
from dvdmaker.menu.spec import MenuSpec
from dvdmaker.models import Chapter, DiscContent, DiscTitle, Track
from dvdmaker.pipeline import _shorten


def test_shorten_squeezes_chapters_into_the_test_minute():
    t = DiscTitle(name="Movie", duration=6000, chapters=[Chapter(start=s) for s in range(0, 6000, 300)])
    _shorten(t, 60)
    assert t.duration == 60
    assert len(t.chapters) == 20 and t.chapters[0].start == 0
    assert all(b.start - a.start >= 1 for a, b in zip(t.chapters, t.chapters[1:]))
    assert t.chapters[-1].start < 59


def test_shorten_leaves_short_titles_alone():
    t = DiscTitle(name="Short", duration=40, chapters=[Chapter(start=0), Chapter(start=20)])
    _shorten(t, 60)
    assert t.duration == 40 and [c.start for c in t.chapters] == [0, 20]


MAP = {"parts": [{"name": "the menus", "first": 300, "last": 999},
                 {"name": "Twice Upon a Christmas", "first": 1000, "last": 100999, "seconds": 4000},
                 {"name": "Ep 2", "first": 101000, "last": 201000, "seconds": 3600}]}


def test_describe_names_title_and_time():
    assert discmap.describe(MAP, 1000 + 90000) == "Twice Upon a Christmas, around 1:00:00"
    assert discmap.describe(MAP, 500) == "the menus"
    assert discmap.describe(MAP, 10) is None
    assert discmap.describe(None, 5000) is None


def test_bad_summary_uses_names():
    c = Check(ok=False, read=10, size=201001 * 2048, bad_sectors=[91000, 91001, 150000])
    s = c.bad_summary(lambda sec: discmap.describe(MAP, sec))
    assert s == ("2 unreadable spots (6 KB): Twice Upon a Christmas, around 1:00:00; Ep 2, around 29:23")
    assert "% of the disc" in c.bad_summary()  # no map: still the percentage


def test_labels_and_cover_are_made_and_removed(tmp_path, art, monkeypatch):
    from dvdmaker import config
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "config")
    iso = tmp_path / "Harbor.iso"
    c = DiscContent(title="Harbor Lights", subtitle="Season 2", disc_index=1, disc_count=2,
                    synopsis="A town and its lighthouse.", backdrop=str(art / "backdrop.jpg"),
                    titles=[DiscTitle(name=f"Ep {i}", number=i, duration=1300) for i in range(1, 30)],
                    audio_tracks=[Track(label="English")])
    out = labels.make(iso, c, MenuSpec())
    assert set(out) == {"cover_pdf", "cover_jpg", "label_pdf", "label_jpg"}
    assert out["cover_pdf"].read_bytes()[:5] == b"%PDF-"
    from PIL import Image
    page = Image.open(out["cover_jpg"])
    assert page.width > page.height  # landscape Letter for the case cover
    labels.remove(iso)
    assert labels.files(iso) == {}


def test_print_and_copy_controls_are_on_the_page():
    html = (Path(__file__).parent.parent / "src/dvdmaker/ui.html").read_text()
    for bit in ("Make a test disc", "Burn another copy", "Print cover", "Print label", "Estimating time left",
                "function blankSize"):
        assert bit in html
