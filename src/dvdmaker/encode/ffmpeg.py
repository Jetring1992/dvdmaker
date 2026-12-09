"""FFmpeg command lines for turning a library file into DVD video.

One pass per title, no intermediate files. Three routes:

* ``Encoder.QSV``    - Intel: decode -> tone-map -> scale -> MPEG-2 all on the GPU.
* ``Encoder.NVIDIA`` - NVIDIA: decode/tone-map/scale on the GPU (CUDA filters from
  jellyfin-ffmpeg), frames handed to the CPU MPEG-2 encoder at DVD size.
* ``Encoder.CPU``    - everything in software (zscale tone-mapping).

Film-rate sources on NTSC discs are encoded at 23.976 to an elementary stream
and given soft pulldown (see pulldown.py), then muxed with the audio.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

from dvdmaker.encode.hardware import Encoder
from dvdmaker.models import AspectRatio, TVStandard

DVD_MAX_VIDEO_KBPS = 8000  # keep well under the 9800 limit: fussy players stutter near it
DVD_VBV_KBITS = 1835


@dataclass
class AudioOut:
    stream_index: int  # index among the source's audio streams (0:a:N)
    channels: int = 2
    kbps: int = 192


@dataclass
class EncodeJob:
    source: str
    standard: TVStandard = TVStandard.NTSC
    aspect: AspectRatio = AspectRatio.RATIO_16_9
    video_kbps: int = 5000
    audio: List[AudioOut] = field(default_factory=lambda: [AudioOut(0)])
    src_dar: float = 16 / 9  # display aspect of the source picture
    hdr: bool = False
    film: bool = False  # 23.976 source on an NTSC disc -> soft pulldown
    encoder: Encoder = Encoder.CPU
    intel_device: Optional[str] = None
    start: Optional[float] = None
    duration: Optional[float] = None


def _geometry(job: EncodeJob):
    pal = job.standard == TVStandard.PAL
    w, h = 720, (576 if pal else 480)
    wide = job.aspect == AspectRatio.RATIO_16_9
    if pal:
        sar = "64/45" if wide else "16/15"
    else:
        sar = "32/27" if wide else "8/9"
    dar = "16/9" if wide else "4/3"
    return w, h, sar, dar


def _fit_expr(w: int, h: int, dar: str) -> str:
    """Scale to fit the DVD frame keeping the picture's shape (letterbox / pillarbox)."""
    return (
        f"scale=w='if(gte(dar,{dar}),{w},trunc({w}*dar/({dar})/2)*2)':"
        f"h='if(gte(dar,{dar}),trunc({h}*({dar})/dar/2)*2,{h})'"
    )


def fit_size(job: EncodeJob) -> tuple[int, int]:
    """Size of the picture inside the DVD frame, before letterbox/pillarbox padding."""
    w, h, _, dar = _geometry(job)
    target = 16 / 9 if job.aspect == AspectRatio.RATIO_16_9 else 4 / 3
    if job.src_dar >= target:
        return w, max(2, int(round(h * target / job.src_dar / 2)) * 2)
    return max(2, int(round(w * job.src_dar / target / 2)) * 2), h


