"""Printable disc labels and DVD case covers, made from the same artwork and style as the menu.

Both are PDFs at actual size, for US Letter paper:
- the case cover is the paper insert for a standard DVD case (273 x 183 mm: back, spine, front),
  with crop marks at the corners and fold marks at the spine;
- the disc label sheet has two copies of a 117 mm label with a 41 mm centre hole (the usual size
  of CD/DVD label sheets), drawn with cut lines so it also works on plain paper.

They are kept in the config folder (not in the Media share) and removed with their disc image.
"""

from __future__ import annotations

import shutil
import textwrap
from pathlib import Path
from typing import List, Optional

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

from dvdmaker import config
from dvdmaker.menu import fonts

DPI = 300
LETTER = (int(8.5 * DPI), int(11 * DPI))  # portrait, in pixels


def mm(v: float) -> int:
    return int(round(v / 25.4 * DPI))


COVER_W, COVER_H, SPINE = mm(273), mm(183), mm(14)
PANEL = (COVER_W - SPINE) // 2
LABEL_D, HOLE_D = mm(117), mm(41)


def folder(iso: str | Path) -> Path:
    return config.CONFIG_DIR / "labels" / Path(iso).stem


def files(iso: str | Path) -> dict:
    """What's been made for an image: {'cover': path, 'label': path, ...}, only those that exist."""
    d = folder(iso)
    out = {}
    for k in ("cover", "label"):
        for ext in ("pdf", "jpg"):
            p = d / f"{k}.{ext}"
            if p.exists():
                out[f"{k}_{ext}"] = p
    return out


def remove(iso: str | Path) -> None:
    shutil.rmtree(folder(iso), ignore_errors=True)


# ---------- drawing helpers

def _rgb(h: str, fallback=(20, 23, 28)):
    try:
        h = h.lstrip("#")
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:
        return fallback


def _open(path: Optional[str]) -> Optional[Image.Image]:
    if not path:
        return None
    try:
        img = Image.open(path)
        img.load()
        return img
    except Exception:
        return None


def _cover_fit(img: Image.Image, w: int, h: int, top: float = 0.35) -> Image.Image:
    return ImageOps.fit(img.convert("RGB"), (w, h), Image.LANCZOS, centering=(0.5, top))


def _fit(font_name: str, text: str, max_w: int, start: int, smallest: int = 20):
    size = start
    while size > smallest:
        f = fonts.load(font_name, size)
        if f.getlength(text) <= max_w:
            return f
        size = int(size * 0.92)
    return fonts.load(font_name, smallest)


def _wrap(draw, text: str, font, max_w: int, max_lines: int) -> List[str]:
    words, lines, cur = (text or "").split(), [], ""
    for w in words:
        t = f"{cur} {w}".strip()
        if draw.textlength(t, font=font) <= max_w:
            cur = t
        else:
            if cur:
                lines.append(cur)
            cur = w
        if len(lines) == max_lines:
            break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    if len(lines) == max_lines and " ".join(lines) != " ".join(words):
        last = lines[-1]
        while last and draw.textlength(last + "…", font=font) > max_w:
            last = last[:-1]
        lines[-1] = last.rstrip() + "…"
    return lines


def _shadow_text(img: Image.Image, xy, text: str, font, fill, anchor="la", shadow=True):
    if shadow:
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ImageDraw.Draw(layer).text((xy[0] + 4, xy[1] + 4), text, font=font, fill=(0, 0, 0, 190), anchor=anchor)
        layer = layer.filter(ImageFilter.GaussianBlur(6))
        img.alpha_composite(layer) if img.mode == "RGBA" else img.paste(layer, (0, 0), layer)
    ImageDraw.Draw(img).text(xy, text, font=font, fill=fill, anchor=anchor)


def _clock(sec: float) -> str:
    m = int(round((sec or 0) / 60))
    return f"{m // 60} h {m % 60:02d} min" if m >= 60 else f"{m} min"


