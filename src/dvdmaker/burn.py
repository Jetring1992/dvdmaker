"""Optical drive: find it, check the disc, burn, verify, eject."""

from __future__ import annotations

import ctypes
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Callable, List, Optional

from pydantic import BaseModel, Field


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
    how: str = ""        # "drive" (block device), "direct" (READ commands) or "sg_dd"
    error: Optional[str] = None  # why the read stopped early, as the drive or tool said it
    bad_sectors: List[int] = Field(default_factory=list)  # unreadable even after retries (skipped)

    def spots(self) -> List[tuple]:
        """The unreadable sectors grouped into spots: (first, last) for each."""
        if not self.bad_sectors:
            return []
        spots, start, prev = [], self.bad_sectors[0], self.bad_sectors[0]
        for s in self.bad_sectors[1:] + [None]:
            if s is not None and s - prev <= 64:  # close together: one spot
                prev = s
                continue
            spots.append((start, prev))
            if s is not None:
                start = prev = s
        return spots

    def bad_summary(self, name=None) -> str:
        """e.g. '1 unreadable spot (64 KB) at 69% of the disc', or with name (sector -> where it is,
        e.g. 'Twice Upon a Christmas, around 1:12:30'): '1 unreadable spot (64 KB): Twice Upon…'"""
        spots = self.spots()
        if not spots:
            return ""
        kb = len(self.bad_sectors) * 2
        size = f"{kb} KB" if kb < 2048 else f"{kb / 1024:.1f} MB"
        head = f"{len(spots)} unreadable spot{'s' if len(spots) > 1 else ''} ({size})"
        pct = lambda a: f"{a * 2048 / max(1, self.size) * 100:.0f}% of the disc"
        named = [name(a) if name else None for a, _ in spots[:5]]
        more = ", …" if len(spots) > 5 else ""
        if any(named):
            return f"{head}: " + "; ".join(n or pct(a) for n, (a, _) in zip(named, spots)) + more
        return f"{head} at " + ", ".join(f"{a * 2048 / max(1, self.size) * 100:.0f}%" for a, _ in spots[:5]) \
            + more + " of the disc"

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


class _SgIoHdr(ctypes.Structure):
    """Linux's sg_io_hdr: one SCSI command sent straight to the drive (the SG_IO ioctl)."""
    _fields_ = [("interface_id", ctypes.c_int), ("dxfer_direction", ctypes.c_int),
                ("cmd_len", ctypes.c_ubyte), ("mx_sb_len", ctypes.c_ubyte), ("iovec_count", ctypes.c_ushort),
                ("dxfer_len", ctypes.c_uint), ("dxferp", ctypes.c_void_p), ("cmdp", ctypes.c_void_p),
                ("sbp", ctypes.c_void_p), ("timeout", ctypes.c_uint), ("flags", ctypes.c_uint),
                ("pack_id", ctypes.c_int), ("usr_ptr", ctypes.c_void_p), ("status", ctypes.c_ubyte),
                ("masked_status", ctypes.c_ubyte), ("msg_status", ctypes.c_ubyte), ("sb_len_wr", ctypes.c_ubyte),
                ("host_status", ctypes.c_ushort), ("driver_status", ctypes.c_ushort), ("resid", ctypes.c_int),
                ("duration", ctypes.c_uint), ("info", ctypes.c_uint)]


SG_IO = 0x2285
_SENSE_KEYS = {1: "recovered error", 2: "drive not ready", 3: "unreadable spot on the disc (medium error)",
               4: "drive hardware error", 5: "the drive refused the read (illegal request)", 6: "disc was changed",
               7: "disc is protected", 0xB: "read was interrupted"}


def read10(lba: int, blocks: int) -> bytes:
    """A SCSI READ(10) command: read `blocks` 2048-byte sectors starting at `lba`."""
    return bytes([0x28, 0]) + lba.to_bytes(4, "big") + bytes([0]) + blocks.to_bytes(2, "big") + bytes([0])


