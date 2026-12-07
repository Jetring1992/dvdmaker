"""Settings, stored as JSON in /config so they survive container updates."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import List, Optional

from pydantic import BaseModel, Field

from dvdmaker.media.base import PathMapping

CONFIG_DIR = Path(os.environ.get("DVDMAKER_CONFIG", "/config"))
WORK_DIR = Path(os.environ.get("DVDMAKER_WORK", "/work"))
OUTPUT_DIR = Path(os.environ.get("DVDMAKER_OUTPUT", "/output"))


class ServerConfig(BaseModel):
    id: str
    kind: str  # jellyfin | emby | plex
    name: str
    url: str
    token: str
    user_id: Optional[str] = None


class Settings(BaseModel):
    servers: List[ServerConfig] = Field(default_factory=list)
    path_mappings: List[PathMapping] = Field(default_factory=list)
    drive: Optional[str] = None
    burn_speed: int = 4
    verify: bool = True
    eject: bool = True
    encoder: str = "auto"  # auto | qsv | nvidia | cpu
    standard: str = "ntsc"
    watch_collection: Optional[str] = "To Burn"
    tag_after_burn: Optional[str] = "Burned to DVD"
    apprise_url: Optional[str] = None
    keep_images_days: int = 7


def load() -> Settings:
    f = CONFIG_DIR / "settings.json"
    if f.exists():
        return Settings.model_validate_json(f.read_text())
    return Settings()


def save(s: Settings) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_DIR / "settings.json.tmp"
    tmp.write_text(s.model_dump_json(indent=2))
    tmp.replace(CONFIG_DIR / "settings.json")
