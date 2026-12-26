"""Builds a real DVD (2 short episodes, menus, ISO) when the authoring tools are installed."""

import re
import shutil
import subprocess

import pytest

from dvdmaker.menu.spec import MenuSpec
from dvdmaker.models import Chapter, DiscContent, DiscTitle, Track
from dvdmaker.pipeline import build_disc

TOOLS = all(shutil.which(t) for t in ("ffmpeg", "ffprobe", "dvdauthor", "spumux"))
ISO_TOOL = shutil.which("genisoimage") or shutil.which("mkisofs")


@pytest.mark.skipif(not (TOOLS and ISO_TOOL), reason="needs ffmpeg, dvdauthor, spumux and genisoimage")
@pytest.mark.parametrize("template", ["classic", "episode_grid"])
def test_build_disc(tmp_path, art, template):
    src = []
    for i, rate in enumerate(["24000/1001", "30000/1001"]):
        f = tmp_path / f"ep{i}.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s=1280x720:r={rate}:d=6",
                        "-f", "lavfi", "-i", "sine=d=6:r=48000", "-c:v", "libx264", "-preset", "ultrafast",
                        "-c:a", "aac", "-shortest", str(f)], check=True)
        src.append(str(f))
    content = DiscContent(
        title="Test Show", subtitle="Season 1", backdrop=str(art / "backdrop.jpg"),
        titles=[DiscTitle(name=f"Ep {i + 1}", number=i + 1, source=s, thumb=str(art / f"thumb{i}.jpg"),
                          chapters=[Chapter(start=0), Chapter(start=3)]) for i, s in enumerate(src)],
        audio_tracks=[Track(label="English")],
    )
    iso = build_disc(content, MenuSpec.from_template(template), tmp_path / "work", tmp_path / "t.iso")
    assert iso.stat().st_size > 1_000_000
    if shutil.which("lsdvd"):
        out = subprocess.run(["lsdvd", str(iso)], capture_output=True, text=True).stdout
        # one stream: both episodes in one title, so Next goes from episode 1's last scene to episode 2
        assert sum(line.startswith("Title: ") for line in out.splitlines()) == 1
        assert "Chapters: 05" in out  # 2 episodes x 2 scenes + the 2-second end chapter


@pytest.mark.skipif(not (TOOLS and ISO_TOOL), reason="needs ffmpeg, dvdauthor, spumux and genisoimage")
def test_ts_source_keeps_its_sound(tmp_path):
    """Broadcast/recorded .ts files often start at a non-zero timestamp; the disc must not come out silent."""
    src = tmp_path / "ep.ts"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=24000/1001:d=6",
                    "-f", "lavfi", "-i", "sine=f=440:d=6:r=48000", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", "-ac", "2", "-output_ts_offset", "1.462", "-f", "mpegts", str(src)], check=True)
    content = DiscContent(title="TS", titles=[DiscTitle(name="TS", source=str(src))])
    build_disc(content, MenuSpec(), tmp_path / "work", tmp_path / "t.iso", keep_workdir=True)
    vob = tmp_path / "work" / "DVD" / "VIDEO_TS" / "VTS_01_1.VOB"
    out = subprocess.run(["ffmpeg", "-i", str(vob), "-map", "0:a:0", "-af", "volumedetect", "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    mean = float(out.split("mean_volume:")[1].split("dB")[0])
    assert mean > -50, f"disc audio is silent ({mean} dB)"


def _two_eps(tmp_path, art, secs=6):
    src = []
    for i in range(2):
        f = tmp_path / f"ep{i}.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s=1280x720:r=24000/1001:d={secs}",
                        "-f", "lavfi", "-i", f"sine=d={secs}:r=48000", "-c:v", "libx264", "-preset", "ultrafast",
                        "-c:a", "aac", "-shortest", str(f)], check=True)
        src.append(str(f))
    return DiscContent(
        title="Test Show", subtitle="Season 1", backdrop=str(art / "backdrop.jpg"),
        titles=[DiscTitle(name=f"Ep {i + 1}", number=i + 1, source=s, thumb=str(art / f"thumb{i}.jpg"),
                          chapters=[Chapter(start=0), Chapter(start=4)]) for i, s in enumerate(src)],
        audio_tracks=[Track(label="English")],
    )


@pytest.mark.skipif(not (TOOLS and ISO_TOOL), reason="needs ffmpeg, dvdauthor, spumux and genisoimage")
def test_disc_map_names_the_title(tmp_path, art, monkeypatch):
    """The check can say which episode, and roughly when, a bad sector is in."""
    from dvdmaker import config, discmap
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "config")
    iso = build_disc(_two_eps(tmp_path, art), MenuSpec(), tmp_path / "work", tmp_path / "map.iso")
    m = discmap.load(iso)
    names = [p["name"] for p in m["parts"]]
    assert "Ep 1" in names and "Ep 2" in names and "the menus" in names
    ep2 = next(p for p in m["parts"] if p["name"] == "Ep 2")
    assert discmap.describe(m, ep2["first"] + (ep2["last"] - ep2["first"]) // 2) == "Ep 2, around 0:03"
    assert ep2["last"] < iso.stat().st_size // 2048
    discmap.remove(iso)
    assert discmap.load(iso) is None


@pytest.mark.skipif(not (TOOLS and ISO_TOOL), reason="needs ffmpeg, dvdauthor, spumux and genisoimage")
def test_test_disc_is_short_with_the_same_scenes(tmp_path, art):
    content = _two_eps(tmp_path, art, secs=8)
    iso = build_disc(content, MenuSpec(), tmp_path / "work", tmp_path / "t-test.iso", test_seconds=4)
    assert [len(t.chapters) for t in content.titles] == [2, 2]  # every scene button still has a scene
    assert all(t.duration == 4 for t in content.titles)
    if shutil.which("lsdvd"):
        out = subprocess.run(["lsdvd", str(iso)], capture_output=True, text=True).stdout
        assert "Chapters: 05" in out
        length = re.search(r"Length: (\d+):(\d+):(\d+)", out)
        assert int(length.group(3)) <= 12  # 2 x 4 s plus the 2 s end card, not 2 x 8 s
