"""Builds a real DVD (2 short episodes, menus, ISO) when the authoring tools are installed."""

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
        assert sum(line.startswith("Title: ") for line in out.splitlines()) == 2
        assert "Chapters: 02" in out
