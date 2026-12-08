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
