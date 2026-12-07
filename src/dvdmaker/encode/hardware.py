"""Find out which encoders this machine can use.

MPEG-2 (the only video codec DVDs allow) can be *encoded* on the GPU only by
Intel Quick Sync on Broadwell (5th gen) through Raptor Lake (14th gen) and
DG1, using the full-feature iHD driver. NVIDIA and AMD GPUs can't encode
MPEG-2, but they can still decode, tone-map and resize, which is the slow
part of making a DVD from a 4K file.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from enum import Enum
from functools import lru_cache
from typing import List


class Encoder(str, Enum):
    QSV = "qsv"        # Intel: decode, tone-map, scale AND MPEG-2 encode on the GPU
    NVIDIA = "nvidia"  # NVIDIA: decode, tone-map, scale on the GPU; MPEG-2 encode on the CPU
    CPU = "cpu"        # everything on the CPU


@dataclass
class Hardware:
    encoders: List[Encoder] = field(default_factory=lambda: [Encoder.CPU])
    intel_device: str | None = None
    nvidia_name: str | None = None
    notes: List[str] = field(default_factory=list)

    @property
    def best(self) -> Encoder:
        for e in (Encoder.QSV, Encoder.NVIDIA):
            if e in self.encoders:
                return e
        return Encoder.CPU


def _run(cmd: List[str], timeout: int = 10) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.stdout + r.stderr
    except Exception:
        return ""


def _ffmpeg_has(name: str) -> bool:
    return re.search(rf"\b{name}\b", _run(["ffmpeg", "-hide_banner", "-encoders"])) is not None


@lru_cache(maxsize=1)
def detect() -> Hardware:
    hw = Hardware()
    # Intel: a render node whose VA-API driver offers MPEG-2 encoding
    for node in sorted(p for p in os.listdir("/dev/dri") if p.startswith("renderD")) if os.path.isdir("/dev/dri") else []:
        dev = f"/dev/dri/{node}"
        info = _run(["vainfo", "--display", "drm", "--device", dev]) if shutil.which("vainfo") else ""
        if "VAProfileMPEG2Main" in info and re.search(r"VAProfileMPEG2Main\s*:\s*VAEntrypointEncSlice", info):
            if _ffmpeg_has("mpeg2_qsv"):
                hw.encoders.insert(0, Encoder.QSV)
                hw.intel_device = dev
                hw.notes.append(f"Intel Quick Sync can encode MPEG-2 on {dev}.")
            break
        if "iHD" in info or "i965" in info:
            hw.notes.append(f"Intel GPU found on {dev}, but its driver can't encode MPEG-2 "
                            "(older/newer generation, or the free iHD driver build).")
    # NVIDIA
    if shutil.which("nvidia-smi"):
        name = _run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"]).strip().splitlines()
        if name and "failed" not in name[0].lower():
            hw.nvidia_name = name[0]
            idx = 1 if Encoder.QSV in hw.encoders else 0
            hw.encoders.insert(idx, Encoder.NVIDIA)
            hw.notes.append(f"{name[0]}: decoding, HDR tone-mapping and resizing on the GPU. "
                            "NVIDIA cards can't encode MPEG-2, so that step runs on the CPU.")
    return hw
