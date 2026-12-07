"""Split a movie or a season across discs.

Episodes stay whole and in order. The planner picks the smallest number of
discs that keeps every disc's video bitrate at or above the chosen quality
floor, then balances the episodes so the discs come out roughly equal.
"""

from __future__ import annotations

from enum import Enum
from typing import List

from pydantic import BaseModel

from dvdmaker.models import DiscType

USABLE_MBIT = {DiscType.DVD5: 4300 * 8 * 0.96, DiscType.DVD9: 7850 * 8 * 0.96}
MAX_VIDEO_KBPS = 8000


class Priority(str, Enum):
    BEST = "best"          # ~4.5 Mbps floor
    BALANCED = "balanced"  # ~3.0 Mbps floor
    FEWER = "fewer"        # ~2.0 Mbps floor


FLOOR_KBPS = {Priority.BEST: 4500, Priority.BALANCED: 3000, Priority.FEWER: 2000}


class PlannedDisc(BaseModel):
    titles: List[int]
    minutes: float
    video_kbps: int
    quality: str


class DiscPlan(BaseModel):
    disc_type: DiscType
    discs: List[PlannedDisc]


def video_kbps(seconds: float, disc: DiscType, audio_kbps: int) -> int:
    if seconds <= 0:
        return MAX_VIDEO_KBPS
    total = USABLE_MBIT[disc] * 1000 / seconds
    return int(min(MAX_VIDEO_KBPS, total - audio_kbps - 60))


def quality_label(kbps: int) -> str:
    if kbps >= 5000:
        return "Excellent"
    if kbps >= 3500:
        return "Great"
    if kbps >= 2500:
        return "Good"
    return "Fair"


def _split(durations: List[float], parts: int) -> List[List[int]]:
    """Contiguous split into `parts` groups minimising the longest group."""
    n = len(durations)
    lo, hi = max(durations), sum(durations)

    def groups_for(limit):
        out, cur, acc = [], [], 0.0
        for i, d in enumerate(durations):
            if cur and acc + d > limit:
                out.append(cur)
                cur, acc = [], 0.0
            cur.append(i)
            acc += d
        out.append(cur)
        return out

    for _ in range(60):
        mid = (lo + hi) / 2
        if len(groups_for(mid)) <= parts:
            hi = mid
        else:
            lo = mid
    return groups_for(hi) if n else []


def plan(durations_s: List[float], disc: DiscType = DiscType.DVD5, priority: Priority = Priority.BALANCED,
         audio_kbps: int = 448) -> DiscPlan:
    floor = FLOOR_KBPS[priority]
    for parts in range(1, max(1, len(durations_s)) + 1):
        groups = _split(durations_s, parts)
        rates = [video_kbps(sum(durations_s[i] for i in g), disc, audio_kbps) for g in groups]
        if min(rates) >= floor or parts == len(durations_s):
            break
    discs = [
        PlannedDisc(titles=g, minutes=round(sum(durations_s[i] for i in g) / 60, 1), video_kbps=r,
                    quality=quality_label(r))
        for g, r in zip(groups, rates)
    ]
    # A single long movie can't be split; it lands below the floor and the UI offers DVD-9.
    return DiscPlan(disc_type=disc, discs=discs)
