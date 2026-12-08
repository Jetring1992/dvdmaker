"""Everything a user can change about a DVD menu.

A MenuSpec is plain data: the web UI edits it, the API stores it, and
``dvdmaker.menu.render`` turns it into pictures. Every option here is chosen
to stay inside what the DVD-Video format can actually do, so any combination
still plays on any player:

* menus are 720x480 (NTSC) / 720x576 (PAL) MPEG-2 video, still or moving;
* button highlights are a subpicture overlay with at most 3 colours, so
  highlights are solid shapes or recoloured text, never gradients;
* a page holds at most 36 buttons (we cap far lower for readability).
"""

from __future__ import annotations

from enum import Enum
from typing import Dict, Optional

from pydantic import BaseModel, Field, field_validator

from dvdmaker.models import AspectRatio, TVStandard


class Template(str, Enum):
    CLASSIC = "classic"            # backdrop art, title and a button list on the left
    CINEMATIC = "cinematic"        # big centred title, buttons in a bar along the bottom
    EPISODE_GRID = "episode_grid"  # main page is a thumbnail grid of episodes
    POSTER_WALL = "poster_wall"    # poster on the left, info and buttons on the right
    SCRAPBOOK = "scrapbook"        # paper background, tilted photos: home videos
    KIDS = "kids"                  # chunky rounded buttons, bright colours
    MINIMAL = "minimal"            # plain background, small type, nothing else
    RETRO = "retro"                # pixel font, VHS-era colours
    DOUBLE_FEATURE = "double_feature"  # old-cinema marquee: posters in lights, for several movies


class ButtonStyle(str, Enum):
    TEXT = "text"            # label changes colour when highlighted
    UNDERLINE = "underline"  # bar under the label
    PILL = "pill"            # rounded outline around the label
    BOX = "box"              # square outline around the label
    ARROW = "arrow"          # pointer next to the label


class ButtonLayout(str, Enum):
    VERTICAL = "vertical"
    HORIZONTAL = "horizontal"


class Align(str, Enum):
    LEFT = "left"
    CENTER = "center"
    RIGHT = "right"


class TitlePosition(str, Enum):
    TOP_LEFT = "top_left"
    TOP_CENTER = "top_center"
    CENTER = "center"
    BOTTOM_LEFT = "bottom_left"


class Size(str, Enum):
    S = "s"
    M = "m"
    L = "l"
    XL = "xl"


class BackgroundKind(str, Enum):
    ART = "art"        # the backdrop (fanart) from the media server
    POSTER = "poster"  # the poster, enlarged and blurred
    SOLID = "solid"    # a single colour
    IMAGE = "image"    # an uploaded picture
    MOTION = "motion"  # a looping clip from the video itself
    COLLAGE = "collage"  # a scattered mosaic of every title's artwork (great for mix discs)


class AudioKind(str, Enum):
    NONE = "none"
    THEME = "theme"  # the theme song your media server has for the show or movie
    CLIP = "clip"    # the soundtrack of the motion-background clip
    FILE = "file"    # an uploaded audio file


class OnInsert(str, Enum):
    MENU = "menu"            # show the main menu
    PLAY = "play"            # start the first title, menu afterwards
    PLAY_ALL = "play_all"    # play every title in order, menu afterwards


class AfterTitle(str, Enum):
    MENU = "menu"  # go back to the menu (Play All still continues)
    NEXT = "next"  # always continue to the next episode


def _hex(v: str) -> str:
    v = v.strip()
    if not v.startswith("#") or len(v) not in (4, 7):
        raise ValueError("colours are #RGB or #RRGGBB")
    if len(v) == 4:
        v = "#" + "".join(c * 2 for c in v[1:])
    int(v[1:], 16)
    return v.upper()


class Background(BaseModel):
    kind: BackgroundKind = BackgroundKind.ART
    color: str = "#14171C"
    image: Optional[str] = None
    dim: int = Field(35, ge=0, le=90, description="darken the picture, in percent")
    blur: int = Field(0, ge=0, le=40)
    vignette: bool = True
    motion_start: float = Field(300.0, ge=0, description="where in the video the clip starts (s)")
    motion_length: float = Field(20.0, ge=5, le=60)

    _c = field_validator("color")(lambda cls, v: _hex(v))


