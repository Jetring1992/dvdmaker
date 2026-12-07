import pytest
from pydantic import ValidationError

from dvdmaker.media.base import PathMapping, map_path
from dvdmaker.menu.spec import MenuSpec, Template
from dvdmaker.models import DiscType
from dvdmaker.plan import Priority, plan


def test_template_overrides_merge():
    s = MenuSpec.from_template(Template.CINEMATIC, buttons={"highlight_color": "#0f0"})
    assert s.buttons.highlight_color == "#00FF00"
    assert s.buttons.uppercase is True  # from the template


def test_bad_colour_rejected():
    with pytest.raises(ValidationError):
        MenuSpec(buttons={"color": "red"})


def test_plan_season():
    eps = [m * 60 for m in [46, 44, 43, 45, 44, 42, 44, 47, 43, 44, 45, 42, 43]]
    p = plan(eps, DiscType.DVD5, Priority.BALANCED)
    assert sum(len(d.titles) for d in p.discs) == 13
    assert [i for d in p.discs for i in d.titles] == list(range(13))
    assert all(d.video_kbps >= 3000 for d in p.discs)
    fewer = plan(eps, DiscType.DVD5, Priority.FEWER)
    assert len(fewer.discs) < len(p.discs)
    assert len(plan(eps, DiscType.DVD9, Priority.BALANCED).discs) <= len(p.discs)


def test_path_mapping_longest_prefix():
    maps = [PathMapping(server_prefix="/data", local_prefix="/media"),
            PathMapping(server_prefix="/data/tv", local_prefix="/media/TV")]
    assert map_path("/data/tv/Show/S01E01.mkv", maps) == "/media/TV/Show/S01E01.mkv"
    assert map_path("/data/movies/x.mkv", maps) == "/media/movies/x.mkv"
    assert map_path("/database/x", maps) == "/database/x"


def test_full_design_as_overrides():
    """The Disc Planner sends a whole Menu Designer design as overrides (it includes 'template')."""
    design = MenuSpec.from_template("kids", background={"kind": "collage"}).model_dump(mode="json")
    s = MenuSpec.from_template("classic", **design)
    assert s.background.kind.value == "collage" and s.buttons.font == "Fredoka"
    from dvdmaker.api import resolve_spec
    assert resolve_spec("classic", design).background.kind.value == "collage"
    assert resolve_spec("kids", {"template": "kids", "buttons": {"uppercase": True}}).buttons.uppercase
