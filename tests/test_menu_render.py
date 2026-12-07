import pytest

from dvdmaker.menu.render import MenuRenderer
from dvdmaker.menu.spec import ButtonStyle, MenuSpec, Template
from dvdmaker.models import AspectRatio, TVStandard


@pytest.mark.parametrize("template", list(Template))
@pytest.mark.parametrize("which", ["series", "movie"])
def test_every_template_renders_valid_pages(template, which, request):
    content = request.getfixturevalue(which)
    r = MenuRenderer(MenuSpec.from_template(template), content)
    pages = r.render_all()
    assert pages[0].id == "main"
    for p in pages:
        assert p.still.size == (720, 480)
        # DVD subpictures: one solid colour plus transparency
        assert len(set(p.highlight.getdata())) <= 2
        assert len(set(p.select.getdata())) <= 2
        assert 1 <= len(p.buttons) <= 36
        names = {b.name for b in p.buttons}
        for b in p.buttons:
            assert 0 <= b.x0 < b.x1 < 720 and 0 <= b.y0 < b.y1 < 480
            assert b.y0 % 2 == 0
            assert {b.up, b.down, b.left, b.right} <= names


def test_buttons_do_not_overlap(series):
    for t in Template:
        for p in MenuRenderer(MenuSpec.from_template(t), series).render_all():
            bs = p.buttons
            for i, a in enumerate(bs):
                for b in bs[i + 1:]:
                    overlap = a.x0 <= b.x1 and b.x0 <= a.x1 and a.y0 <= b.y1 and b.y0 <= a.y1
                    assert not overlap, (t, p.id, a, b)


def test_pages_for_series_and_movie(series, movie):
    s = MenuRenderer(MenuSpec(), series)
    assert [p.id for p in s.plans] == ["main", "episodes-1", "episodes-2", "setup"]
    m = MenuRenderer(MenuSpec(), movie)
    assert [p.id for p in m.plans] == ["main", "scenes-1", "scenes-2"]  # one audio track, no subs -> no setup


def test_episode_grid_puts_episodes_on_main(series):
    r = MenuRenderer(MenuSpec.from_template("episode_grid"), series)
    assert r.plans[0].kind == "episodes"
    assert r.plans[0].items == list(range(6))


def test_pal_and_4_3(movie):
    spec = MenuSpec(standard=TVStandard.PAL, aspect=AspectRatio.RATIO_4_3)
    p = MenuRenderer(spec, movie).render_all()[0]
    assert p.still.size == (720, 576)


def test_renamed_buttons_and_uppercase(movie):
    spec = MenuSpec.from_template("classic", buttons={"labels": {"play": "Watch it"}, "uppercase": True})
    r = MenuRenderer(spec, movie)
    assert r.label("play") == "WATCH IT"


@pytest.mark.parametrize("style", list(ButtonStyle))
def test_all_button_styles(style, movie):
    p = MenuRenderer(MenuSpec(buttons={"style": style}), movie).render_all()[0]
    assert p.highlight.getbbox() is not None