class TextOptions(BaseModel):
    title_override: Optional[str] = None
    subtitle_override: Optional[str] = None
    show_subtitle: bool = True       # "Season 2", the year, etc.
    show_disc_number: bool = True    # "Disc 1 of 3"
    show_synopsis: bool = False
    custom_line: Optional[str] = None  # e.g. "Merry Christmas from the Lees"
    use_logo: bool = True            # use the clear-logo art instead of typed title when available
    position: TitlePosition = TitlePosition.TOP_LEFT
    size: Size = Size.L
    font: str = "Oswald"
    color: str = "#FFFFFF"
    shadow: bool = True

    _c = field_validator("color")(lambda cls, v: _hex(v))


class ButtonOptions(BaseModel):
    style: ButtonStyle = ButtonStyle.TEXT
    layout: ButtonLayout = ButtonLayout.VERTICAL
    align: Align = Align.LEFT
    font: str = "Inter"
    size: Size = Size.M
    color: str = "#FFFFFF"
    highlight_color: str = "#F5A524"
    select_color: str = "#FFFFFF"
    uppercase: bool = False
    labels: Dict[str, str] = Field(
        default_factory=dict,
        description="rename buttons, e.g. {'play_all': 'Watch everything'}",
    )

    _c = field_validator("color", "highlight_color", "select_color")(lambda cls, v: _hex(v))


class PageOptions(BaseModel):
    episodes: bool = True            # an episode list page on discs with several titles
    episodes_per_page: int = Field(6, ge=2, le=12)
    episode_thumbnails: bool = True
    scenes: bool = True              # scene selection with chapter thumbnails
    scenes_per_page: int = Field(6, ge=2, le=12)
    setup: bool = True               # audio and subtitle choices (only when there is a choice)


class AudioOptions(BaseModel):
    kind: AudioKind = AudioKind.THEME
    file: Optional[str] = None
    volume: float = Field(0.8, ge=0.0, le=1.0)
    fade: bool = True
    length: float = Field(30.0, ge=5, le=90, description="how long the menu loop lasts (s)")


class Behaviour(BaseModel):
    on_insert: OnInsert = OnInsert.MENU
    after_title: AfterTitle = AfterTitle.MENU
    subtitles_on: bool = False  # off: the disc tells the player to hide subtitles until someone turns them on
    timeout: int = Field(0, ge=0, le=600, description="seconds of no input before Play All starts; 0 = never")
    intermission: bool = True  # double features: a short "Intermission · up next" card between movies in Play All


class MenuSpec(BaseModel):
    template: Template = Template.CLASSIC
    standard: TVStandard = TVStandard.NTSC
    aspect: AspectRatio = AspectRatio.RATIO_16_9
    background: Background = Field(default_factory=Background)
    text: TextOptions = Field(default_factory=TextOptions)
    buttons: ButtonOptions = Field(default_factory=ButtonOptions)
    pages: PageOptions = Field(default_factory=PageOptions)
    audio: AudioOptions = Field(default_factory=AudioOptions)
    behaviour: Behaviour = Field(default_factory=Behaviour)
    safe_area: bool = True  # keep everything inside the TV-safe area

    @classmethod
    def from_template(cls, template: Template | str, /, **overrides) -> "MenuSpec":
        """The template's preset look, with any sections the caller overrides."""
        from dvdmaker.menu.templates import preset

        overrides.pop("template", None)  # a full design passed as overrides carries its own template name
        base = preset(Template(template))
        if not overrides:
            return base
        data = base.model_dump()
        for key, value in overrides.items():
            if isinstance(value, BaseModel):
                value = value.model_dump()
            if isinstance(value, dict) and isinstance(data.get(key), dict):
                data[key].update(value)
            else:
                data[key] = value
        return cls.model_validate(data)
