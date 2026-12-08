from dvdmaker import burn


def test_burn_keeps_the_tray_shut():
    c = burn.burn_command("/dev/sr0", "/out/a.iso", 0)
    assert "-use-the-force-luke=notray" in c and c[-1] == "/dev/sr0=/out/a.iso"


def test_no_disc_waits_then_gives_up(tmp_path, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    told = []
    assert not burn.wait_for_disc(str(tmp_path / "sr9"), seconds=1, waiting=lambda: told.append(1))
    disc = tmp_path / "disc"
    disc.write_bytes(b"\0" * 4096)
    assert burn.wait_for_disc(str(disc), seconds=5)


def test_time_left(monkeypatch):
    from dvdmaker import api

    clock = [1000.0]
    monkeypatch.setattr(api.time, "time", lambda: clock[0])
    job = api.Job(id="eta", title="t")
    api._set_progress(job, "Encoding title 1 of 2 · CPU", 0.0)
    clock[0] += 600  # 10 minutes in, half of title 1 done = a quarter of the disc
    api._set_progress(job, "Encoding title 1 of 2 · CPU", 0.5)
    assert job.eta == 1800


def test_background_upload_and_link(tmp_path, monkeypatch):
    import io

    from fastapi.testclient import TestClient
    from PIL import Image

    from dvdmaker import api

    monkeypatch.setattr(api, "BG_DIR", tmp_path)
    buf = io.BytesIO()
    Image.new("RGB", (3000, 1000), "red").save(buf, "PNG")
    c = TestClient(api.app)
    r = c.post("/api/backgrounds/upload", content=buf.getvalue(), headers={"Content-Type": "image/png"})
    assert r.status_code == 200
    saved = Image.open(r.json()["path"])
    assert saved.size == (1920, 640) and saved.format == "JPEG"
    assert c.get(r.json()["view"]).status_code == 200
    assert c.post("/api/backgrounds/upload", content=b"not a picture").status_code == 400
    assert c.post("/api/backgrounds/link", json={"url": "file:///etc/passwd"}).status_code == 400


def _iso(tmp_path, n=3 * 1024 * 1024):
    data = bytes((i * 7) % 251 for i in range(n))
    (tmp_path / "a.iso").write_bytes(data)
    return str(tmp_path / "a.iso"), data


def test_check_matches(tmp_path):
    iso, data = _iso(tmp_path)
    (tmp_path / "sr0").write_bytes(data + b"\0" * 4096)  # discs are padded past the image
    c = burn.verify(str(tmp_path / "sr0"), iso)
    assert c.ok and c.complete


def test_check_finds_a_bad_spot(tmp_path):
    iso, data = _iso(tmp_path)
    bad = bytearray(data)
    bad[2_000_000] ^= 0xFF
    (tmp_path / "sr0").write_bytes(bytes(bad))
    c = burn.verify(str(tmp_path / "sr0"), iso)
    assert not c.ok and c.differ_at == 2_000_000


def test_short_read_falls_back_to_reading_the_drive_directly(tmp_path, monkeypatch):
    """Linux remembered the blank disc's size, so the normal read stops early; sg_dd reads it all."""
    iso, data = _iso(tmp_path)
    (tmp_path / "sr0").write_bytes(data[:1_000_000])
    (tmp_path / "sg5").write_bytes(data)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "sg_dd").write_text('#!/bin/sh\nf=${1#if=}; cat "$f"\n')
    (bin_ / "sg_dd").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:{__import__('os').environ['PATH']}")
    c = burn.verify(str(tmp_path / "sr0"), iso, generic=str(tmp_path / "sg5"))
    assert c.ok and c.how == "sg_dd"  # (a plain file can't take direct read commands, so sg_dd is the one that works)
    c = burn.verify(str(tmp_path / "sr0"), iso)  # no generic device: reports how far it got
    assert not c.ok and c.read == 1_000_000 and c.differ_at is None


def test_dual_layer_blanks():
    dl = burn.MediaInfo(present=True, blank=True, kind="DVD+R Double Layer", capacity_bytes=8_547_991_552)
    sl = burn.MediaInfo(present=True, blank=True, kind="DVD-R Sequential", capacity_bytes=4_707_319_808)
    assert dl.dual_layer and not sl.dual_layer and dl.model_dump()["dual_layer"] is True
    assert burn.wastes_dual_layer(3_600_000_000, dl) and not burn.wastes_dual_layer(7_000_000_000, dl)
    assert burn.fit_problem(7_000_000_000, sl) and not burn.fit_problem(4_200_000_000, sl)
    assert "-speed=2.4" in burn.burn_command("/dev/sr0", "a.iso", burn.DL_SPEED)