def video_filter(job: EncodeJob) -> str:
    w, h, sar, dar = _geometry(job)
    fw, fh = fit_size(job)
    pad = f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black"
    tail = f"{pad},setsar={sar},format=yuv420p"
    matrix = "bt470bg" if job.standard == TVStandard.PAL else "smpte170m"
    if job.encoder == Encoder.QSV:
        tm = ":tonemap=1" if job.hdr else ""
        # Decode, tone-map and scale on the GPU; the letterbox padding is a trivial
        # CPU step at DVD size, and mpeg2_qsv uploads the frames back for encoding.
        return (f"vpp_qsv=w={fw}:h={fh}:format=nv12{tm}:out_color_matrix={matrix},hwdownload,format=nv12,"
                f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black,setsar={sar},format=nv12")
    if job.encoder in (Encoder.NVIDIA, Encoder.NVIDIA_QSV):
        tm = "tonemap_cuda=tonemap=hable:format=nv12:desat=0," if job.hdr else ""
        end = (f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black,setsar={sar},format=nv12"
               if job.encoder == Encoder.NVIDIA_QSV else tail)
        return f"{tm}scale_cuda=w={fw}:h={fh}:format=nv12,hwdownload,format=nv12,{end}"
    if job.hdr:
        tm = (f"zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,"
              f"zscale=t={matrix}:m={matrix}:p={matrix}:r=limited,")
    else:
        tm = ""
    return f"{tm}{_fit_expr(w, h, dar)},{tail}"


def _input_args(job: EncodeJob) -> List[str]:
    args = ["ffmpeg", "-hide_banner", "-y", "-nostdin"]
    if job.encoder == Encoder.QSV:
        args += ["-init_hw_device", f"qsv=hw:{job.intel_device or '/dev/dri/renderD128'}",
                 "-hwaccel", "qsv", "-hwaccel_output_format", "qsv"]
    elif job.encoder == Encoder.NVIDIA:
        args += ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]
    elif job.encoder == Encoder.NVIDIA_QSV:
        args += ["-init_hw_device", f"qsv=qs:{job.intel_device or '/dev/dri/renderD128'}",
                 "-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]
    if job.start is not None:
        args += ["-ss", f"{job.start:.3f}"]
    if job.duration is not None:
        args += ["-t", f"{job.duration:.3f}"]
    args += ["-i", job.source]
    return args


def _video_codec_args(job: EncodeJob) -> List[str]:
    _, _, _, dar = _geometry(job)
    rate = DVD_MAX_VIDEO_KBPS
    common = [
        "-b:v", f"{job.video_kbps}k", "-maxrate", f"{rate}k", "-bufsize", f"{DVD_VBV_KBITS}k",
        "-aspect", dar.replace("/", ":"),
    ]
    if job.encoder in (Encoder.QSV, Encoder.NVIDIA_QSV):
        # Constant bitrate (maxrate = bitrate): Intel's MPEG-2 VBR treats the target as a ceiling and
        # undershoots badly on simple pictures (a 4 Mbps plan for anime came out at ~2.2 Mbps, so a
        # DVD-9 plan made a 4.4 GB image). CBR makes the size and the quality what was planned.
        return ["-c:v", "mpeg2_qsv", "-preset", "veryslow", "-g", "15" if job.standard != TVStandard.PAL else "12",
                "-bf", "2", "-b:v", f"{job.video_kbps}k", "-maxrate", f"{job.video_kbps}k",
                "-bufsize", f"{DVD_VBV_KBITS}k", "-aspect", dar.replace("/", ":")]
    gop = "12" if (job.standard == TVStandard.PAL or job.film) else "15"
    return ["-c:v", "mpeg2video", "-g", gop, "-bf", "2", "-trellis", "1", "-mbd", "rd",
            "-dc", "10", "-intra_vlc", "1", "-non_linear_quant", "1", "-qmax", "28"] + common


def _audio_args(job: EncodeJob) -> List[str]:
    out = []
    for i, a in enumerate(job.audio):
        ch = 6 if a.channels >= 6 else 2
        kbps = a.kbps if a.kbps else (448 if ch == 6 else 192)
        out += [f"-c:a:{i}", "ac3", f"-b:a:{i}", f"{kbps}k", f"-ac:a:{i}", str(ch), f"-ar:a:{i}", "48000"]
    return out


def build_title_commands(job: EncodeJob, out_mpg: str, workdir: str) -> List[List[str]]:
    """Command lines that produce a DVD-ready MPEG program stream for one title.

    Without pulldown that's one ffmpeg call. With pulldown it's three steps
    (encode video ES + audio, patch flags in Python, mux), returned as two
    commands; the caller runs ``apply_pulldown`` between them.
    """
    vf = video_filter(job)
    maps_v = ["-map", "0:v:0"]
    maps_a = []
    for a in job.audio:
        maps_a += ["-map", f"0:a:{a.stream_index}"]
    if job.film and job.standard == TVStandard.NTSC:
        es = f"{workdir}/video.m2v"
        encode = (_input_args(job) + maps_v + ["-vf", vf, "-r", "24000/1001"] + _video_codec_args(job)
                  + ["-f", "mpeg2video", es])
        audio_files = []
        audio_cmd = _input_args(job)
        for i, a in enumerate(job.audio):
            f = f"{workdir}/audio{i}.ac3"
            audio_files.append(f)
            ch = 6 if a.channels >= 6 else 2
            audio_cmd += ["-map", f"0:a:{a.stream_index}", "-vn", "-c:a", "ac3", "-b:a",
                          f"{a.kbps or (448 if ch == 6 else 192)}k", "-ac", str(ch), "-ar", "48000", f]
        # +genpts: a raw .m2v has no timestamps; without them dvdauthor can't place chapters
        mux = ["ffmpeg", "-hide_banner", "-y", "-nostdin", "-fflags", "+genpts", "-i", es]
        for f in audio_files:
            mux += ["-i", f]
        mux += ["-map", "0:v"] + sum((["-map", f"{i + 1}:a"] for i in range(len(audio_files))), [])
        mux += ["-c", "copy", "-f", "dvd", "-muxrate", "10080000", "-packetsize", "2048", out_mpg]
        return [encode, audio_cmd, ["#pulldown", es], mux]
    rate = "25" if job.standard == TVStandard.PAL else "30000/1001"
    cmd = (_input_args(job) + maps_v + maps_a + ["-vf", vf, "-r", rate] + _video_codec_args(job) + _audio_args(job)
           + ["-f", "dvd", "-muxrate", "10080000", "-packetsize", "2048", out_mpg])
    return [cmd]
