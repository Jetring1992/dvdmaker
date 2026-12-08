"""Optical drive: find it, check the disc, burn, verify, eject."""

from __future__ import annotations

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

    @property
    def dual_layer(self) -> bool:
        k = self.kind.upper()
        return "DOUBLE LAYER" in k or "DUAL LAYER" in k or " DL" in f" {k}" or self.capacity_bytes > 5_000_000_000

    def model_dump(self, **kw):  # include dual_layer for the web page
        d = super().model_dump(**kw)
        d["dual_layer"] = self.dual_layer
        return d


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


SINGLE_LAYER_BYTES = 4_700_000_000
DL_SPEED = 2.4


def fit_problem(iso_bytes: int, media: MediaInfo) -> Optional[str]:
    """Why this image and this blank don't go together, or None."""
    if media.capacity_bytes and iso_bytes > media.capacity_bytes:
        return (f"The disc image is {iso_bytes / 1e9:.1f} GB but the blank holds {media.capacity_bytes / 1e9:.1f} GB. "
                "Use a dual-layer (8.5 GB) blank, or build it as DVD-5.")
    return None


def wastes_dual_layer(iso_bytes: int, media: MediaInfo) -> bool:
    return media.dual_layer and iso_bytes <= SINGLE_LAYER_BYTES


def burn_command(device: str, iso: str, speed: float = 4, layer_break: Optional[int] = None) -> List[str]:
    # notray: growisofs normally pops the tray open and shut after burning; slim USB drives
    # can't pull their tray back in, which leaves no disc to read back and check
    cmd = ["growisofs", "-dvd-compat", "-use-the-force-luke=notray"] + ([f"-speed={speed:g}"] if speed else [])  # 0 = max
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


def burn(device: str, iso: str, speed: float = 4, layer_break: Optional[int] = None,
         progress: Optional[Callable[[float, str], None]] = None) -> None:
    from dvdmaker.logs import log

    cmd = burn_command(device, iso, speed, layer_break)
    log.info("Burning: %s", " ".join(cmd))
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, bufsize=1)
    tail: List[str] = []
    assert proc.stdout is not None
    for line in proc.stdout:
        tail = (tail + [line])[-30:]
        m = _PROGRESS.search(line)
        if m and progress:
            progress(float(m.group(1)) / 100, f"{m.group(2)}x")
        elif line.strip():
            text = line.strip()
            if text.startswith(":-("):
                log.error("growisofs: %s", text)
            elif text.startswith(":-?") or "stuck" in text.lower():
                log.warning("growisofs: %s", text)
            else:
                log.info("growisofs: %s", text)
    if proc.wait() != 0:
        log.error("Burn failed (growisofs exit %s)", proc.returncode)
        raise RuntimeError("burn failed:\n" + "".join(tail))
    log.info("Burn finished")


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


class Check(BaseModel):
    ok: bool
    read: int = 0        # bytes read back from the disc
    size: int = 0        # bytes in the image
    differ_at: Optional[int] = None  # first byte that doesn't match, if any
    how: str = ""        # "drive" (block device) or "direct" (SCSI generic)

    @property
    def complete(self) -> bool:
        return self.read >= self.size


def _compare(stream, iso: str, size: int, progress=None) -> Check:
    """Compare what the drive returns with the image, chunk by chunk."""
    done = 0
    with open(iso, "rb") as img:
        while done < size:
            want = img.read(min(4 << 20, size - done))
            got = b""
            while len(got) < len(want):
                part = stream.read(len(want) - len(got))
                if not part:
                    break
                got += part
            if got != want[:len(got)]:
                i = next(k for k in range(len(got)) if got[k] != want[k])
                return Check(ok=False, read=done + len(got), size=size, differ_at=done + i)
            done += len(got)
            if progress:
                progress(done / size)
            if len(got) < len(want):  # the drive stopped returning data
                return Check(ok=False, read=done, size=size)
    return Check(ok=True, read=done, size=size)


def _flush(device: str) -> None:
    """Drop anything the kernel cached from before the burn (the blank disc's size, old blocks)."""
    try:
        _run(["blockdev", "--flushbufs", device], 30)
        _run(["blockdev", "--rereadpt", device], 30)
    except (OSError, subprocess.SubprocessError):
        pass


def verify(device: str, iso: str, progress: Optional[Callable[[float], None]] = None,
           generic: Optional[str] = None) -> Check:
    """Read the burned disc back and compare it with the image, byte for byte.

    Reads through the normal drive first. Linux can keep the blank disc's size after a burn
    (no tray reload), which cuts the read short; then it reads straight from the drive
    through its SCSI generic device (/dev/sg*), which doesn't depend on that."""
    from dvdmaker.logs import log

    size = os.path.getsize(iso)
    log.info("Checking the disc: reading %s bytes back from %s", size, device)
    _flush(device)
    with open(device, "rb", buffering=0) as f:
        first = _compare(f, iso, size, progress)
    first.how = "drive"
    log.info("Read back through %s: %s bytes, %s", device, first.read,
             "matches" if first.ok else f"differs at byte {first.differ_at}" if first.differ_at is not None
             else "stopped early")
    if first.ok or first.differ_at is not None or not generic or not os.path.exists(generic):
        return first
    log.info("Reading again straight from the drive through %s", generic)
    proc = subprocess.Popen(["sg_dd", f"if={generic}", "bs=2048", f"count={size // 2048}", "of=-"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        second = _compare(proc.stdout, iso, size, progress)
    finally:
        proc.kill()
        proc.wait()
    second.how = "direct"
    log.info("Read back through %s: %s bytes, %s", generic, second.read,
             "matches" if second.ok else f"differs at byte {second.differ_at}" if second.differ_at is not None
             else "stopped early")
    return second if second.read >= first.read else first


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

    from dvdmaker.logs import log

    log.info("Waiting for the disc to be readable again")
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
    from dvdmaker.logs import log

    log.info("Ejecting %s", device)
    try:
        _run(["eject", device], 30)
    except (OSError, subprocess.SubprocessError):
        pass
