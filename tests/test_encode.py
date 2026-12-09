import shutil
import subprocess

import pytest

from dvdmaker.encode.ffmpeg import EncodeJob, build_title_commands, fit_size
from dvdmaker.encode.hardware import Encoder
from dvdmaker.encode.pulldown import apply_pulldown
from dvdmaker.models import AspectRatio


def flat(cmds):
    return [" ".join(c) for c in cmds]


def test_qsv_encodes_mpeg2_on_gpu(tmp_path):
    cmds = flat(build_title_commands(EncodeJob(source="in.mkv", encoder=Encoder.QSV, hdr=True), "o.mpg", str(tmp_path)))
    assert len(cmds) == 1
    assert "mpeg2_qsv" in cmds[0] and "vpp_qsv" in cmds[0] and "tonemap=1" in cmds[0]


def test_nvidia_uses_gpu_filters_and_cpu_mpeg2(tmp_path):
    c = flat(build_title_commands(EncodeJob(source="in.mkv", encoder=Encoder.NVIDIA, hdr=True), "o.mpg", str(tmp_path)))[0]
    assert "-hwaccel cuda" in c and "tonemap_cuda" in c and "scale_cuda" in c and "-c:v mpeg2video" in c


def test_film_gets_pulldown_steps(tmp_path):
    cmds = build_title_commands(EncodeJob(source="in.mkv", film=True), "o.mpg", str(tmp_path))
    assert cmds[2][0] == "#pulldown"
    assert "24000/1001" in cmds[0]
    assert "+genpts" in cmds[3]


def test_letterbox_sizes():
    assert fit_size(EncodeJob(source="x", src_dar=2.39)) == (720, 358)
    assert fit_size(EncodeJob(source="x", src_dar=4 / 3)) == (540, 480)
    assert fit_size(EncodeJob(source="x", src_dar=16 / 9, aspect=AspectRatio.RATIO_4_3)) == (720, 360)


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="needs ffmpeg")
def test_pulldown_flags(tmp_path):
    es = tmp_path / "v.m2v"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=720x480:r=24000/1001:d=2",
                    "-c:v", "mpeg2video", "-g", "12", "-bf", "2", "-f", "mpeg2video", str(es)], check=True)
    stats = apply_pulldown(es)
    assert stats["patched"] == stats["pictures"] == 48
    out = subprocess.run(["ffprobe", "-v", "error", "-show_frames", "-select_streams", "v",
                          "-show_entries", "frame=top_field_first,repeat_pict", "-of", "csv=p=0", str(es)],
                         capture_output=True, text=True, check=True).stdout.splitlines()
    out = [",".join(line.split(",")[:2]) for line in out]
    assert out[:4] == ["1,1", "0,0", "0,1", "1,0"]


def test_both_gpus_route(tmp_path):
    c = flat(build_title_commands(EncodeJob(source="in.mkv", encoder=Encoder.NVIDIA_QSV, hdr=True,
                                            intel_device="/dev/dri/renderD128"), "o.mpg", str(tmp_path)))[0]
    assert "-hwaccel cuda" in c and "tonemap_cuda" in c and "scale_cuda" in c
    assert "hwdownload,format=nv12" in c and "-c:v mpeg2_qsv" in c and "qsv=qs:/dev/dri/renderD128" in c


def test_intel_encodes_at_the_planned_rate(tmp_path):
    """Intel's MPEG-2 VBR undershot (4 Mbps planned, ~2.2 Mbps made); constant bitrate hits the plan."""
    c = flat(build_title_commands(EncodeJob(source="in.mkv", encoder=Encoder.QSV, video_kbps=4005,
                                            intel_device="/dev/dri/renderD129"), "o.mpg", str(tmp_path)))[0]
    assert "-b:v 4005k -maxrate 4005k" in c and "-c:v mpeg2_qsv" in c
    cpu = flat(build_title_commands(EncodeJob(source="in.mkv", encoder=Encoder.CPU, video_kbps=4005), "o.mpg", str(tmp_path)))[0]
    assert "-b:v 4005k -maxrate 8000k" in cpu  # the CPU encoder hits its target already; unchanged


def test_title_size_is_checked_against_the_plan(tmp_path, monkeypatch):
    import logging

    from dvdmaker import pipeline
    from dvdmaker.logs import log

    seen = []
    h = logging.Handler()
    h.emit = lambda r: seen.append((r.levelname, r.getMessage()))
    log.addHandler(h)
    try:
        f = tmp_path / "t.mpg"
        f.write_bytes(b"\0" * 550_000)  # 1 s planned at 8 Mbit = 1 MB; this is 55%
        pipeline._check_size(str(f), 8000, 1, 3)
        f.write_bytes(b"\0" * 1_000_000)
        pipeline._check_size(str(f), 8000, 1, 4)
    finally:
        log.removeHandler(h)
    assert seen[0][0] == "WARNING" and "softer" in seen[0][1] and seen[1][0] == "INFO"
