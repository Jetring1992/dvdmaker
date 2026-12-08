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


def _env_standard() -> str:
    v = os.environ.get("VIDEO_FORMAT", "NTSC").strip().lower()
    return v if v in ("ntsc", "pal") else "ntsc"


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
    hidden_libraries: List[str] = Field(default_factory=list)  # "server_id:library_id" left out of the Library page
    # drive & burning
    drive: Optional[str] = None
    burn_speed: int = 4
    dual_layer_slow: bool = True  # dual-layer blanks burn at 2.4x at most: easier on the switch between layers
    verify: bool = True
    eject: bool = True
    booktype_dvdrom: bool = True
    # encoding
    hw_accel: bool = True  # off = always encode on the CPU
    encoder: str = "auto"  # auto | qsv | nvidia_qsv | nvidia | cpu
    max_audio: int = 1
    audio_langs: List[str] = Field(default_factory=lambda: ["eng"])
    subtitle_langs: List[str] = Field(default_factory=lambda: ["eng"])
    max_subtitles: int = 1
    subtitles_on: bool = False  # subtitles showing when the disc starts
    # disc defaults
    standard: str = _env_standard()  # first-run default comes from the template's TV standard
    disc_type: str = "dvd5"
    priority: str = "balanced"
    template_movie: str = "cinematic"
    template_tv: str = "episode_grid"
    template_home: str = "scrapbook"
    on_insert: str = "menu"
    after_title: str = "menu"
    scene_every: int = 5  # minutes between automatic scene marks; 0 = only the file's own chapters
    # automation
    watch_enabled: bool = False
    watch_collection: Optional[str] = "To Burn"
    tag_after_burn: Optional[str] = "Burned to DVD"
    auto_burn: bool = False
    # notifications
    apprise_url: Optional[str] = None
    notify_on: List[str] = Field(default_factory=lambda: ["insert", "done", "failed"])
    # storage
    keep_images_days: int = 7


def templates_file() -> Path:
    return CONFIG_DIR / "templates.json"


def load_templates() -> dict:
    f = templates_file()
    return json.loads(f.read_text()) if f.exists() else {}


def save_templates(t: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    templates_file().write_text(json.dumps(t, indent=2))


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