def sense_text(sense: bytes) -> str:
    if len(sense) < 3:
        return "no details from the drive"
    if sense[0] & 0x7F in (0x72, 0x73):  # descriptor format
        key, asc, ascq = sense[1] & 0xF, sense[2], sense[3] if len(sense) > 3 else 0
    else:
        key, asc, ascq = sense[2] & 0xF, sense[12] if len(sense) > 12 else 0, sense[13] if len(sense) > 13 else 0
    return f"{_SENSE_KEYS.get(key, f'sense key {key}')} (ASC {asc:02X}h/{ascq:02X}h)"


class DirectUnsupported(RuntimeError):
    """The device won't take direct read commands at all (not a disc problem)."""


class DirectReader:
    """Reads the disc with READ commands sent straight to the drive (SG_IO), so Linux's idea of
    the disc's size doesn't matter. After a burn with the tray kept shut, Linux still thinks
    the disc is the empty blank and stops a normal read after one block; the drive itself knows better."""

    CHUNK = 32  # sectors per command (64 KB)

    def __init__(self, device: str, size: int, ioctl=None):
        import fcntl

        self.fd = os.open(device, os.O_RDONLY | os.O_NONBLOCK)
        self.size, self.lba, self.buf = size, 0, b""
        self.ioctl = ioctl or fcntl.ioctl
        self.error: Optional[str] = None

    def _command(self, lba: int, n: int) -> bytes:
        cdb = ctypes.create_string_buffer(read10(lba, n), 10)
        data = ctypes.create_string_buffer(n * 2048)
        sense = ctypes.create_string_buffer(32)
        hdr = _SgIoHdr(interface_id=ord("S"), dxfer_direction=-3, cmd_len=10, mx_sb_len=32,  # -3: from the drive
                       dxfer_len=n * 2048, dxferp=ctypes.addressof(data), cmdp=ctypes.addressof(cdb),
                       sbp=ctypes.addressof(sense), timeout=60_000)
        try:
            self.ioctl(self.fd, SG_IO, hdr)
        except OSError as e:  # the command never reached the drive
            raise DirectUnsupported(e.strerror or str(e)) from e
        if hdr.status or hdr.host_status or (hdr.driver_status & 0xF):
            raise OSError(f"the drive reported {sense_text(sense.raw[:hdr.sb_len_wr])} at sector {lba}")
        return data.raw[: n * 2048 - max(0, hdr.resid)]

    def read_robust(self, lba: int, n: int, tries: int = 3) -> tuple:
        """Read n sectors, trying again on errors; if a piece still fails, go sector by sector so
        only the truly unreadable ones are skipped. Returns (data with zeros for bad sectors,
        bad sector numbers, last error)."""
        err = None
        for _ in range(tries):
            try:
                got = self._command(lba, n)
                if len(got) == n * 2048:
                    return got, [], None
            except OSError as e:
                err = str(e)
        data, bad = bytearray(n * 2048), []
        for i in range(n):
            for _ in range(2):
                try:
                    one = self._command(lba + i, 1)
                    if len(one) == 2048:
                        data[i * 2048:(i + 1) * 2048] = one
                        break
                except OSError as e:
                    err = str(e)
            else:
                bad.append(lba + i)
        return bytes(data), bad, err

    def read(self, n: int) -> bytes:
        total = (self.size + 2047) // 2048
        while len(self.buf) < n and self.lba < total:
            k = min(self.CHUNK, total - self.lba)
            try:
                got = self._command(self.lba, k)
            except OSError as e:
                self.error = str(e)
                break
            if not got:
                break
            self.buf += got
            self.lba += len(got) // 2048
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def close(self):
        os.close(self.fd)


def _check_direct(r: "DirectReader", iso: str, size: int, progress=None,
                  error_budget: float = 900.0, max_bad: int = 8192) -> Check:
    """Compare the whole disc with the image through direct reads. A spot that won't read even
    after retries is skipped and noted, and the check carries on to the end."""
    import time

    total = (size + 2047) // 2048
    bad: List[int] = []
    lba, spent, last_err = 0, 0.0, None
    with open(iso, "rb") as img:
        while lba < total:
            n = min(DirectReader.CHUNK, total - lba)
            want = img.read(n * 2048)
            t0 = time.monotonic()
            data, missing, err = r.read_robust(lba, n)
            if missing:
                spent += time.monotonic() - t0
                last_err = err
                bad += missing
            skip = set(missing)
            for i in range(n):
                if lba + i in skip:
                    continue
                a, b = data[i * 2048:(i + 1) * 2048], want[i * 2048:(i + 1) * 2048]
                if a[:len(b)] != b:
                    k = next(j for j in range(len(b)) if a[j] != b[j])
                    return Check(ok=False, read=(lba + i) * 2048 + k, size=size, differ_at=(lba + i) * 2048 + k,
                                 bad_sectors=bad)
            lba += n
            if progress:
                progress(min(1.0, lba * 2048 / size))
            if spent > error_budget or len(bad) > max_bad:
                return Check(ok=False, read=lba * 2048, size=size, bad_sectors=bad,
                             error=f"stopped after {len(bad)} unreadable sectors ({last_err})")
    return Check(ok=not bad, read=size, size=size, bad_sectors=bad, error=last_err if bad else None)


