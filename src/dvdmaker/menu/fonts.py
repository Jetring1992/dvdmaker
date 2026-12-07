"""Menu fonts. All are open-licensed (SIL OFL / Apache) Google Fonts, downloaded
into the image by scripts/fetch_fonts.sh. Missing fonts fall back to DejaVu."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Dict, Optional

from PIL import ImageFont

FONT_DIR = Path(os.environ.get("DVDMAKER_FONT_DIR", "/usr/share/fonts/dvdmaker"))

# family -> (file, variable-font instance to use for titles/buttons, or None)
FONTS: Dict[str, tuple[str, Optional[str]]] = {
    "Inter": ("Inter[opsz,wght].ttf", "SemiBold"),
    "Oswald": ("Oswald[wght].ttf", "SemiBold"),
    "Bebas Neue": ("BebasNeue-Regular.ttf", None),
    "Playfair Display": ("PlayfairDisplay[wght].ttf", "Bold"),
    "Cinzel": ("Cinzel[wght].ttf", "SemiBold"),
    "Caveat": ("Caveat[wght].ttf", "Bold"),
    "Fredoka": ("Fredoka[wdth,wght].ttf", "SemiBold"),
    "Press Start 2P": ("PressStart2P-Regular.ttf", None),
    "Special Elite": ("SpecialElite-Regular.ttf", None),
}

_FALLBACKS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
]


def available() -> list[str]:
    return [name for name, (f, _) in FONTS.items() if (FONT_DIR / f).exists()]


@lru_cache(maxsize=256)
def load(family: str, size: int) -> ImageFont.FreeTypeFont:
    entry = FONTS.get(family)
    if entry and (FONT_DIR / entry[0]).exists():
        font = ImageFont.truetype(str(FONT_DIR / entry[0]), size)
        if entry[1]:
            try:
                font.set_variation_by_name(entry[1])
            except Exception:  # not a variable font, or no such instance
                pass
        return font
    for path in _FALLBACKS:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)