class _Style:
    def __init__(self, content, spec, label: Optional[str]):
        self.c = content
        self.title = (spec.text.title_override or content.title or "").strip() if spec else (content.title or "")
        self.subtitle = (spec.text.subtitle_override if spec and spec.text.subtitle_override else content.subtitle) or ""
        self.title_font = spec.text.font if spec else "Oswald"
        self.body_font = spec.buttons.font if spec else "Inter"
        self.text = _rgb(spec.text.color, (255, 255, 255)) if spec else (255, 255, 255)
        self.accent = _rgb(spec.buttons.highlight_color, (245, 165, 36)) if spec else (245, 165, 36)
        self.bg = _rgb(spec.background.color) if spec else (20, 23, 28)
        self.shadow = spec.text.shadow if spec else True
        self.use_logo = spec.text.use_logo if spec else True
        self.label = label
        if content.features and not self.title:
            n = len(content.titles)
            self.title = {2: "Double Feature", 3: "Triple Feature"}.get(n, f"{n}-Movie Feature")
        self.std = str(getattr(getattr(spec, "standard", None), "value", "NTSC")).upper() if spec else "NTSC"
        self.wide = "16" in str(getattr(getattr(spec, "aspect", None), "value", "16:9")) if spec else True
        disc = f"Disc {content.disc_index} of {content.disc_count}" if content.disc_count > 1 else ""
        self.disc = disc
        art = [content.backdrop, content.poster] + [t.backdrop or t.thumb for t in content.titles]
        self.backdrop = next((i for i in map(_open, art) if i), None)
        self.poster = _open(content.poster) or next((i for i in (_open(t.poster) for t in content.titles) if i), None)
        self.logo = _open(content.logo) if self.use_logo else None

    def line2(self) -> str:
        return "  ·  ".join(x for x in (self.subtitle, self.disc) if x)


# ---------- case cover

