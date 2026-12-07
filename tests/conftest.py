import os
from pathlib import Path

import pytest
from PIL import Image

os.environ.setdefault("DVDMAKER_FONT_DIR", "/usr/share/fonts/dvdmaker")

from dvdmaker.models import Chapter, DiscContent, DiscTitle, Track  # noqa: E402


@pytest.fixture(scope="session")
def art(tmp_path_factory) -> Path:
    d = tmp_path_factory.mktemp("art")
    Image.new("RGB", (1920, 1080), (40, 70, 100)).save(d / "backdrop.jpg")
    Image.new("RGB", (1000, 1500), (120, 80, 40)).save(d / "poster.jpg")
    for i in range(12):
        Image.new("RGB", (640, 360), (20 * i, 100, 200 - 10 * i)).save(d / f"thumb{i}.jpg")
    return d


@pytest.fixture
def series(art) -> DiscContent:
    return DiscContent(
        title="Harbor Lights", subtitle="Season 2", disc_index=1, disc_count=3,
        backdrop=str(art / "backdrop.jpg"), poster=str(art / "poster.jpg"),
        titles=[DiscTitle(name=f"Episode name {i}", number=i + 1, duration=2600, thumb=str(art / f"thumb{i}.jpg"))
                for i in range(9)],
        audio_tracks=[Track(lang="en", label="English"), Track(lang="es", label="Español")],
        subtitle_tracks=[Track(lang="en", label="English")],
    )


@pytest.fixture
def movie(art) -> DiscContent:
    return DiscContent(
        title="Night of the Living Dead", year="1968", backdrop=str(art / "backdrop.jpg"), poster=str(art / "poster.jpg"),
        synopsis="Strangers barricade themselves in a farmhouse.",
        titles=[DiscTitle(name="Night of the Living Dead", duration=5760,
                          chapters=[Chapter(start=i * 480, thumb=str(art / f"thumb{i}.jpg")) for i in range(12)])],
        audio_tracks=[Track(label="English")],
    )