def _describe(c: "Check") -> str:
    return ("matches" if c.ok else f"differs at byte {c.differ_at}" if c.differ_at is not None
            else "stopped early" + (f": {c.error}" if c.error else ""))


def verify(device: str, iso: str, progress: Optional[Callable[[float], None]] = None,
           generic: Optional[str] = None) -> Check:
    """Read the burned disc back and compare it with the image, byte for byte, before it's ejected.

    1. The normal way, through /dev/sr0, after flushing Linux's cached view of the disc.
    2. If Linux cuts that short (it can still think the disc is the empty blank, since the tray
       wasn't reloaded), READ commands sent straight to the drive, which don't depend on that.
    3. Last, sg_dd through the drive's SCSI generic device, with its error message kept."""
    from dvdmaker.logs import log

    size = os.path.getsize(iso)
    log.info("Checking the disc before ejecting it: reading %s bytes back from %s", size, device)
    _flush(device)
    tries: List[Check] = []
    try:
        with open(device, "rb", buffering=0) as f:
            c = _compare(f, iso, size, progress)
    except OSError as e:
        c = Check(ok=False, size=size, error=e.strerror or str(e))
    c.how = "drive"
    log.info("Read back through %s: %s bytes, %s", device, c.read, _describe(c))
    tries.append(c)

    if not (c.ok or c.differ_at is not None):
        log.info("Reading straight from the drive with direct read commands")
        try:
            r = DirectReader(device, size)
            try:
                c = _check_direct(r, iso, size, progress)
            finally:
                r.close()
        except DirectUnsupported as e:
            c = Check(ok=False, size=size, error=f"the drive won't take direct read commands here: {e}")
        except OSError as e:
            c = Check(ok=False, size=size, error=f"couldn't send read commands: {e.strerror or e}")
        c.how = "direct"
        (log.info if c.ok or c.differ_at is not None else log.warning)(
            "Direct read: %s bytes, %s%s", c.read, _describe(c),
            f"; {c.bad_summary()}, skipped after retries ({c.bad_sectors[:10]}{'…' if len(c.bad_sectors) > 10 else ''})"
            if c.bad_sectors else "")
        tries.append(c)

    if c.read == 0 and not c.bad_sectors and generic and os.path.exists(generic):  # direct reads didn't work at all
        log.info("Reading again with sg_dd through %s", generic)
        err = tempfile.TemporaryFile()
        # bpt=32: 64 KB per read; USB drives refuse sg_dd's default 256 KB ("Invalid argument")
        proc = subprocess.Popen(["sg_dd", f"if={generic}", "bs=2048", "bpt=32", f"count={size // 2048}", "of=-"],
                                stdout=subprocess.PIPE, stderr=err)
        try:
            c = _compare(proc.stdout, iso, size, progress)
        finally:
            proc.kill()
            proc.wait()
        err.seek(0)
        msg = err.read().decode("utf-8", "replace").strip()
        if not (c.ok or c.differ_at is not None):
            c.error = msg.splitlines()[-1] if msg else f"sg_dd exit {proc.returncode}"
        c.how = "sg_dd"
        (log.info if c.ok or c.differ_at is not None else log.warning)(
            "sg_dd read: %s bytes, %s%s", c.read, _describe(c), f"\n{msg[-1500:]}" if msg and not c.ok else "")
        tries.append(c)

    return max(tries, key=lambda t: (t.ok, t.differ_at is not None, t.read, -len(t.bad_sectors)))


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
