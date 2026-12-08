"""Preset looks. A template is just a MenuSpec with sensible values filled in;
every value can still be changed afterwards."""

from __future__ import annotations

from dvdmaker.menu.spec import (
    Align,
    AudioKind,
    Background,
    BackgroundKind,
    ButtonLayout,
    ButtonOptions,
    ButtonStyle,
    MenuSpec,
    PageOptions,
    Size,
    Template,
    TextOptions,
    TitlePosition,
)

DESCRIPTIONS = {
    Template.CLASSIC: "Backdrop art, title and a button list on the left",
    Template.CINEMATIC: "Big centred title, buttons along the bottom",
    Template.EPISODE_GRID: "Episode thumbnails right on the main menu",
    Template.POSTER_WALL: "Poster on the left, details and buttons on the right",
    Template.SCRAPBOOK: "Paper and tilted photos, made for home videos",
    Template.KIDS: "Big friendly buttons and bright colours",
    Template.MINIMAL: "Plain background, small type, nothing else",
    Template.RETRO: "Pixel type and VHS-era colours",
    Template.DOUBLE_FEATURE: "Old-cinema marquee with the posters in lights, for double features",
}


def preset(t: Template) -> MenuSpec:
    if t == Template.CLASSIC:
        return MenuSpec(template=t)
    if t == Template.CINEMATIC:
        return MenuSpec(
            template=t,
            background=Background(kind=BackgroundKind.ART, dim=45),
            text=TextOptions(position=TitlePosition.CENTER, size=Size.XL, font="Bebas Neue"),
            buttons=ButtonOptions(
                style=ButtonStyle.UNDERLINE, layout=ButtonLayout.HORIZONTAL, align=Align.CENTER,
                font="Oswald", uppercase=True,
            ),
        )
    if t == Template.EPISODE_GRID:
        return MenuSpec(
            template=t,
            background=Background(kind=BackgroundKind.ART, dim=60, blur=6),
            text=TextOptions(position=TitlePosition.TOP_LEFT, size=Size.M, font="Oswald"),
            buttons=ButtonOptions(style=ButtonStyle.BOX, layout=ButtonLayout.HORIZONTAL, align=Align.LEFT),
            pages=PageOptions(episodes_per_page=6),
        )
    if t == Template.POSTER_WALL:
        return MenuSpec(
            template=t,
            background=Background(kind=BackgroundKind.POSTER, dim=55, blur=18),
            text=TextOptions(position=TitlePosition.TOP_LEFT, size=Size.L, font="Playfair Display", show_synopsis=True),
            buttons=ButtonOptions(style=ButtonStyle.PILL, font="Inter"),
        )
    if t == Template.SCRAPBOOK:
        return MenuSpec(
            template=t,
            background=Background(kind=BackgroundKind.SOLID, color="#EFE6D4", dim=0, vignette=False),
            text=TextOptions(position=TitlePosition.TOP_CENTER, size=Size.XL, font="Caveat", color="#3B2A1A", shadow=False),
            buttons=ButtonOptions(
                style=ButtonStyle.UNDERLINE, layout=ButtonLayout.HORIZONTAL, align=Align.CENTER,
                font="Caveat", size=Size.L, color="#3B2A1A", highlight_color="#B4471F", select_color="#3B2A1A",
            ),
            audio=MenuSpec().audio.model_copy(update={"kind": AudioKind.NONE}),
        )
    if t == Template.KIDS:
        return MenuSpec(
            template=t,
            background=Background(kind=BackgroundKind.ART, dim=20),
            text=TextOptions(position=TitlePosition.TOP_CENTER, size=Size.XL, font="Fredoka", color="#FFF4C2"),
            buttons=ButtonOptions(
                style=ButtonStyle.PILL, layout=ButtonLayout.HORIZONTAL, align=Align.CENTER,
                font="Fredoka", size=Size.L, highlight_color="#FFD23F", select_color="#FF6B9A",
            ),
        )
    if t == Template.MINIMAL:
        return MenuSpec(
            template=t,
            background=Background(kind=BackgroundKind.SOLID, color="#0E0E10", dim=0, vignette=False),
            text=TextOptions(position=TitlePosition.BOTTOM_LEFT, size=Size.M, font="Inter"),
            buttons=ButtonOptions(style=ButtonStyle.ARROW, size=Size.S, highlight_color="#FFFFFF", select_color="#9AA0AA"),
            audio=MenuSpec().audio.model_copy(update={"kind": AudioKind.NONE}),
        )
    if t == Template.RETRO:
        return MenuSpec(
            template=t,
            background=Background(kind=BackgroundKind.SOLID, color="#1B1440", dim=0, vignette=True),
            text=TextOptions(position=TitlePosition.TOP_CENTER, size=Size.M, font="Press Start 2P", color="#FFD23F"),
            buttons=ButtonOptions(
                style=ButtonStyle.ARROW, align=Align.CENTER, font="Press Start 2P", size=Size.S,
                color="#7CE3FF", highlight_color="#FF5CA8", select_color="#FFD23F", uppercase=True,
            ),
        )
    if t == Template.DOUBLE_FEATURE:
        return MenuSpec(
            template=t,
            background=Background(kind=BackgroundKind.ART, dim=62, blur=10),
            text=TextOptions(position=TitlePosition.TOP_CENTER, size=Size.L, font="Bebas Neue", color="#FFE7A3"),
            buttons=ButtonOptions(
                style=ButtonStyle.PILL, layout=ButtonLayout.HORIZONTAL, align=Align.CENTER, font="Oswald",
                uppercase=True, highlight_color="#FFD23F", select_color="#FFFFFF",
            ),
        )
    raise ValueError(t)
