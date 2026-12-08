"""Shared data models: disc formats, video standards and the content that goes on a disc."""

from __future__ import annotations

from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, Field


class TVStandard(str, Enum):
    NTSC = "ntsc"
    PAL = "pal"
    AUTO = "auto"  # kept for compatibility with borrowed DVDCompress modules; treated as NTSC


class AspectRatio(str, Enum):
    RATIO_16_9 = "16:9"
    RATIO_4_3 = "4:3"


class DiscType(str, Enum):
    DVD5 = "dvd5"
    DVD9 = "dvd9"
    # Blu-ray values exist only so the borrowed calculator keeps working.
    BD25 = "bd25"
    BD50 = "bd50"
    BD66 = "bd66"
    BD100 = "bd100"
    BD128 = "bd128"


class BitrateBudget(BaseModel):
    """Result of the bitrate calculator (shape kept identical to DVDCompress)."""

    disc_type: DiscType
    target_capacity_mb: float
    used_capacity_mb: float
    capacity_percent: float
    video_bitrate_kbps: int
    audio_bitrate_kbps: int
    mux_overhead_kbps: int
    total_bitrate_kbps: int
    fits_disc: bool
    warnings: List[str] = Field(default_factory=list)
    recommended_disc_type: Optional[DiscType] = None
    recommendation_reason: Optional[str] = None


def frame_size(standard: TVStandard) -> tuple[int, int]:
    """Coded DVD frame size."""
    return (720, 576) if standard == TVStandard.PAL else (720, 480)


def frame_rate(standard: TVStandard) -> str:
    return "25" if standard == TVStandard.PAL else "30000/1001"


class Chapter(BaseModel):
    start: float  # seconds
    name: Optional[str] = None
    thumb: Optional[str] = None  # path to an image


class Track(BaseModel):
    """An audio or subtitle track as shown on a Setup menu."""

    lang: str = "en"
    label: str = "English"


class DiscTitle(BaseModel):
    """One playable title on the disc: a movie or an episode."""

    name: str
    number: Optional[int] = None  # episode number, if any
    duration: float = 0.0  # seconds
    thumb: Optional[str] = None
    chapters: List[Chapter] = Field(default_factory=list)
    source: Optional[str] = None  # source video file
    # a movie's own artwork, for discs with several movies (double features)
    year: Optional[str] = None
    synopsis: Optional[str] = None
    poster: Optional[str] = None
    backdrop: Optional[str] = None
    logo: Optional[str] = None


class DiscContent(BaseModel):
    """Everything the menu engine needs to know about one disc."""

    title: str
    subtitle: Optional[str] = None  # e.g. "Season 2"
    year: Optional[str] = None
    synopsis: Optional[str] = None
    disc_index: int = 1
    disc_count: int = 1
    backdrop: Optional[str] = None
    poster: Optional[str] = None
    logo: Optional[str] = None  # transparent "clear logo" art from the media server
    theme_song: Optional[str] = None
    titles: List[DiscTitle] = Field(default_factory=list)
    audio_tracks: List[Track] = Field(default_factory=list)
    subtitle_tracks: List[Track] = Field(default_factory=list)
    features: bool = False  # several movies, each with its own menu (double/triple feature)

    @property
    def is_series(self) -> bool:
        return len(self.titles) > 1 and not self.features
