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
    NVIDIA_QSV = "nvidia_qsv"  # both GPUs: NVIDIA decodes/tone-maps/scales, Intel encodes MPEG-2


@dataclass
class Hardware:
    encoders: List[Encoder] = field(default_factory=lambda: [Encoder.CPU])
    intel_device: str | None = None
    nvidia_name: str | None = None
    notes: List[str] = field(default_factory=list)

    @property
    def best(self) -> Encoder:
        for e in (Encoder.QSV, Encoder.NVIDIA_QSV, Encoder.NVIDIA):
            if e in self.encoders:
                return e
        return Encoder.CPU


def _run(cmd: List[str], timeout: int = 10) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.stdout + r.stderr
    except Exception:
        return ""


def _succeeds(cmd: List[str], timeout: int = 30) -> bool:
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout).returncode == 0
    except Exception:
        return False


def _ffmpeg_has(name: str) -> bool:
    return re.search(rf"\b{name}\b", _run(["ffmpeg", "-hide_banner", "-encoders"])) is not None


def _qsv_mpeg2_works(dev: str) -> bool:
    """The real test: encode a few frames of MPEG-2 on this GPU."""
    return _succeeds(["ffmpeg", "-hide_banner", "-v", "error", "-init_hw_device", f"qsv=hw:{dev}",
                      "-filter_hw_device", "hw", "-f", "lavfi", "-i", "testsrc2=s=720x480:d=0.2",
                      "-vf", "format=nv12,hwupload=extra_hw_frames=16", "-c:v", "mpeg2_qsv", "-f", "null", "-"])


def _cuda_works() -> bool:
    return _succeeds(["ffmpeg", "-hide_banner", "-v", "error", "-init_hw_device", "cuda=gpu",
                      "-f", "lavfi", "-i", "nullsrc=d=0.1", "-f", "null", "-"])


@lru_cache(maxsize=1)
def detect() -> Hardware:
    hw = Hardware()
    # Intel: try an actual MPEG-2 encode on each render node
    nodes = sorted(p for p in os.listdir("/dev/dri") if p.startswith("renderD")) if os.path.isdir("/dev/dri") else []
    for node in nodes:
        dev = f"/dev/dri/{node}"
        if _ffmpeg_has("mpeg2_qsv") and _qsv_mpeg2_works(dev):
            hw.encoders.insert(0, Encoder.QSV)
            hw.intel_device = dev
            hw.notes.append(f"Intel Quick Sync can encode MPEG-2 on {dev}: the whole DVD encode runs on the GPU.")
            break
    if nodes and Encoder.QSV not in hw.encoders:
        hw.notes.append(f"A GPU is present ({', '.join(nodes)}) but can't encode MPEG-2. That's expected for AMD, "
                        "Intel Arc and Core Ultra (Meteor Lake or newer); encoding runs on the CPU.")
    # NVIDIA
    if shutil.which("nvidia-smi"):
        name = _run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"]).strip().splitlines()
        if name and "failed" not in name[0].lower() and "not found" not in name[0].lower():
            if _cuda_works():
                hw.nvidia_name = name[0]
                idx = 1 if Encoder.QSV in hw.encoders else 0
                hw.encoders.insert(idx, Encoder.NVIDIA)
                hw.notes.append(f"{name[0]}: decoding, HDR tone-mapping and resizing on the GPU. "
                                "NVIDIA cards can't encode MPEG-2, so that step runs on the CPU.")
            else:
                hw.notes.append(f"{name[0]} is visible but FFmpeg can't use it. Set "
                                "NVIDIA_DRIVER_CAPABILITIES=all on the container.")
    # Both GPUs: try the real hand-off (CUDA resize -> system memory -> Intel MPEG-2 encode)
    if Encoder.QSV in hw.encoders and Encoder.NVIDIA in hw.encoders and _succeeds(
            ["ffmpeg", "-hide_banner", "-v", "error", "-init_hw_device", "cuda=cu", "-filter_hw_device", "cu",
             "-f", "lavfi", "-i", "testsrc2=s=1280x720:d=0.2",
             "-vf", "format=nv12,hwupload,scale_cuda=w=720:h=480,hwdownload,format=nv12",
             "-c:v", "mpeg2_qsv", "-f", "null", "-"]):
        hw.encoders.insert(hw.encoders.index(Encoder.NVIDIA), Encoder.NVIDIA_QSV)
        hw.notes.append("Both GPUs can work together: NVIDIA decodes and resizes, Intel encodes MPEG-2.")
    return hw
