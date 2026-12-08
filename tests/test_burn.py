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