def _front(st: _Style) -> Image.Image:
    w, h = PANEL, COVER_H
    img = Image.new("RGBA", (w, h), st.bg + (255,))
    c = st.c
    posters = [p for p in (_open(t.poster) for t in c.titles) if p] if c.features else []
    if c.features and len(posters) >= 2:
        if st.backdrop:
            bg = _cover_fit(st.backdrop, w, h).filter(ImageFilter.GaussianBlur(30))
            img.paste(ImageEnhance.Brightness(bg).enhance(0.45), (0, 0))
        n = min(4, len(posters))
        cols = 2
        rows = 1 if n == 2 else 2
        pad = mm(6)
        top = mm(38)
        cw = (w - pad * (cols + 1)) // cols
        ch = int(cw * 1.5)
        if top + rows * ch + (rows + 1) * pad > h - mm(10):
            ch = (h - top - mm(10) - (rows + 1) * pad) // rows
            cw = int(ch / 1.5)
        name_h = mm(9) if rows == 1 else 0  # names under the posters when there's room
        block = rows * ch + (rows - 1) * pad + name_h
        top = top + max(0, (h - top - block) // 2) - pad
        x0 = (w - (cols * cw + (cols - 1) * pad)) // 2
        names = [t for t in c.titles if _open(t.poster)]
        for k, p in enumerate(posters[:n]):
            r, col = divmod(k, cols)
            if n == 3 and r == 1:
                x = (w - cw) // 2
            else:
                x = x0 + col * (cw + pad)
            y = top + pad + r * (ch + pad)
            img.paste(_cover_fit(p, cw, ch, 0.5), (x, y))
            if name_h and k < len(names):
                nm = names[k].name or ""
                f = _fit(st.body_font, nm, cw, mm(4.5))
                _shadow_text(img, (x + cw // 2, y + ch + mm(5)), nm, f, st.text, "mm", st.shadow)
        heading = {2: "DOUBLE FEATURE", 3: "TRIPLE FEATURE"}.get(n, f"{n}-MOVIE FEATURE")
        f = _fit(st.title_font, st.title or heading, w - mm(16), mm(14))
        _shadow_text(img, (w // 2, mm(14)), st.title or heading, f, st.text, "mm", st.shadow)
        if st.title and st.title.upper() != heading.upper():
            _shadow_text(img, (w // 2, mm(27)), heading, fonts.load(st.body_font, mm(5)), st.accent, "mm", st.shadow)
        return img.convert("RGB")
    if st.poster:
        img.paste(_cover_fit(st.poster, w, h, 0.5), (0, 0))
    else:
        if st.backdrop:
            img.paste(ImageEnhance.Brightness(_cover_fit(st.backdrop, w, h)).enhance(0.7), (0, 0))
        if st.logo:
            lg = st.logo.convert("RGBA")
            lg.thumbnail((w - mm(20), mm(45)), Image.LANCZOS)
            img.alpha_composite(lg, ((w - lg.width) // 2, mm(20)))
        else:
            f = _fit(st.title_font, st.title, w - mm(20), mm(16))
            _shadow_text(img, (w // 2, mm(30)), st.title, f, st.text, "mm", st.shadow)
    band = st.line2()
    if band:
        bh = mm(13)
        d = ImageDraw.Draw(img)
        d.rectangle([0, h - bh, w, h], fill=st.bg + (235,))
        d.rectangle([0, h - bh, w, h - bh + mm(0.8)], fill=st.accent + (255,))
        f = _fit(st.body_font, band.upper(), w - mm(12), mm(5.5))
        d.text((w // 2, h - bh // 2 + mm(0.4)), band.upper(), font=f, fill=st.text, anchor="mm")
    return img.convert("RGB")


def _spine(st: _Style) -> Image.Image:
    # drawn sideways, then turned so it reads top to bottom (the usual way for US cases)
    long, short = COVER_H, SPINE
    img = Image.new("RGB", (long, short), st.bg)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, mm(4), short], fill=st.accent)
    text = st.title + (f"   {st.line2()}" if st.line2() else "")
    f = _fit(st.title_font, st.title, long - mm(30), int(short * 0.55))
    x = mm(9)
    d.text((x, short // 2), st.title, font=f, fill=st.text, anchor="lm")
    if st.line2():
        f2 = _fit(st.body_font, st.line2(), long - mm(20) - int(d.textlength(st.title, font=f)), int(short * 0.32))
        d.text((x + d.textlength(st.title, font=f) + mm(5), short // 2), st.line2(), font=f2, fill=st.accent, anchor="lm")
    del text
    return img.rotate(-90, expand=True)


def _back(st: _Style) -> Image.Image:
    w, h = PANEL, COVER_H
    c = st.c
    img = Image.new("RGBA", (w, h), st.bg + (255,))
    art_h = int(h * 0.36)
    if st.backdrop:
        art = _cover_fit(st.backdrop, w, art_h).convert("RGBA")
        fade = Image.linear_gradient("L").resize((w, art_h))  # transparent at the bottom
        fade = ImageOps.invert(fade)
        art.putalpha(fade)
        img.alpha_composite(art, (0, 0))
    d = ImageDraw.Draw(img)
    m = mm(9)
    y = art_h - mm(14)
    f = _fit(st.title_font, st.title, w - 2 * m, mm(11))
    _shadow_text(img, (m, y), st.title, f, st.text, "ls", st.shadow)
    y += mm(3)
    sub = "  ·  ".join(x for x in (st.subtitle, c.year if c.year and c.year not in (st.subtitle or "") else "") if x)
    if sub:
        d.text((m, y), sub, font=fonts.load(st.body_font, mm(4.2)), fill=st.accent, anchor="lt")
        y += mm(7)
    body = fonts.load(st.body_font, mm(3.4))
    if c.synopsis:
        for ln in _wrap(d, c.synopsis, body, w - 2 * m, 6):
            d.text((m, y), ln, font=body, fill=st.text, anchor="lt")
            y += mm(4.8)
        y += mm(3)
    # what's on the disc
    titles = c.titles
    if len(titles) > 1 or c.features:
        d.text((m, y), "ON THIS DISC", font=fonts.load(st.body_font, mm(3.6)), fill=st.accent, anchor="lt")
        y += mm(6)
        foot_top = h - mm(22)
        row = mm(4.6)
        fit_rows = max(1, (foot_top - y) // row)
        cols = 1 if len(titles) <= fit_rows else 2
        per_col = fit_rows
        shown = titles[: per_col * cols]
        colw = (w - 2 * m - (cols - 1) * mm(5)) // cols
        small = fonts.load(st.body_font, mm(3.1))
        for k, t in enumerate(shown):
            cx = m + (k // per_col) * (colw + mm(5))
            cy = y + (k % per_col) * row
            if k == len(shown) - 1 and len(titles) > len(shown):
                d.text((cx, cy), f"…and {len(titles) - len(shown) + 1} more", font=small, fill=st.text, anchor="lt")
                break
            num = f"{t.number}. " if t.number and not c.features else ""
            dur = _clock(t.duration) if t.duration else ""
            name = num + (t.name or "") + (f" ({t.year})" if c.features and t.year else "")
            space = colw - (d.textlength(dur, font=small) + mm(3) if dur else 0)
            while name and d.textlength(name, font=small) > space:
                name = name[:-2] + "…"
            d.text((cx, cy), name, font=small, fill=st.text, anchor="lt")
            if dur:
                d.text((cx + colw, cy), dur, font=small, fill=st.text + (170,), anchor="rt")
    elif titles and titles[0].duration:
        d.text((m, y), f"Running time: {_clock(titles[0].duration)}", font=body, fill=st.text, anchor="lt")
    # the technical strip at the bottom
    d.rectangle([0, h - mm(16), w, h - mm(16) + mm(0.6)], fill=st.accent)
    total = sum(t.duration or 0 for t in titles)
    bits = ["DVD-Video", st.std, "16:9 widescreen" if st.wide else "4:3"]
    if total:
        bits.append(_clock(total))
    if c.audio_tracks:
        bits.append("Audio: " + ", ".join(t.label for t in c.audio_tracks))
    if c.subtitle_tracks:
        bits.append("Subtitles: " + ", ".join(t.label for t in c.subtitle_tracks))
    small = fonts.load(st.body_font, mm(2.7))
    for k, ln in enumerate(_wrap(d, "  ·  ".join(bits), small, w - 2 * m, 2)):
        d.text((m, h - mm(12) + k * mm(3.8)), ln, font=small, fill=st.text, anchor="lt")
    if st.disc:
        d.text((w - m, h - mm(4)), st.disc, font=small, fill=st.accent, anchor="rs")
    return img.convert("RGB")


def _marks(page: Image.Image, x: int, y: int, w: int, h: int, folds=()):
    d = ImageDraw.Draw(page)
    L, gap, k = mm(5), mm(1.5), 3
    for cx in (x, x + w):
        for cy in (y, y + h):
            dy = -1 if cy == y else 1
            dx = -1 if cx == x else 1
            d.line([(cx, cy + dy * gap), (cx, cy + dy * (gap + L))], fill=0, width=k)
            d.line([(cx + dx * gap, cy), (cx + dx * (gap + L), cy)], fill=0, width=k)
    for fx in folds:
        d.line([(fx, y - gap - L), (fx, y - gap)], fill=0, width=k)
        d.line([(fx, y + h + gap), (fx, y + h + gap + L)], fill=0, width=k)


def cover(st: _Style) -> Image.Image:
    page = Image.new("RGB", (LETTER[1], LETTER[0]), "white")  # landscape
    x, y = (page.width - COVER_W) // 2, (page.height - COVER_H) // 2
    page.paste(_back(st), (x, y))
    page.paste(_spine(st), (x + PANEL, y))
    page.paste(_front(st), (x + PANEL + SPINE, y))
    _marks(page, x, y, COVER_W, COVER_H, folds=(x + PANEL, x + PANEL + SPINE))
    return page


# ---------- disc label

def disc_label(st: _Style) -> Image.Image:
    D = LABEL_D
    art = Image.new("RGBA", (D, D), st.bg + (255,))
    src = st.backdrop or st.poster
    if src:
        art.paste(ImageEnhance.Brightness(_cover_fit(src, D, D, 0.4)).enhance(0.72), (0, 0))
    # the title above the hole, the season and disc below it
    top_band = (D - HOLE_D) // 2
    if st.logo:
        lg = st.logo.convert("RGBA")
        lg.thumbnail((int(D * 0.62), int(top_band * 0.55)), Image.LANCZOS)
        art.alpha_composite(lg, ((D - lg.width) // 2, int(top_band * 0.62) - lg.height // 2))
    else:
        f = _fit(st.title_font, st.title, int(D * 0.66), mm(11))
        _shadow_text(art, (D // 2, int(top_band * 0.62)), st.title, f, st.text, "mm", st.shadow)
    lines = [x for x in (st.subtitle, st.disc) if x]
    yb = D - int(top_band * 0.55)
    for k, ln in enumerate(lines):
        f = _fit(st.body_font, ln.upper(), int(D * 0.55), mm(5.2) if k == 0 else mm(4))
        _shadow_text(art, (D // 2, yb + k * mm(7)), ln.upper(), f, st.accent if k == 0 else st.text, "mm", st.shadow)
    mask = Image.new("L", (D, D), 0)
    md = ImageDraw.Draw(mask)
    md.ellipse([0, 0, D - 1, D - 1], fill=255)
    o = (D - HOLE_D) // 2
    md.ellipse([o, o, o + HOLE_D, o + HOLE_D], fill=0)
    page = Image.new("RGB", LETTER, "white")
    for cy in (int(2.75 * DPI), int(8.25 * DPI)):
        x, y = (page.width - D) // 2, cy - D // 2
        page.paste(art.convert("RGB"), (x, y), mask)
        d = ImageDraw.Draw(page)
        d.ellipse([x, y, x + D, y + D], outline=(170, 170, 170), width=2)  # cut lines
        d.ellipse([x + o, y + o, x + o + HOLE_D, y + o + HOLE_D], outline=(170, 170, 170), width=2)
    return page


def make(iso: str | Path, content, spec=None, label: Optional[str] = None) -> dict:
    """Make the case cover and disc label for a disc image. Returns files(iso)."""
    st = _Style(content, spec, label)
    d = folder(iso)
    d.mkdir(parents=True, exist_ok=True)
    for name, page in (("cover", cover(st)), ("label", disc_label(st))):
        page.save(d / f"{name}.pdf", "PDF", resolution=DPI)
        prev = page.copy()
        prev.thumbnail((1100, 1100), Image.LANCZOS)
        prev.save(d / f"{name}.jpg", quality=85)
    return files(iso)
