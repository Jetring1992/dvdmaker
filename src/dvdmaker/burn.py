"""Optical drive: find it, check the disc, burn, verify, eject."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from dataclasses import dataclass
from typing import Callable, List, Optional

from pydantic import BaseModel


class Drive(BaseModel):
    device: str           # /dev/sr0
    generic: Optional[str] = None  # /dev/sg1
    vendor: str = ""
    model: str = ""


class MediaInfo(BaseModel):
    present: bool
    blank: bool = False
    kind: str = ""        # e.g. "DVD-R Sequential", "DVD+R Double Layer"
    capacity_bytes: int = 0


def _run(cmd: List[str], timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def drives() -> List[Drive]:
    """Optical drives, from lsscsi when available, else /dev/sr*."""
    out: List[Drive] = []
    try:
        r = _run(["lsscsi", "-g"], 5)
        for line in r.stdout.splitlines():
            if "cd/dvd" not in line:
                continue
            parts = line.split()
            sr = next((p for p in parts if p.startswith("/dev/sr")), None)
            sg = next((p for p in parts if p.startswith("/dev/sg")), None)
            if sr:
                out.append(Drive(device=sr, generic=sg, vendor=parts[2] if len(parts) > 2 else "",
                                 model=" ".join(parts[3:-3]) if len(parts) > 5 else ""))
    except (OSError, subprocess.SubprocessError):
        pass
    if not out:
        out = [Drive(device=f"/dev/{d}") for d in sorted(os.listdir("/dev")) if re.fullmatch(r"sr\d+", d)]
    return out


def media(device: str) -> MediaInfo:
    """What's in the drive, via dvd+rw-mediainfo."""
    try:
        r = _run(["dvd+rw-mediainfo", device], 20)
    except (OSError, subprocess.SubprocessError):
        return MediaInfo(present=False)
    text = r.stdout + r.stderr
    if r.returncode != 0 or "Mounted Media" not in text:
        return MediaInfo(present=False)
    kind = re.search(r"Mounted Media:\s+\w+h,\s+(.+)", text)
    status = re.search(r"Disc status:\s+(\w+)", text)
    cap = re.search(r"Free Blocks:\s+(\d+)\*2KB", text) or re.search(r"Track Size:\s+(\d+)\*2KB", text)
    return MediaInfo(present=True, blank=bool(status and status.group(1) == "blank"),
                     kind=kind.group(1).strip() if kind else "", capacity_bytes=int(cap.group(1)) * 2048 if cap else 0)


def burn_command(device: str, iso: str, speed: int = 4, layer_break: Optional[int] = None) -> List[str]:
    # notray: growisofs normally pops the tray open and shut after burning; slim USB drives
    # can't pull their tray back in, which leaves no disc to read back and check
    cmd = ["growisofs", "-dvd-compat", "-use-the-force-luke=notray"] + ([f"-speed={speed}"] if speed else [])  # 0 = max
    if layer_break:
        cmd.append(f"-use-the-force-luke=break:{layer_break}")
    return cmd + ["-Z", f"{device}={iso}"]


def set_booktype_dvdrom(device: str) -> bool:
    """For DVD+R: tell the drive to label the disc as DVD-ROM, which old players read
    more happily. Not all drives support it; failure is harmless."""
    try:
        return _run(["dvd+rw-booktype", "-dvd-rom", "-media", device], 30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


_PROGRESS = re.compile(r"\(\s*([\d.]+)%\)\s*@([\d.]+)x")


def burn(device: str, iso: str, speed: int = 4, layer_break: Optional[int] = None,
         progress: Optional[Callable[[float, str], None]] = None) -> None:
    proc = subprocess.Popen(burn_command(device, iso, speed, layer_break), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, bufsize=1)
    tail: List[str] = []
    assert proc.stdout is not None
    for line in proc.stdout:
        tail = (tail + [line])[-30:]
        m = _PROGRESS.search(line)
        if m and progress:
            progress(float(m.group(1)) / 100, f"{m.group(2)}x")
    if proc.wait() != 0:
        raise RuntimeError("burn failed:\n" + "".join(tail))


def _sha256_file(path: str, limit: Optional[int] = None, progress=None) -> str:
    h = hashlib.sha256()
    size = limit or os.path.getsize(path)
    done = 0
    with open(path, "rb") as f:
        while done < size:
            chunk = f.read(min(4 << 20, size - done))
            if not chunk:
                break
            h.update(chunk)
            done += len(chunk)
            if progress:
                progress(done / size)
    return h.hexdigest()


def verify(device: str, iso: str, progress: Optional[Callable[[float], None]] = None) -> bool:
    """Read the burned disc back and compare it with the image, byte for byte (via SHA-256)."""
    size = os.path.getsize(iso)
    expected = _sha256_file(iso)
    got = _sha256_file(device, limit=size, progress=progress)
    return got == expected


def disc_readable(device: str) -> bool:
    try:
        with open(device, "rb") as f:
            return len(f.read(2048)) == 2048
    except OSError:
        return False


def wait_for_disc(device: str, seconds: int = 300, waiting: Optional[Callable[[], None]] = None) -> bool:
    """After a burn the drive may reload the disc or leave its tray open. Try to close the
    tray, then wait until the disc can be read again."""
    import time

    try:
        _run(["eject", "-t", device], 30)  # close the tray (no effect on slot or slim drives)
    except (OSError, subprocess.SubprocessError):
        pass
    end = time.time() + seconds
    told = False
    while time.time() < end:
        if disc_readable(device):
            return True
        if waiting and not told and time.time() > end - seconds + 15:
            waiting()
            told = True
        time.sleep(3)
    return False


def eject(device: str) -> None:
    try:
        _run(["eject", device], 30)
    except (OSError, subprocess.SubprocessError):
        pass
