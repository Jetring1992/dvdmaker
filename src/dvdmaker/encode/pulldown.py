"""Soft 3:2 pulldown for NTSC DVDs.

Movies are 23.976 frames per second; NTSC DVD video is 29.97. Commercial
DVDs store the movie at 23.976 and set two flags on each frame
(``top_field_first`` and ``repeat_first_field``) so the *player* turns every
4 film frames into 5 video frames. Motion stays smooth and no bits are wasted
on duplicated frames.

FFmpeg's MPEG-2 encoder can't write those flags, so we encode at 23.976 and
then patch the elementary stream in place, as the classic DGPulldown tool
does:

* sequence header: frame rate code 1 (23.976) -> 4 (29.97);
* sequence extension: progressive_sequence = 0 (required for field repeats);
* each picture coding extension: progressive_frame = 1 and the TFF/RFF
  pattern (1,1) (0,0) (0,1) (1,0), applied in *display* order.

The pattern yields fields T B T | B T | B T B | T B: 4 frames -> 10 fields.
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Tuple

PATTERN = [(1, 1), (0, 0), (0, 1), (1, 0)]  # (top_field_first, repeat_first_field)

SEQ_HEADER = 0xB3
EXTENSION = 0xB5
GOP = 0xB8
PICTURE = 0x00


def _start_codes(buf: bytes) -> List[Tuple[int, int]]:
    """(offset of the byte after 00 00 01, code) for every start code."""
    out, i, n = [], 0, len(buf)
    find = buf.find
    while True:
        i = find(b"\x00\x00\x01", i)
        if i < 0 or i + 3 >= n:
            return out
        out.append((i + 3, buf[i + 3]))
        i += 3


def apply_pulldown(path: str | Path) -> dict:
    """Patch an MPEG-2 elementary stream (.m2v) encoded at 24000/1001 in place.

    Returns counts, for logging and tests.
    """
    data = bytearray(Path(path).read_bytes())
    codes = _start_codes(data)
    seq_headers = pictures = 0
    gop: List[Tuple[int, int]] = []  # (temporal_reference, picture-coding-extension payload offset)
    display_index = 0
    pending_tr = None

    def flush():
        nonlocal display_index, gop
        for _, ext in sorted(gop, key=lambda g: g[0]):
            tff, rff = PATTERN[display_index % 4]
            b3 = data[ext + 3] & ~(0x80 | 0x02)
            b3 |= (0x80 if tff else 0) | (0x02 if rff else 0) | 0x01  # chroma_420_type = progressive_frame
            data[ext + 3] = b3
            data[ext + 4] |= 0x80  # progressive_frame
            display_index += 1
        gop = []

    for pos, code in codes:
        p = pos + 1  # first payload byte
        if code == SEQ_HEADER:
            frc = data[p + 3] & 0x0F
            if frc not in (1, 4):
                raise ValueError(f"expected a 23.976 fps stream, frame_rate_code={frc}")
            data[p + 3] = (data[p + 3] & 0xF0) | 0x04
            seq_headers += 1
        elif code == GOP:
            flush()
        elif code == PICTURE:
            pending_tr = (data[p] << 2) | (data[p + 1] >> 6)
            pictures += 1
        elif code == EXTENSION:
            ext_id = data[p] >> 4
            if ext_id == 1:  # sequence extension
                data[p + 1] &= ~0x08  # progressive_sequence = 0
            elif ext_id == 8 and pending_tr is not None:  # picture coding extension
                if data[p + 2] & 0x03 != 0x03:
                    raise ValueError("field pictures can't take pulldown flags")
                gop.append((pending_tr, p))
                pending_tr = None
    flush()
    Path(path).write_bytes(bytes(data))
    return {"sequence_headers": seq_headers, "pictures": pictures, "patched": display_index}


def is_film_rate(fps: float) -> bool:
    return abs(fps - 23.976) < 0.02 or abs(fps - 24.0) < 0.02
