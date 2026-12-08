"""Turn a MenuSpec + DiscContent into DVD menu pages.

Each page comes out as four 720xH layers:

* ``still``     - the finished menu picture (RGB), used for still menus;
* ``overlay``   - the same without its background (RGBA), laid over a motion clip;
* ``highlight`` - what a button looks like when the remote is on it;
* ``select``    - what it looks like for the moment it is pressed.

Drawing happens at square-pixel size (854x480 for 16:9 NTSC, 640x480 for 4:3)
and is then squeezed to the 720-pixel-wide DVD frame, which is how DVD video
is stored. Highlight layers are thresholded after scaling so they contain one
solid colour plus transparency, as DVD subpictures require.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from functools import cached_property
from typing import List, Optional, Tuple

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

from dvdmaker.menu import fonts
from dvdmaker.menu.spec import (
    Align,
    BackgroundKind,
    ButtonLayout,
    ButtonStyle,
    MenuSpec,
    Size,
    Template,
    TitlePosition,
)
from dvdmaker.models import AspectRatio, DiscContent, TVStandard

Rect = Tuple[int, int, int, int]

DEFAULT_LABELS = {
    "play_all": "Play All",
    "play": "Play",
    "episodes": "Episodes",
    "scenes": "Scene Selection",
    "setup": "Audio & Subtitles",
    "main": "Main Menu",
    "prev": "Previous",
    "next": "Next",
    "subs_off": "Subtitles Off",
    "all_movies": "All Movies",
    "movie_menu": "Movie Menu",
}

TITLE_PX = {Size.S: 34, Size.M: 46, Size.L: 60, Size.XL: 80}
BUTTON_PX = {Size.S: 18, Size.M: 22, Size.L: 28, Size.XL: 34}
KIDS_FILLS = ["#FF6B9A", "#3DB4FF", "#4CC46A", "#FF9F1C", "#9B6BFF"]


# --------------------------------------------------------------------------- data


@dataclass
class Action:
    """What a button does. Turned into a DVD VM command by the authoring step."""

    kind: str  # play_all | play | scene | page | audio | subtitle
    arg: int | str = 0


@dataclass
class Button:
    key: str
    label: str
    action: Action
    rect: Rect = (0, 0, 0, 0)  # display space
    text_xy: Optional[Tuple[int, int]] = None
    font: Optional[ImageFont.FreeTypeFont] = None
    tile: Optional[Rect] = None  # thumbnail frame, for tile buttons
    compact: bool = False  # nav-row button


@dataclass
class SpuButton:
    """A button as spumux / dvdauthor see it: 720xH coordinates plus neighbours."""

    name: str
    x0: int
    y0: int
    x1: int
    y1: int
    up: str
    down: str
    left: str
    right: str
    action: Action


@dataclass
class PagePlan:
    id: str
    kind: str  # main | episodes | scenes | setup
    items: List[int] = field(default_factory=list)
    page_no: int = 1
    page_count: int = 1
    title: int = 0  # double features: which movie the page belongs to


@dataclass
class RenderedPage:
    id: str
    kind: str
    still: Image.Image
    overlay: Image.Image
    highlight: Image.Image
    select: Image.Image
    buttons: List[SpuButton]
    preview: Image.Image  # square-pixel picture with the first button highlighted


# --------------------------------------------------------------------------- helpers


def _rgb(hex_color: str, alpha: int = 255) -> Tuple[int, int, int, int]:
    h = hex_color.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), alpha)


def _chunks(seq: List[int], n: int) -> List[List[int]]:
    return [seq[i : i + n] for i in range(0, len(seq), n)]


def _open(path: Optional[str]) -> Optional[Image.Image]:
    if not path:
        return None
    try:
        img = Image.open(path)
        img.load()
        return img
    except Exception:
        return None


def _cover(img: Image.Image, w: int, h: int) -> Image.Image:
    return ImageOps.fit(img.convert("RGB"), (w, h), Image.LANCZOS, centering=(0.5, 0.35))


def _fit_text(font: ImageFont.FreeTypeFont, text: str, max_w: int) -> str:
    if font.getlength(text) <= max_w:
        return text
    while text and font.getlength(text + "…") > max_w:
        text = text[:-1]
    return text.rstrip() + "…"


def _wrap(font: ImageFont.FreeTypeFont, text: str, max_w: int, max_lines: int) -> List[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        if font.getlength(trial) <= max_w:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = w
        if len(lines) == max_lines:
            break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    if len(lines) == max_lines and " ".join(lines) != " ".join(words):
        lines[-1] = _fit_text(font, lines[-1] + " …", max_w)
    return lines


def _fmt_time(sec: float) -> str:
    sec = int(sec)
    h, m, s = sec // 3600, (sec % 3600) // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _threshold(layer: Image.Image, color: str) -> Image.Image:
    """Collapse an anti-aliased RGBA layer to one solid colour + transparency."""
    alpha = layer.getchannel("A").point(lambda a: 255 if a >= 110 else 0)
    solid = Image.new("RGBA", layer.size, _rgb(color))
    out = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    out.paste(solid, (0, 0), alpha)
    return out


# --------------------------------------------------------------------------- renderer


class MenuRenderer:
    def __init__(self, spec: MenuSpec, content: DiscContent, movie_page: bool = False):
        self.spec = spec
        self.content = content
        self.movie_page = movie_page  # one movie's own menu inside a double feature
        pal = spec.standard == TVStandard.PAL
        self.H = 576 if pal else 480
        self.W = 720
        wide = spec.aspect == AspectRatio.RATIO_16_9
        self.DW = round(self.H * (16 / 9 if wide else 4 / 3))
        self.k = self.H / 480  # scale factor for sizes given at 480 lines
        mx = round(self.DW * (0.10 if spec.safe_area else 0.05))
        my = round(self.H * (0.10 if spec.safe_area else 0.05))
        self.safe: Rect = (mx, my, self.DW - mx, self.H - my)
        self.labels = {**DEFAULT_LABELS, **spec.buttons.labels}
        if movie_page:  # inside a movie's pages, "Main Menu" means that movie's menu
            self.labels["main"] = self.labels.get("movie_menu", DEFAULT_LABELS["movie_menu"])

    # ---- sizes and fonts

    def px(self, v: float) -> int:
        return round(v * self.k)

    def title_font(self, size: Optional[Size] = None) -> ImageFont.FreeTypeFont:
        return fonts.load(self.spec.text.font, self.px(TITLE_PX[size or self.spec.text.size]))

    def button_font(self, compact: bool = False) -> ImageFont.FreeTypeFont:
        size = self.spec.buttons.size
        px = BUTTON_PX[size]
        if compact:
            px = min(px, BUTTON_PX[Size.M]) - 3
        return fonts.load(self.spec.buttons.font, self.px(px))

    def body_font(self, px: int) -> ImageFont.FreeTypeFont:
        return fonts.load("Inter", self.px(px))

    def label(self, key: str) -> str:
        text = self.labels.get(key, key)
        return text.upper() if self.spec.buttons.uppercase else text

    # ---- page planning

    @cached_property
    def has_setup(self) -> bool:
        c = self.content
        return self.spec.pages.setup and (len(c.audio_tracks) > 1 or len(c.subtitle_tracks) > 0)

    @cached_property
    def plans(self) -> List[PagePlan]:
        if self.content.features:
            return self._feature_plans()
        c, p, t = self.content, self.spec.pages, self.spec.template
        series = c.is_series
        grid_main = series and t == Template.EPISODE_GRID
        plans: List[PagePlan] = []
        ep_chunks = _chunks(list(range(len(c.titles))), p.episodes_per_page) if series and (p.episodes or grid_main) else []
        chapters = c.titles[0].chapters if (c.titles and not series) else []
        sc_chunks = _chunks(list(range(len(chapters))), p.scenes_per_page) if (p.scenes and len(chapters) > 1) else []

        if grid_main and ep_chunks:
            plans.append(PagePlan("main", "episodes", ep_chunks[0], 1, len(ep_chunks)))
            for i, ch in enumerate(ep_chunks[1:], start=2):
                plans.append(PagePlan(f"episodes-{i}", "episodes", ch, i, len(ep_chunks)))
        else:
            plans.append(PagePlan("main", "main"))
            for i, ch in enumerate(ep_chunks, start=1):
                plans.append(PagePlan(f"episodes-{i}", "episodes", ch, i, len(ep_chunks)))
        for i, ch in enumerate(sc_chunks, start=1):
            plans.append(PagePlan(f"scenes-{i}", "scenes", ch, i, len(sc_chunks)))
        if self.has_setup:
            plans.append(PagePlan("setup", "setup"))
        return plans

    # ---- double features: a poster menu, then each movie's own menus

    def _feature_plans(self) -> List[PagePlan]:
        plans = [PagePlan("main", "features", list(range(len(self.content.titles))))]
        for k in range(len(self.content.titles)):
            plans.append(PagePlan(f"movie-{k}", "movie", [k], title=k))
            for cp in self.movie(k).plans:
                if cp.kind == "scenes":
                    plans.append(PagePlan(f"scenes-{k}-{cp.page_no}", "scenes", cp.items, cp.page_no, cp.page_count, title=k))
        if self.has_setup:
            plans.append(PagePlan("setup", "setup"))
        return plans

    def movie(self, k: int) -> "MenuRenderer":
        """A renderer for one movie's own pages, drawn with that movie's artwork."""
        cache = self.__dict__.setdefault("_movies", {})
        if k not in cache:
            c, t = self.content, self.content.titles[k]
            mc = DiscContent(title=t.name, year=t.year, synopsis=t.synopsis,
                             backdrop=t.backdrop or c.backdrop, poster=t.poster, logo=t.logo, theme_song=c.theme_song,
                             titles=[t], audio_tracks=c.audio_tracks, subtitle_tracks=c.subtitle_tracks)
            spec = self.spec
            if spec.background.kind in (BackgroundKind.IMAGE, BackgroundKind.COLLAGE):
                # a picture chosen for the main menu; each movie's own menu keeps its own artwork
                spec = spec.model_copy(deep=True)
                spec.background.kind = BackgroundKind.ART
            cache[k] = MenuRenderer(spec, mc, movie_page=True)
        return cache[k]

    def page_label(self, plan: PagePlan) -> str:
        """A name for the page in the designer's tabs."""
        if plan.kind == "features":
            return "Main menu"
        if plan.kind == "movie":
            return self.content.titles[plan.title].name
        if plan.kind == "setup":
            return "Audio & subtitles"
        if plan.kind == "scenes" and self.content.features:
            name = self.content.titles[plan.title].name
            return f"{name} · scenes" + (f" {plan.page_no}" if plan.page_count > 1 else "")
        if plan.kind == "main":
            return "Main menu"
        base = "Episodes" if plan.kind == "episodes" else "Scenes"
        return base + (f" {plan.page_no}" if plan.page_count > 1 else "")

    def _render_movie_page(self, plan: PagePlan) -> "RenderedPage":
        """Render one of a movie's pages with its own renderer, then point its buttons at this disc's pages."""
        k = plan.title
        child = self.movie(k)
        cid = "main" if plan.kind == "movie" else f"scenes-{plan.page_no}"
        page = child.render(next(p for p in child.plans if p.id == cid))
        ids = {"main": f"movie-{k}", "setup": "setup", "__all__": "main"}
        for b in page.buttons:
            a = b.action
            if a.kind == "play":
                b.action = Action("play", k)
            elif a.kind == "scene":
                b.action = Action("scene", f"{k}:{a.arg}")
            elif a.kind == "page":
                arg = str(a.arg)
                b.action = Action("page", ids.get(arg, f"scenes-{k}-{arg.split('-')[-1]}" if arg.startswith("scenes-") else arg))
        page.id, page.kind = plan.id, plan.kind
        return page

    def _layout_features(self, layer: Image.Image, plan: PagePlan) -> List[Button]:
        """Posters side by side; each opens that movie's menu. Play All and Audio & Subtitles below."""
        c, t = self.content, self.spec.template
        x0, y0, x1, y1 = self.safe
        layer.alpha_composite(self._gradient("bottom", 170, 0.5))
        title_layer = Image.new("RGBA", layer.size, (0, 0, 0, 0))
        used = self._draw_title_block(title_layer, (x0, y0, x1, y1), Align.CENTER, "top")
        if t == Template.DOUBLE_FEATURE:
            self._marquee(layer, used)
        layer.alpha_composite(title_layer)

        f = self.button_font()
        nav = [Button("play_all", self.label("play_all"), Action("play_all"), font=f)]
        if self.has_setup:
            nav.append(Button("setup", self.label("setup"), Action("page", "setup"), font=f))
        nav_area = self._place_label_buttons(nav, (x0, used[3], x1, y1), ButtonLayout.HORIZONTAL, Align.CENTER,
                                             anchor="bottom", gap=self.px(26))

        n = max(1, len(c.titles))
        marquee = t == Template.DOUBLE_FEATURE
        fpad = self.px(16) if marquee else 0  # room for the lit frame around each poster
        cap_h = self.px(40)
        top = used[3] + (self.px(14) + fpad + self.px(10) if marquee else self.px(18))  # below the sign
        bottom = nav_area[1] - self.px(16)
        gap = self.px(34 if n <= 2 else 22) + 2 * fpad
        ph = max(self.px(60), bottom - top - cap_h - fpad)
        pw = round(ph * 2 / 3)
        if pw * n + gap * (n - 1) > x1 - x0:
            pw = (x1 - x0 - gap * (n - 1)) // n
            ph = round(pw * 3 / 2)
        total = pw * n + gap * (n - 1)
        px0 = x0 + (x1 - x0 - total) // 2
        py0 = top + max(0, (bottom - top - cap_h - fpad - ph) // 2)
        name_font = fonts.load(self.spec.buttons.font, self.px(16))
        small = self.body_font(12)
        tiles: List[Button] = []
        for k, title in enumerate(c.titles):
            rx = px0 + k * (pw + gap)
            rect = (rx, py0, rx + pw, py0 + ph)
            if t == Template.DOUBLE_FEATURE:
                self._bulb_frame(layer, rect)
            img = _open(title.poster) or _open(title.backdrop) or _open(title.thumb)
            if img is not None:
                self._paste_image(layer, img, rect, radius=self.px(4))
            else:
                ImageDraw.Draw(layer).rounded_rectangle(rect, radius=self.px(4), fill=(30, 34, 44, 235))
                nf = fonts.load(self.spec.text.font, self.px(24))
                for i, ln in enumerate(_wrap(nf, title.name, pw - self.px(16), 3)):
                    ImageDraw.Draw(layer).text((rx + pw // 2, py0 + ph // 2 - self.px(30) + i * self.px(30)), ln, font=nf,
                                               fill=(225, 228, 234, 255), anchor="mm")
            name = _fit_text(name_font, title.name.upper() if self.spec.buttons.uppercase else title.name, pw + gap - self.px(8))
            nw = round(name_font.getlength(name))
            cy = py0 + ph + fpad
            self._text(layer, (rx + (pw - nw) // 2, cy + self.px(6)), name, name_font, self.spec.buttons.color, True)
            if title.year:
                yw = round(small.getlength(title.year))
                self._text(layer, (rx + (pw - yw) // 2, cy + self.px(26)), title.year, small, "#C9CDD4", True)
            b = Button(f"mv{k}", title.name, Action("page", f"movie-{k}"), font=f)
            b.tile = rect
            b.rect = (rect[0] - self.px(6), rect[1] - self.px(6), rect[2] + self.px(6), rect[3] + self.px(6))
            tiles.append(b)
        for i, b in enumerate(nav):
            self._draw_label_button(layer, b, i)
        return tiles + nav

    def _bulbs(self, layer: Image.Image, rect: Rect, step: int, r: int):
        """Little marquee light bulbs around a rectangle."""
        d = ImageDraw.Draw(layer)
        x0, y0, x1, y1 = rect
        glow = Image.new("RGBA", layer.size, (0, 0, 0, 0))
        g = ImageDraw.Draw(glow)
        pts = []
        for x in range(x0, x1 + 1, step):
            pts += [(x, y0), (x, y1)]
        for y in range(y0 + step, y1, step):
            pts += [(x0, y), (x1, y)]
        for (x, y) in pts:
            g.ellipse((x - r * 2, y - r * 2, x + r * 2, y + r * 2), fill=(255, 200, 90, 90))
        layer.alpha_composite(glow.filter(ImageFilter.GaussianBlur(r * 1.5)))
        for (x, y) in pts:
            d.ellipse((x - r, y - r, x + r, y + r), fill=(255, 236, 170, 255))

    def _bulb_frame(self, layer: Image.Image, rect: Rect):
        pad = self.px(12)
        fr = (rect[0] - pad, rect[1] - pad, rect[2] + pad, rect[3] + pad)
        ImageDraw.Draw(layer).rounded_rectangle(fr, radius=self.px(6), fill=(64, 10, 16, 235),
                                                outline=(196, 150, 70, 255), width=self.px(2))
        self._bulbs(layer, (fr[0] + self.px(5), fr[1] + self.px(5), fr[2] - self.px(5), fr[3] - self.px(5)),
                    self.px(16), max(2, self.px(2.4)))

    def _marquee(self, layer: Image.Image, used: Rect):
        """The title on a lit cinema marquee sign."""
        padx, pady = self.px(30), self.px(14)
        sign = (used[0] - padx, used[1] - pady, used[2] + padx, used[3] + pady)
        ImageDraw.Draw(layer).rounded_rectangle(sign, radius=self.px(10), fill=(90, 14, 22, 240),
                                                outline=(214, 170, 80, 255), width=self.px(3))
        self._bulbs(layer, (sign[0] + self.px(7), sign[1] + self.px(7), sign[2] - self.px(7), sign[3] - self.px(7)),
                    self.px(18), max(2, self.px(2.6)))

    def intermission(self, next_title: int) -> Image.Image:
        """The card shown between movies during Play All, as a 720-wide DVD frame."""
        c, W, H = self.content, self.DW, self.H
        t = c.titles[next_title]
        img = self.background.convert("RGBA")
        img.alpha_composite(Image.new("RGBA", (W, H), (0, 0, 0, 150)))
        x0, y0, x1, y1 = self.safe
        big = fonts.load(self.spec.text.font, self.px(64))
        word = "INTERMISSION"
        bw = round(big.getlength(word))
        asc, desc = big.getmetrics()
        ty = y0 + self.px(10)
        if self.spec.template == Template.DOUBLE_FEATURE:
            self._marquee(img, ((W - bw) // 2, ty, (W + bw) // 2, ty + asc + desc))
        self._text(img, ((W - bw) // 2, ty), word, big, self.spec.text.color, True)
        poster = _open(t.poster) or _open(t.backdrop)
        top = ty + asc + desc + self.px(40)
        sf = self.body_font(18)
        nf = fonts.load(self.spec.buttons.font, self.px(30))
        line2 = _fit_text(nf, t.name, x1 - x0)
        if poster is not None:
            ph = y1 - top - self.px(70)
            pw = round(ph * 2 / 3)
            self._paste_image(img, poster, ((W - pw) // 2, top, (W + pw) // 2, top + ph), radius=self.px(4))
            top += ph + self.px(14)
        up = "Up next"
        self._text(img, ((W - round(sf.getlength(up))) // 2, top), up, sf, "#C9CDD4", True)
        self._text(img, ((W - round(nf.getlength(line2))) // 2, top + self.px(22)), line2, nf, self.spec.buttons.color, True)
        return img.convert("RGB").resize((self.W, self.H), Image.LANCZOS)

    def page_index(self, page_id: str) -> int:
        """1-based menu number for dvdauthor."""
        for i, p in enumerate(self.plans, start=1):
            if p.id == page_id:
                return i
        raise KeyError(page_id)

    def _episode_page_id(self, n: int) -> str:
        if self.spec.template == Template.EPISODE_GRID and self.content.is_series:
            return "main" if n == 1 else f"episodes-{n}"
        return f"episodes-{n}"

    # ---- background

    @cached_property
    def background(self) -> Image.Image:
        bg_opt, c = self.spec.background, self.content
        W, H = self.DW, self.H
        src = None
        if bg_opt.kind in (BackgroundKind.ART, BackgroundKind.MOTION):
            src = _open(c.backdrop) or _open(c.poster)
        elif bg_opt.kind == BackgroundKind.POSTER:
            src = _open(c.poster) or _open(c.backdrop)
        elif bg_opt.kind == BackgroundKind.IMAGE:
            src = _open(bg_opt.image)
        elif bg_opt.kind == BackgroundKind.COLLAGE:
            img = self._collage()
            return img.filter(ImageFilter.GaussianBlur(self.px(bg_opt.blur))) if bg_opt.blur else img
        if src is not None:
            img = _cover(src, W, H)
            blur = bg_opt.blur if bg_opt.kind != BackgroundKind.POSTER else max(bg_opt.blur, 18)
        else:
            img = Image.new("RGB", (W, H), _rgb(bg_opt.color)[:3])
            blur = 0
        if self.spec.template == Template.SCRAPBOOK and bg_opt.kind == BackgroundKind.SOLID:
            img = self._paper(img)
        if blur:
            img = img.filter(ImageFilter.GaussianBlur(self.px(blur)))
        return img

    def _collage(self) -> Image.Image:
        """Tilted snapshots of every title (and chapter) scattered across the screen."""
        import random

        c, W, H = self.content, self.DW, self.H
        paths = [t.thumb for t in c.titles if t.thumb]
        for t in c.titles:
            paths += [ch.thumb for ch in t.chapters if ch.thumb]
        paths += [c.backdrop, c.poster]
        pics = [im for im in (_open(p) for p in dict.fromkeys(p for p in paths if p)) if im is not None]
        canvas = Image.new("RGB", (W, H), _rgb(self.spec.background.color)[:3]).convert("RGBA")
        if not pics:
            return canvas.convert("RGB")
        rnd = random.Random(len(pics) * 7919 + len(c.title))
        cols, rows = (5, 4) if W > H * 1.5 else (4, 4)
        cw, ch = W / cols, H / rows
        cells = [(x, y) for y in range(rows) for x in range(cols)]
        rnd.shuffle(cells)
        for n, (x, y) in enumerate(cells + cells[: len(cells) // 2]):
            pic = pics[n % len(pics)]
            w = round(cw * rnd.uniform(1.05, 1.45))
            h = round(w * 9 / 16)
            card = Image.new("RGBA", (w + self.px(10), h + self.px(10)), (245, 245, 240, 255))
            card.paste(ImageOps.fit(pic.convert("RGB"), (w, h), Image.LANCZOS), (self.px(5), self.px(5)))
            card = card.rotate(rnd.uniform(-9, 9), resample=Image.BICUBIC, expand=True)
            cx = round((x + rnd.uniform(0.2, 0.8)) * cw - card.width / 2)
            cy = round((y + rnd.uniform(0.2, 0.8)) * ch - card.height / 2)
            shadow = Image.new("RGBA", card.size, (0, 0, 0, 0))
            shadow.paste(Image.new("RGBA", card.size, (0, 0, 0, 110)), (0, 0), card.getchannel("A"))
            canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(4)), (max(-card.width, cx + 4), max(-card.height, cy + 6)))
            canvas.alpha_composite(card, (max(-card.width, cx), max(-card.height, cy)))
        return canvas.convert("RGB")

    def _paper(self, img: Image.Image) -> Image.Image:
        noise = Image.effect_noise(img.size, 18).convert("L")
        tint = Image.merge("RGB", [noise, noise, noise])
        return Image.blend(img, ImageChops.multiply(img, ImageOps.autocontrast(tint, cutoff=40)), 0.12)

    def _shade_layer(self) -> Image.Image:
        """Dim + vignette, as an RGBA layer that goes above the background
        (so it also darkens a moving background)."""
        W, H = self.DW, self.H
        layer = Image.new("RGBA", (W, H), (0, 0, 0, round(255 * self.spec.background.dim / 100)))
        if self.spec.background.vignette:
            mask = Image.new("L", (W, H), 0)
            d = ImageDraw.Draw(mask)
            d.ellipse((-W * 0.15, -H * 0.2, W * 1.15, H * 1.2), fill=255)
            mask = mask.filter(ImageFilter.GaussianBlur(self.px(70)))
            vig = Image.new("RGBA", (W, H), (0, 0, 0, 150))
            vig.putalpha(ImageChops.subtract(Image.new("L", (W, H), 150), mask.point(lambda v: v * 150 // 255)))
            layer = Image.alpha_composite(layer, vig)
        return layer

    def _gradient(self, direction: str, strength: int, extent: float) -> Image.Image:
        """A dark scrim that keeps text readable over busy art."""
        W, H = self.DW, self.H
        if direction in ("left", "right"):
            ramp = Image.linear_gradient("L").rotate(90, expand=True).resize((W, H))
            ramp = ImageOps.invert(ramp) if direction == "left" else ramp
        else:
            ramp = Image.linear_gradient("L").resize((W, H))
            ramp = ramp if direction == "bottom" else ImageOps.invert(ramp)
        lo = 255 * (1 - extent)
        ramp = ramp.point(lambda v: 0 if v < lo else round((v - lo) / (255 - lo) * strength))
        out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        out.putalpha(ramp)
        return out

    # ---- drawing primitives

    def _text(self, layer: Image.Image, xy, text, font, color, shadow: bool, stroke: int = 0, stroke_color="#000000"):
        if shadow:
            sh = Image.new("RGBA", layer.size, (0, 0, 0, 0))
            ImageDraw.Draw(sh).text((xy[0] + self.px(2), xy[1] + self.px(2)), text, font=font, fill=(0, 0, 0, 200),
                                    anchor="la", stroke_width=stroke)
            layer.alpha_composite(sh.filter(ImageFilter.GaussianBlur(self.px(3))))
        ImageDraw.Draw(layer).text(xy, text, font=font, fill=_rgb(color), anchor="la",
                                   stroke_width=stroke, stroke_fill=_rgb(stroke_color))

    def _paste_image(self, layer: Image.Image, img: Image.Image, rect: Rect, radius: int = 0, shadow: bool = True):
        x0, y0, x1, y1 = rect
        pic = ImageOps.fit(img.convert("RGB"), (x1 - x0, y1 - y0), Image.LANCZOS)
        mask = Image.new("L", pic.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, pic.size[0] - 1, pic.size[1] - 1), radius=radius, fill=255)
        if shadow:
            sh = Image.new("RGBA", layer.size, (0, 0, 0, 0))
            ImageDraw.Draw(sh).rounded_rectangle((x0 + 3, y0 + 6, x1 + 3, y1 + 6), radius=radius, fill=(0, 0, 0, 150))
            layer.alpha_composite(sh.filter(ImageFilter.GaussianBlur(self.px(6))))
        layer.paste(pic.convert("RGBA"), (x0, y0), mask)

    # ---- title block

    def _title_lines(self) -> Tuple[str, Optional[str]]:
        c, t = self.content, self.spec.text
        title = t.title_override or c.title
        parts = []
        if t.show_subtitle:
            sub = t.subtitle_override or c.subtitle or c.year
            if sub:
                parts.append(sub)
        if t.show_disc_number and c.disc_count > 1:
            parts.append(f"Disc {c.disc_index} of {c.disc_count}")
        return title, " · ".join(parts) or None

    def _draw_title_block(self, layer: Image.Image, region: Rect, align: Align, anchor: str = "top") -> Rect:
        """Logo or title, subtitle line, optional synopsis and custom line. Returns the area used."""
        t = self.spec.text
        x0, y0, x1, y1 = region
        width = x1 - x0
        title, sub = self._title_lines()
        items = []  # (kind, payload, height)
        logo = _open(self.content.logo) if t.use_logo else None
        if logo is not None:
            max_h = self.px({Size.S: 60, Size.M: 80, Size.L: 105, Size.XL: 135}[t.size])
            max_w = min(width, self.px(420))
            logo = logo.convert("RGBA")
            ratio = min(max_w / logo.width, max_h / logo.height)
            logo = logo.resize((max(1, round(logo.width * ratio)), max(1, round(logo.height * ratio))), Image.LANCZOS)
            items.append(("logo", logo, logo.height))
        else:
            tf = self.title_font()
            lines = _wrap(tf, title, width, 2)
            asc, desc = tf.getmetrics()
            for ln in lines:
                lead = 1.25 if self.spec.text.font == "Press Start 2P" else 0.92
                items.append(("title", (ln, tf), round((asc + desc) * lead)))
        if sub:
            sf = self.body_font(15)
            items.append(("gap", None, self.px(8)))
            items.append(("sub", (sub, sf), self.px(20)))
        if t.show_synopsis and self.content.synopsis:
            bf = self.body_font(14)
            items.append(("gap", None, self.px(10)))
            for ln in _wrap(bf, self.content.synopsis, min(width, self.px(440)), 4):
                items.append(("body", (ln, bf), self.px(20)))
        if t.custom_line:
            cf = fonts.load(t.font, self.px(22))
            items.append(("gap", None, self.px(10)))
            items.append(("custom", (t.custom_line, cf), self.px(28)))

        total = sum(h for _, _, h in items)
        y = y0 if anchor == "top" else (y1 - total if anchor == "bottom" else y0 + (y1 - y0 - total) // 2)
        top = y
        used_x0, used_x1 = x1, x0
        title_stroke = self.px(3) if self.spec.template in (Template.KIDS, Template.RETRO) else 0
        stroke_color = "#2A1458" if self.spec.template == Template.RETRO else "#1A1A2E"
        for kind, payload, h in items:
            if kind == "gap":
                y += h
                continue
            if kind == "logo":
                w = payload.width
                x = x0 if align == Align.LEFT else (x1 - w if align == Align.RIGHT else x0 + (width - w) // 2)
                layer.alpha_composite(payload, (x, y))
                used_x0, used_x1 = min(used_x0, x), max(used_x1, x + w)
            else:
                text, font = payload
                w = round(font.getlength(text))
                x = x0 if align == Align.LEFT else (x1 - w if align == Align.RIGHT else x0 + (width - w) // 2)
                color = t.color if kind in ("title", "custom") else (t.color if kind == "sub" else "#D8DBE0")
                if kind in ("sub", "body") and t.color.upper() in ("#3B2A1A",):
                    color = "#5A4632"
                self._text(layer, (x, y), text, font, color, t.shadow and kind != "body",
                           stroke=title_stroke if kind == "title" else 0, stroke_color=stroke_color)
                used_x0, used_x1 = min(used_x0, x), max(used_x1, x + w)
            y += h
        return (used_x0, top, used_x1, y)

    # ---- buttons

    def _measure(self, b: Button) -> Tuple[int, int]:
        font = b.font
        asc, desc = font.getmetrics()
        tw = round(font.getlength(b.label))
        style = self.spec.buttons.style
        padx = self.px(18) if style in (ButtonStyle.PILL, ButtonStyle.BOX) or self.spec.template == Template.KIDS else self.px(6)
        if style == ButtonStyle.ARROW:
            padx = self.px(6)
            tw += self.px(26)
        pady = self.px(8)
        return tw + 2 * padx, asc + desc + 2 * pady

    def _place_label_buttons(self, btns: List[Button], region: Rect, layout: ButtonLayout, align: Align,
                             anchor: str = "top", gap: Optional[int] = None) -> Rect:
        """Lay out text buttons inside region; sets rect/text_xy. Returns the area used."""
        if not btns:
            return (region[0], region[1], region[0], region[1])
        x0, y0, x1, y1 = region
        sizes = [self._measure(b) for b in btns]
        if layout == ButtonLayout.VERTICAL:
            gap = self.px(6) if gap is None else gap
            total_h = sum(h for _, h in sizes) + gap * (len(btns) - 1)
            y = y0 if anchor == "top" else (y1 - total_h if anchor == "bottom" else y0 + (y1 - y0 - total_h) // 2)
            for b, (w, h) in zip(btns, sizes):
                x = x0 if align == Align.LEFT else (x1 - w if align == Align.RIGHT else x0 + (x1 - x0 - w) // 2)
                self._set_rect(b, (x, y, x + w, y + h))
                y += h + gap
        else:
            gap = self.px(22) if gap is None else gap
            # wrap into rows if needed
            rows, cur, cur_w = [], [], 0
            for b, (w, h) in zip(btns, sizes):
                if cur and cur_w + gap + w > x1 - x0:
                    rows.append(cur)
                    cur, cur_w = [], 0
                cur.append((b, w, h))
                cur_w += (gap if cur_w else 0) + w
            rows.append(cur)
            row_h = max(h for _, h in sizes)
            total_h = row_h * len(rows) + self.px(8) * (len(rows) - 1)
            y = y0 if anchor == "top" else (y1 - total_h if anchor == "bottom" else y0 + (y1 - y0 - total_h) // 2)
            for row in rows:
                row_w = sum(w for _, w, _ in row) + gap * (len(row) - 1)
                x = x0 if align == Align.LEFT else (x1 - row_w if align == Align.RIGHT else x0 + (x1 - x0 - row_w) // 2)
                for b, w, h in row:
                    self._set_rect(b, (x, y, x + w, y + row_h))
                    x += w + gap
                y += row_h + self.px(8)
        xs = [b.rect[0] for b in btns] + [b.rect[2] for b in btns]
        ys = [b.rect[1] for b in btns] + [b.rect[3] for b in btns]
        return (min(xs), min(ys), max(xs), max(ys))

    def _set_rect(self, b: Button, rect: Rect):
        b.rect = rect
        x0, y0, x1, y1 = rect
        asc, desc = b.font.getmetrics()
        tw = round(b.font.getlength(b.label))
        ty = y0 + (y1 - y0 - (asc + desc)) // 2
        if self.spec.buttons.style == ButtonStyle.ARROW:
            tx = x0 + self.px(6) + self.px(26)
        else:
            tx = x0 + (x1 - x0 - tw) // 2
        b.text_xy = (tx, ty)

    def _draw_label_button(self, layer: Image.Image, b: Button, index: int):
        opt = self.spec.buttons
        d = ImageDraw.Draw(layer)
        if self.spec.template == Template.KIDS and not b.compact:
            fill = _rgb(KIDS_FILLS[index % len(KIDS_FILLS)])
            sh = Image.new("RGBA", layer.size, (0, 0, 0, 0))
            r = (b.rect[3] - b.rect[1]) // 2
            ImageDraw.Draw(sh).rounded_rectangle(
                (b.rect[0] + 2, b.rect[1] + self.px(5), b.rect[2] + 2, b.rect[3] + self.px(5)), radius=r, fill=(0, 0, 0, 120))
            layer.alpha_composite(sh.filter(ImageFilter.GaussianBlur(3)))
            d.rounded_rectangle(b.rect, radius=r, fill=fill)
            self._text(layer, b.text_xy, b.label, b.font, "#FFFFFF", False, stroke=self.px(1), stroke_color="#00000055")
            return
        if opt.style == ButtonStyle.PILL:
            r = (b.rect[3] - b.rect[1]) // 2
            d.rounded_rectangle(b.rect, radius=r, fill=(0, 0, 0, 110))
        elif opt.style == ButtonStyle.BOX:
            d.rectangle(b.rect, fill=(0, 0, 0, 110))
        self._text(layer, b.text_xy, b.label, b.font, opt.color, self.spec.text.shadow)

    def _draw_highlight(self, layer: Image.Image, b: Button, color: str):
        d = ImageDraw.Draw(layer)
        c = _rgb(color)
        t = self.px(3)
        if b.tile is not None:
            x0, y0, x1, y1 = b.tile
            g = self.px(4)
            d.rectangle((x0 - g, y0 - g, x1 + g, y1 + g), outline=c, width=self.px(4))
            return
        style = self.spec.buttons.style
        if self.spec.template == Template.KIDS and not b.compact:
            r = (b.rect[3] - b.rect[1]) // 2 + self.px(4)
            x0, y0, x1, y1 = b.rect
            d.rounded_rectangle((x0 - self.px(5), y0 - self.px(5), x1 + self.px(5), y1 + self.px(5)), radius=r, outline=c, width=self.px(5))
            return
        x0, y0, x1, y1 = b.rect
        if style == ButtonStyle.TEXT:
            d.text(b.text_xy, b.label, font=b.font, fill=c, anchor="la")
        elif style == ButtonStyle.UNDERLINE:
            tx = b.text_xy[0]
            tw = round(b.font.getlength(b.label))
            d.rectangle((tx, y1 - t - self.px(1), tx + tw, y1 - self.px(1)), fill=c)
        elif style == ButtonStyle.PILL:
            d.rounded_rectangle(b.rect, radius=(y1 - y0) // 2, outline=c, width=t)
        elif style == ButtonStyle.BOX:
            d.rectangle(b.rect, outline=c, width=t)
        elif style == ButtonStyle.ARROW:
            cy = (y0 + y1) // 2
            ax = x0 + self.px(6)
            s = self.px(9)
            d.polygon([(ax, cy - s), (ax + round(s * 1.5), cy), (ax, cy + s)], fill=c)

    # ---- tiles (episodes / scenes)

    def _tile_grid(self, layer: Image.Image, btns: List[Button], region: Rect, per_page: int, thumbs: List[Optional[str]],
                   top_lines: List[str], bottom_lines: List[str]):
        x0, y0, x1, y1 = region
        cols = 2 if per_page <= 4 else (3 if per_page <= 6 else 4)
        rows = math.ceil(per_page / cols)
        gap_x, gap_y = self.px(18), self.px(14)
        cap_h = self.px(40)
        tile_w = (x1 - x0 - gap_x * (cols - 1)) // cols
        thumb_h = round(tile_w * 9 / 16)
        avail_h = (y1 - y0 - gap_y * (rows - 1)) // rows
        if thumb_h + cap_h > avail_h:
            thumb_h = avail_h - cap_h
            tile_w = round(thumb_h * 16 / 9)
        grid_w = tile_w * cols + gap_x * (cols - 1)
        gx = x0 + (x1 - x0 - grid_w) // 2
        small = self.body_font(12)
        name_font = fonts.load(self.spec.buttons.font, self.px(15))
        for i, b in enumerate(btns):
            r, c = divmod(i, cols)
            tx = gx + c * (tile_w + gap_x)
            ty = y0 + r * (thumb_h + cap_h + gap_y)
            tile = (tx, ty, tx + tile_w, ty + thumb_h)
            img = _open(thumbs[i])
            if img is not None:
                self._paste_image(layer, img, tile, radius=self.px(4))
            else:
                d = ImageDraw.Draw(layer)
                d.rounded_rectangle(tile, radius=self.px(4), fill=(30, 34, 44, 230))
                nf = fonts.load(self.spec.text.font, self.px(30))
                num = top_lines[i].split()[-1]
                d.text(((tile[0] + tile[2]) // 2, (tile[1] + tile[3]) // 2), num, font=nf, fill=(200, 205, 212, 255), anchor="mm")
            self._text(layer, (tx, ty + thumb_h + self.px(6)), _fit_text(small, top_lines[i], tile_w), small, "#C9CDD4", True)
            self._text(layer, (tx, ty + thumb_h + self.px(21)), _fit_text(name_font, bottom_lines[i], tile_w), name_font,
                       self.spec.buttons.color, True)
            b.tile = tile
            b.rect = (tile[0] - self.px(6), tile[1] - self.px(6), tile[2] + self.px(6), tile[3] + self.px(6))

    def _header(self, layer: Image.Image, heading: str, page_no: int, page_count: int) -> int:
        """Small show title + page heading at the top of an inner page. Returns bottom y."""
        x0, y0, x1, _ = self.safe
        title, sub = self._title_lines()
        tf = fonts.load(self.spec.text.font, self.px(30))
        line = title if not sub else f"{title}"
        self._text(layer, (x0, y0), _fit_text(tf, line, x1 - x0), tf, self.spec.text.color, self.spec.text.shadow)
        hf = self.body_font(15)
        h = heading + (f"  ·  page {page_no} of {page_count}" if page_count > 1 else "")
        if sub:
            h = f"{sub}  ·  {h}"
        self._text(layer, (x0, y0 + self.px(38)), h, hf, "#C9CDD4", self.spec.text.shadow)
        return y0 + self.px(66)

    def _nav_buttons(self, plan: PagePlan, kind: str) -> List[Button]:
        out = []
        f = self.button_font(compact=True)
        is_grid_main = plan.id == "main"
        if is_grid_main:
            out.append(Button("play_all", self.label("play_all"), Action("play_all"), font=f, compact=True))
        else:
            out.append(Button("main", self.label("main"), Action("page", "main"), font=f, compact=True))
        prefix = self._episode_page_id if kind == "episodes" else (lambda n: f"scenes-{n}")
        if plan.page_no > 1:
            out.append(Button("prev", self.label("prev"), Action("page", prefix(plan.page_no - 1)), font=f, compact=True))
        if plan.page_no < plan.page_count:
            out.append(Button("next", self.label("next"), Action("page", prefix(plan.page_no + 1)), font=f, compact=True))
        if is_grid_main and self.has_setup:
            out.append(Button("setup", self.label("setup"), Action("page", "setup"), font=f, compact=True))
        return out

    # ---- pages

    def _main_buttons(self) -> List[Button]:
        c, f = self.content, self.button_font()
        btns = []
        if c.is_series:
            btns.append(Button("play_all", self.label("play_all"), Action("play_all"), font=f))
            if any(p.kind == "episodes" for p in self.plans):
                btns.append(Button("episodes", self.label("episodes"), Action("page", "episodes-1"), font=f))
        else:
            btns.append(Button("play", self.label("play"), Action("play", 0), font=f))
            if any(p.kind == "scenes" for p in self.plans):
                btns.append(Button("scenes", self.label("scenes"), Action("page", "scenes-1"), font=f))
        if self.has_setup:
            btns.append(Button("setup", self.label("setup"), Action("page", "setup"), font=f))
        if self.movie_page:
            btns.append(Button("all", self.label("all_movies"), Action("page", "__all__"), font=f))
        return btns

    def _layout_main(self, layer: Image.Image) -> List[Button]:
        spec, t = self.spec, self.spec.template
        x0, y0, x1, y1 = self.safe
        btns = self._main_buttons()
        bopt = spec.buttons
        pos = spec.text.position
        title_align = {TitlePosition.TOP_LEFT: Align.LEFT, TitlePosition.BOTTOM_LEFT: Align.LEFT}.get(pos, Align.CENTER)

        if t == Template.CLASSIC:
            layer.alpha_composite(self._gradient("left", 200, 0.7))
        elif t in (Template.CINEMATIC, Template.KIDS, Template.DOUBLE_FEATURE):
            layer.alpha_composite(self._gradient("bottom", 190, 0.45))
        elif t == Template.RETRO:
            self._retro_grid(layer)

        text_region = (x0, y0, x1, y1)
        if t == Template.POSTER_WALL:
            poster = _open(self.content.poster) or _open(self.content.backdrop)
            pw = round((y1 - y0) * 2 / 3)
            if poster is not None:
                self._paste_image(layer, poster, (x0, y0, x0 + pw, y1), radius=self.px(6))
            text_region = (x0 + pw + self.px(34), y0, x1, y1)
            title_align = Align.LEFT

        anchor = {TitlePosition.BOTTOM_LEFT: "bottom", TitlePosition.CENTER: "center"}.get(pos, "top")
        if pos == TitlePosition.CENTER:
            tr = (text_region[0], text_region[1], text_region[2], text_region[1] + round((y1 - y0) * 0.62))
        else:
            tr = text_region
        used = self._draw_title_block(layer, tr, title_align, anchor)

        # where the buttons go: the space the title block didn't use
        gap = self.px(26)
        if anchor == "bottom":
            breg = (text_region[0], text_region[1], text_region[2], used[1] - gap)
            b_anchor = "center"
        else:
            breg = (text_region[0], used[3] + gap, text_region[2], text_region[3])
            b_anchor = "bottom" if t in (Template.CLASSIC, Template.CINEMATIC, Template.KIDS, Template.SCRAPBOOK,
                                         Template.DOUBLE_FEATURE) else "top"
            if t == Template.RETRO:
                b_anchor = "center"
        area = self._place_label_buttons(btns, breg, bopt.layout, bopt.align, anchor=b_anchor)
        if t == Template.SCRAPBOOK and anchor != "bottom":
            self._photos(layer, used[3] + self.px(14), area[1] - self.px(18))
        for i, b in enumerate(btns):
            self._draw_label_button(layer, b, i)
        return btns

    def _layout_episodes(self, layer: Image.Image, plan: PagePlan) -> List[Button]:
        c, p = self.content, self.spec.pages
        layer.alpha_composite(Image.new("RGBA", layer.size, (0, 0, 0, 70)))
        top = self._header(layer, self.label("episodes"), plan.page_no, plan.page_count)
        nav = self._nav_buttons(plan, "episodes")
        x0, _, x1, y1 = self.safe
        nav_area = self._place_label_buttons(nav, (x0, top, x1, y1), ButtonLayout.HORIZONTAL,
                                             self.spec.buttons.align if self.spec.buttons.align != Align.RIGHT else Align.LEFT,
                                             anchor="bottom", gap=self.px(18))
        region = (x0, top + self.px(10), x1, nav_area[1] - self.px(16))
        titles = [c.titles[i] for i in plan.items]
        tiles = [Button(f"ep{i}", c.titles[i].name, Action("play", i), font=self.button_font()) for i in plan.items]
        use_thumbs = p.episode_thumbnails and any(tt.thumb for tt in c.titles)
        if use_thumbs:
            self._tile_grid(layer, tiles, region, p.episodes_per_page, [tt.thumb for tt in titles],
                            [f"Episode {tt.number or i + 1}" for i, tt in zip(plan.items, titles)],
                            [tt.name for tt in titles])
        else:
            for b, tt, i in zip(tiles, titles, plan.items):
                b.label = f"{tt.number or i + 1}.  {tt.name}"
                if self.spec.buttons.uppercase:
                    b.label = b.label.upper()
            half = math.ceil(len(tiles) / 2)
            colw = (x1 - x0) // 2
            self._place_label_buttons(tiles[:half], (x0, region[1], x0 + colw, region[3]), ButtonLayout.VERTICAL, Align.LEFT, "top")
            self._place_label_buttons(tiles[half:], (x0 + colw, region[1], x1, region[3]), ButtonLayout.VERTICAL, Align.LEFT, "top")
            for b in tiles:
                b.label = _fit_text(b.font, b.label, colw - self.px(40))
                self._set_rect(b, b.rect)
            for i, b in enumerate(tiles):
                self._draw_label_button(layer, b, i)
        for i, b in enumerate(nav):
            self._draw_label_button(layer, b, i)
        return tiles + nav

    def _layout_scenes(self, layer: Image.Image, plan: PagePlan) -> List[Button]:
        title = self.content.titles[0]
        layer.alpha_composite(Image.new("RGBA", layer.size, (0, 0, 0, 70)))
        top = self._header(layer, self.label("scenes"), plan.page_no, plan.page_count)
        nav = self._nav_buttons(plan, "scenes")
        x0, _, x1, y1 = self.safe
        nav_area = self._place_label_buttons(nav, (x0, top, x1, y1), ButtonLayout.HORIZONTAL,
                                             self.spec.buttons.align if self.spec.buttons.align != Align.RIGHT else Align.LEFT,
                                             anchor="bottom", gap=self.px(18))
        region = (x0, top + self.px(10), x1, nav_area[1] - self.px(16))
        chs = [title.chapters[i] for i in plan.items]
        tiles = [Button(f"sc{i}", ch.name or f"Scene {i + 1}", Action("scene", i + 1), font=self.button_font())
                 for i, ch in zip(plan.items, chs)]
        self._tile_grid(layer, tiles, region, self.spec.pages.scenes_per_page, [ch.thumb for ch in chs],
                        [f"Scene {i + 1}  ·  {_fmt_time(ch.start)}" for i, ch in zip(plan.items, chs)],
                        [ch.name or f"Chapter {i + 1}" for i, ch in zip(plan.items, chs)])
        for i, b in enumerate(nav):
            self._draw_label_button(layer, b, i)
        return tiles + nav

    def _layout_setup(self, layer: Image.Image, plan: PagePlan) -> List[Button]:
        c = self.content
        layer.alpha_composite(Image.new("RGBA", layer.size, (0, 0, 0, 90)))
        top = self._header(layer, self.label("setup"), 1, 1)
        x0, _, x1, y1 = self.safe
        f = self.button_font()
        hf = self.body_font(13)
        colw = (x1 - x0) // 2
        btns: List[Button] = []
        cols = []
        if len(c.audio_tracks) > 1:
            cols.append(("AUDIO", [Button(f"a{i}", tr.label, Action("audio", i), font=f) for i, tr in enumerate(c.audio_tracks)]))
        if c.subtitle_tracks:
            subs = [Button("s_off", self.label("subs_off"), Action("subtitle", -1), font=f)]
            subs += [Button(f"s{i}", tr.label, Action("subtitle", i), font=f) for i, tr in enumerate(c.subtitle_tracks)]
            cols.append(("SUBTITLES", subs))
        for n, (head, col) in enumerate(cols):
            cx = x0 + n * colw
            self._text(layer, (cx, top + self.px(12)), head, hf, "#C9CDD4", self.spec.text.shadow)
            self._place_label_buttons(col, (cx, top + self.px(36), cx + colw - self.px(20), y1 - self.px(60)),
                                      ButtonLayout.VERTICAL, Align.LEFT, "top")
            btns += col
        nav = [Button("main", self.label("main"), Action("page", "main"), font=self.button_font(compact=True), compact=True)]
        self._place_label_buttons(nav, (x0, top, x1, y1), ButtonLayout.HORIZONTAL, Align.LEFT, anchor="bottom")
        for i, b in enumerate(btns + nav):
            self._draw_label_button(layer, b, i)
        return btns + nav

    # ---- template decorations

    def _photos(self, layer: Image.Image, top: int, bottom: int):
        """Scrapbook: three tilted photos in the band between title and buttons."""
        c = self.content
        srcs = [t.thumb for t in c.titles if t.thumb][:3]
        for ch in (c.titles[0].chapters if c.titles else []):
            if len(srcs) >= 3:
                break
            if ch.thumb:
                srcs.append(ch.thumb)
        srcs += [c.backdrop, c.poster]
        imgs = [im for im in (_open(s) for s in srcs) if im is not None][:3]
        colors = ["#C98B6B", "#7FA7B5", "#B9B26A"]
        W, H = self.DW, self.H
        band = max(self.px(60), bottom - top)
        ph = min(round(W * 0.22 * 3 / 4), round(band * 0.78))
        pw = round(ph * 4 / 3)
        cy = (top + bottom) // 2
        angles = [-6, 3, -2]
        for i in range(3):
            border = self.px(9)
            card = Image.new("RGBA", (pw + 2 * border, ph + 2 * border + self.px(14)), (255, 255, 255, 255))
            if i < len(imgs):
                card.paste(ImageOps.fit(imgs[i].convert("RGB"), (pw, ph), Image.LANCZOS), (border, border))
            else:
                card.paste(Image.new("RGB", (pw, ph), _rgb(colors[i])[:3]), (border, border))
            rot = card.rotate(angles[i], resample=Image.BICUBIC, expand=True)
            cx = round(W * (0.29 + 0.21 * i))
            pos = (cx - rot.width // 2, cy - rot.height // 2)
            sh = Image.new("RGBA", layer.size, (0, 0, 0, 0))
            sh.paste(Image.new("RGBA", rot.size, (0, 0, 0, 90)), (pos[0] + 4, pos[1] + 7), rot.getchannel("A"))
            layer.alpha_composite(sh.filter(ImageFilter.GaussianBlur(5)))
            layer.alpha_composite(rot, pos)

    def _retro_grid(self, layer: Image.Image):
        W, H = self.DW, self.H
        d = ImageDraw.Draw(layer)
        horizon = round(H * 0.62)
        col = (255, 92, 168, 90)
        d.line((0, horizon, W, horizon), fill=(255, 92, 168, 160), width=2)
        for i in range(-12, 13):
            d.line((W // 2 + i * self.px(18), horizon, W // 2 + i * self.px(110), H), fill=col, width=1)
        y, step = horizon, self.px(6)
        while y < H:
            d.line((0, y, W, y), fill=col, width=1)
            step = round(step * 1.35) + 1
            y += step

    def _scanlines(self, img: Image.Image) -> Image.Image:
        lines = Image.new("RGBA", img.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(lines)
        for y in range(0, img.size[1], 2):
            d.line((0, y, img.size[0], y), fill=(0, 0, 0, 45))
        return Image.alpha_composite(img, lines)

    # ---- navigation

    @staticmethod
    def _neighbours(rects: List[Rect]) -> List[Tuple[int, int, int, int]]:
        """For each button, the index of the nearest button up/down/left/right."""
        centers = [((r[0] + r[2]) / 2, (r[1] + r[3]) / 2) for r in rects]
        out = []
        for i, (cx, cy) in enumerate(centers):
            best = {}
            for d in ("up", "down", "left", "right"):
                cand = None
                for j, (ox, oy) in enumerate(centers):
                    if i == j:
                        continue
                    dx, dy = ox - cx, oy - cy
                    if d == "up" and dy >= -2:
                        continue
                    if d == "down" and dy <= 2:
                        continue
                    if d == "left" and dx >= -2:
                        continue
                    if d == "right" and dx <= 2:
                        continue
                    primary, secondary = (abs(dy), abs(dx)) if d in ("up", "down") else (abs(dx), abs(dy))
                    score = primary + secondary * 2.5
                    if cand is None or score < cand[0]:
                        cand = (score, j)
                best[d] = cand[1] if cand else i
            out.append((best["up"], best["down"], best["left"], best["right"]))
        return out

    # ---- public

    def render(self, plan: PagePlan) -> RenderedPage:
        if self.content.features and (plan.kind == "movie" or plan.kind == "scenes"):
            return self._render_movie_page(plan)
        W, H = self.DW, self.H
        overlay = self._shade_layer()
        if plan.kind == "features":
            btns = self._layout_features(overlay, plan)
        elif plan.kind == "main":
            btns = self._layout_main(overlay)
        elif plan.kind == "episodes":
            btns = self._layout_episodes(overlay, plan)
        elif plan.kind == "scenes":
            btns = self._layout_scenes(overlay, plan)
        else:
            btns = self._layout_setup(overlay, plan)
        if self.spec.template == Template.RETRO:
            overlay = self._scanlines(overlay)

        hl = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        sel = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        for b in btns:
            self._draw_highlight(hl, b, self.spec.buttons.highlight_color)
            self._draw_highlight(sel, b, self.spec.buttons.select_color)

        still_sq = Image.alpha_composite(self.background.convert("RGBA"), overlay)
        preview = still_sq.copy()
        if btns:
            one = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            self._draw_highlight(one, btns[0], self.spec.buttons.highlight_color)
            preview.alpha_composite(_threshold(one, self.spec.buttons.highlight_color))

        size = (self.W, self.H)
        sx = self.W / W
        still = still_sq.convert("RGB").resize(size, Image.LANCZOS)
        overlay_s = overlay.resize(size, Image.LANCZOS)
        hl_s = _threshold(hl.resize(size, Image.LANCZOS), self.spec.buttons.highlight_color)
        sel_s = _threshold(sel.resize(size, Image.LANCZOS), self.spec.buttons.select_color)

        rects = []
        for b in btns:
            x0, y0, x1, y1 = b.rect
            rx0 = max(0, int(x0 * sx) & ~1)
            rx1 = min(self.W - 1, math.ceil(x1 * sx) | 1)
            ry0 = max(0, int(y0) & ~1)
            ry1 = min(self.H - 1, math.ceil(y1) | 1)
            rects.append((rx0, ry0, rx1, ry1))
        nb = self._neighbours(rects)
        spu = [
            SpuButton(f"b{i + 1}", *rects[i], *(f"b{n + 1}" for n in nb[i]), action=b.action)
            for i, b in enumerate(btns)
        ]
        return RenderedPage(plan.id, plan.kind, still, overlay_s, hl_s, sel_s, spu, preview.convert("RGB"))

    def render_all(self) -> List[RenderedPage]:
        return [self.render(p) for p in self.plans]