def test_burn_asks_before_using_a_dual_layer_blank(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from dvdmaker import api, config

    iso = tmp_path / "small.iso"
    iso.write_bytes(b"\0" * 4096)
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(api.burn, "drives", lambda: [api.burn.Drive(device="/dev/sr0", generic="/dev/sg5")])
    monkeypatch.setattr(api.burn, "media", lambda d: api.burn.MediaInfo(present=True, blank=True, kind="DVD+R Double Layer",
                                                                       capacity_bytes=8_547_991_552))
    started = []
    monkeypatch.setattr(api.threading, "Thread", lambda target, args=(), daemon=True: type("T", (), {"start": lambda self: started.append(target)})())
    c = TestClient(api.app)
    r = c.post("/api/burn", json={"iso": "small.iso"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "dual_layer"
    assert not any(j.title == "Burn small.iso" for j in api._jobs.values())  # nothing left in the queue
    r = c.post("/api/burn", json={"iso": "small.iso", "confirm": True})
    assert r.status_code == 200 and started


def test_drive_trouble_is_a_warning(monkeypatch, tmp_path):
    import logging

    out = tmp_path / "growisofs"
    out.write_text("#!/bin/sh\necho ':-? more than 50% of space will be *wasted*!'\n"
                   "echo ':-? the LUN appears to be stuck writing LBA=d92c0h, keep retrying in 30ms'\n"
                   "echo 'builtin_dd: done'\n")
    out.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{__import__('os').environ['PATH']}")
    seen = []

    class H(logging.Handler):
        def emit(self, r):
            seen.append((r.levelname, r.getMessage()))

    from dvdmaker.logs import log
    h = H()
    log.addHandler(h)
    try:
        burn.burn("/dev/null", "x.iso", 4)
    finally:
        log.removeHandler(h)
    levels = {m.split(": ", 1)[1][:12]: lvl for lvl, m in seen if m.startswith("growisofs:")}
    assert levels[":-? more tha"] == "WARNING" and levels[":-? the LUN "] == "WARNING" and levels["builtin_dd: "] == "INFO"


class _FakeDrive:
    """Answers SG_IO READ(10) commands from a byte string, like a drive with the burned disc."""

    def __init__(self, data, bad_sector=None):
        self.data, self.bad, self.commands = data, bad_sector, 0

    def __call__(self, fd, req, hdr):
        import ctypes

        assert req == burn.SG_IO and hdr.dxfer_direction == -3 and hdr.cmd_len == 10
        cdb = ctypes.string_at(hdr.cmdp, 10)
        assert cdb[0] == 0x28
        lba, n = int.from_bytes(cdb[2:6], "big"), int.from_bytes(cdb[7:9], "big")
        self.commands += 1
        if self.bad is not None and lba <= self.bad < lba + n:
            sense = bytes([0x70, 0, 0x03] + [0] * 9 + [0x11, 0x00])  # medium error, unrecovered read error
            ctypes.memmove(hdr.sbp, sense, len(sense))
            hdr.status, hdr.sb_len_wr = 2, len(sense)
            return 0
        chunk = self.data[lba * 2048:(lba + n) * 2048]
        ctypes.memmove(hdr.dxferp, chunk, len(chunk))
        hdr.resid = n * 2048 - len(chunk)
        return 0


def test_direct_read_gets_the_whole_disc_when_linux_thinks_it_is_blank(tmp_path, monkeypatch):
    iso, data = _iso(tmp_path)
    (tmp_path / "sr0").write_bytes(data[:2048])  # Linux only lets one block be read
    drive = _FakeDrive(data + b"\0" * 8192)
    monkeypatch.setattr(burn, "_flush", lambda d: None)
    real = burn.DirectReader.__init__
    monkeypatch.setattr(burn.DirectReader, "__init__", lambda self, d, size, ioctl=None: real(self, d, size, drive))
    c = burn.verify(str(tmp_path / "sr0"), iso)
    assert c.ok and c.how == "direct" and c.read == len(data) and drive.commands > 1


def test_a_bad_spot_is_retried_skipped_and_the_check_goes_on(tmp_path, monkeypatch):
    iso, data = _iso(tmp_path)
    (tmp_path / "sr0").write_bytes(data[:2048])
    drive = _FakeDrive(data, bad_sector=700)
    monkeypatch.setattr(burn, "_flush", lambda d: None)
    real = burn.DirectReader.__init__
    monkeypatch.setattr(burn.DirectReader, "__init__", lambda self, d, size, ioctl=None: real(self, d, size, drive))
    c = burn.verify(str(tmp_path / "sr0"), iso)
    assert not c.ok and c.complete and c.differ_at is None and c.bad_sectors == [700]  # only the one sector
    assert c.bad_summary().startswith("1 unreadable spot (2 KB) at 46%")
    assert "unreadable spot" in c.error and "11h" in c.error


def test_a_weak_spot_that_reads_on_retry_is_fine(tmp_path, monkeypatch):
    iso, data = _iso(tmp_path)
    (tmp_path / "sr0").write_bytes(data[:2048])
    drive = _FakeDrive(data, bad_sector=700)
    calls = {"n": 0}
    orig = drive.__call__

    def flaky(fd, req, hdr):  # fails the first time only
        import ctypes
        lba = int.from_bytes(ctypes.string_at(hdr.cmdp, 10)[2:6], "big")
        if lba <= 700 < lba + 32 and calls["n"] == 0:
            calls["n"] += 1
            return orig(fd, req, hdr)
        drive.bad = None
        r = orig(fd, req, hdr)
        drive.bad = 700
        return r

    monkeypatch.setattr(burn, "_flush", lambda d: None)
    real = burn.DirectReader.__init__
    monkeypatch.setattr(burn.DirectReader, "__init__", lambda self, d, size, ioctl=None: real(self, d, size, flaky))
    c = burn.verify(str(tmp_path / "sr0"), iso)
    assert c.ok and not c.bad_sectors


def test_sg_dd_reads_in_pieces_usb_drives_accept():
    import inspect
    assert '"bpt=32"' in inspect.getsource(burn.verify)


def test_read10_and_sense():
    assert burn.read10(0x0D92C0, 32) == bytes([0x28, 0, 0, 0x0D, 0x92, 0xC0, 0, 0, 32, 0])
    assert burn.sense_text(bytes([0x70, 0, 0x02] + [0] * 9 + [0x3A, 0x00])).startswith("drive not ready")
