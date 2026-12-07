"""HTTP API for the web UI."""

from __future__ import annotations

import io
import threading
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from dvdmaker import burn, config
from dvdmaker.encode.hardware import detect
from dvdmaker.media.jellyfin import JellyfinServer
from dvdmaker.media.plex import PlexServer
from dvdmaker.menu import fonts
from dvdmaker.menu.render import MenuRenderer
from dvdmaker.menu.spec import MenuSpec, Template
from dvdmaker.menu.templates import DESCRIPTIONS
from dvdmaker.models import DiscContent, DiscType
from dvdmaker.plan import DiscPlan, Priority, plan

app = FastAPI(title="DVD Maker", version="0.1.0")
try:
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    pass
app.mount("/files", StaticFiles(directory=str(config.OUTPUT_DIR), check_dir=False), name="files")


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def home():
    from importlib.resources import files
    return files("dvdmaker").joinpath("ui.html").read_text()


# ---------------------------------------------------------------- system


@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/hardware")
def hardware():
    hw = detect()
    return {"encoders": [e.value for e in hw.encoders], "best": hw.best.value, "intel_device": hw.intel_device,
            "nvidia": hw.nvidia_name, "notes": hw.notes}


@app.get("/api/drives")
def drives():
    return [{**d.model_dump(), "media": burn.media(d.device).model_dump()} for d in burn.drives()]


@app.get("/api/settings")
def get_settings():
    s = config.load()
    data = s.model_dump()
    for srv in data["servers"]:
        srv["token"] = "••••" if srv["token"] else ""
    return data


@app.put("/api/settings")
def put_settings(s: config.Settings):
    old = {x.id: x for x in config.load().servers}
    for srv in s.servers:  # keep stored tokens the UI only saw masked
        if srv.token == "••••" and srv.id in old:
            srv.token = old[srv.id].token
    config.save(s)
    return {"ok": True}


# ---------------------------------------------------------------- media servers


def _client(s: config.ServerConfig):
    if s.kind == "plex":
        return PlexServer(s.url, s.token)
    return JellyfinServer(s.url, s.token, kind=s.kind, user_id=s.user_id)


def _server(server_id: str):
    s = next((x for x in config.load().servers if x.id == server_id), None)
    if not s:
        raise HTTPException(404, "no such server")
    return _client(s)


@app.get("/api/servers/{server_id}/ping")
async def ping(server_id: str):
    return {"server": await _server(server_id).ping()}


@app.get("/api/servers/{server_id}/libraries")
async def libraries(server_id: str):
    return [x.model_dump() for x in await _server(server_id).libraries()]


@app.get("/api/servers/{server_id}/libraries/{library_id}/items")
async def items(server_id: str, library_id: str, search: Optional[str] = None):
    return [x.model_dump() for x in await _server(server_id).items(library_id, search)]


@app.get("/api/servers/{server_id}/items/{item_id}/children")
async def children(server_id: str, item_id: str):
    return [x.model_dump() for x in await _server(server_id).children(item_id)]


# ---------------------------------------------------------------- planning & menus


class PlanRequest(BaseModel):
    durations: List[float]
    disc_type: DiscType = DiscType.DVD5
    priority: Priority = Priority.BALANCED
    audio_kbps: int = 448


@app.post("/api/plan", response_model=DiscPlan)
def make_plan(req: PlanRequest):
    return plan(req.durations, req.disc_type, req.priority, req.audio_kbps)


@app.get("/api/menu/templates")
def templates():
    return [{"id": t.value, "description": DESCRIPTIONS[t], "spec": MenuSpec.from_template(t).model_dump()}
            for t in Template]


@app.get("/api/menu/fonts")
def menu_fonts():
    return fonts.available()


class PreviewRequest(BaseModel):
    spec: MenuSpec
    content: DiscContent
    page: str = "main"


@app.post("/api/menu/pages")
def menu_pages(req: PreviewRequest):
    r = MenuRenderer(req.spec, req.content)
    return [{"id": p.id, "kind": p.kind, "page": p.page_no, "of": p.page_count} for p in r.plans]


@app.post("/api/menu/preview", responses={200: {"content": {"image/png": {}}}})
def menu_preview(req: PreviewRequest):
    """A real render of one menu page, exactly as it will be on the disc."""
    r = MenuRenderer(req.spec, req.content)
    plan_ = next((p for p in r.plans if p.id == req.page), None)
    if plan_ is None:
        raise HTTPException(404, f"no page {req.page}; pages are {[p.id for p in r.plans]}")
    buf = io.BytesIO()
    r.render(plan_).preview.save(buf, "PNG")
    return Response(buf.getvalue(), media_type="image/png")


# ---------------------------------------------------------------- jobs


class JobRequest(BaseModel):
    content: DiscContent
    spec: MenuSpec
    disc_type: DiscType = DiscType.DVD5
    burn: bool = False


class Job(BaseModel):
    id: str
    title: str
    state: str = "queued"  # queued | encoding | menus | authoring | waiting_for_disc | burning | verifying | done | failed
    stage: str = ""
    progress: float = 0.0
    iso: Optional[str] = None
    error: Optional[str] = None
    created: float = 0.0
    discs: List[dict] = []


_jobs: Dict[str, Job] = {}
_lock = threading.Lock()


def _run_job(job: Job, req: JobRequest):
    from dvdmaker.pipeline import build_disc

    def progress(stage: str, frac: float):
        job.stage, job.progress = stage, frac
        job.state = "encoding" if stage.startswith("Encoding") else "menus" if "menu" in stage else "authoring"

    try:
        work = config.WORK_DIR / job.id
        iso = config.OUTPUT_DIR / f"{job.id}.iso"
        job.iso = str(build_disc(req.content, req.spec, work, iso, req.disc_type, progress=progress))
        job.state = "waiting_for_disc" if req.burn else "done"
    except Exception as e:  # surfaced to the UI
        job.state, job.error = "failed", str(e)[-2000:]


@app.post("/api/jobs", response_model=Job)
def create_job(req: JobRequest):
    job = Job(id=uuid.uuid4().hex[:10], title=f"{req.content.title} · Disc {req.content.disc_index}",
              created=time.time())
    with _lock:
        _jobs[job.id] = job
    threading.Thread(target=_run_job, args=(job, req), daemon=True).start()
    return job


@app.get("/api/jobs", response_model=List[Job])
def list_jobs():
    return sorted(_jobs.values(), key=lambda j: j.created, reverse=True)


@app.post("/api/jobs/{job_id}/burn", response_model=Job)
def burn_job(job_id: str):
    job = _jobs.get(job_id)
    if not job or not job.iso:
        raise HTTPException(404, "no finished disc image for that job")
    s = config.load()
    device = s.drive or (burn.drives()[0].device if burn.drives() else None)
    if not device:
        raise HTTPException(409, "no optical drive found")
    if not burn.media(device).blank:
        raise HTTPException(409, "put a blank disc in the drive first")

    def run():
        try:
            job.state = "burning"
            burn.burn(device, job.iso, s.burn_speed, progress=lambda f, sp: setattr(job, "progress", f))
            if s.verify:
                job.state = "verifying"
                if not burn.verify(device, job.iso, progress=lambda f: setattr(job, "progress", f)):
                    raise RuntimeError("the disc didn't read back correctly; try a new blank")
            if s.eject:
                burn.eject(device)
            job.state = "done"
        except Exception as e:
            job.state, job.error = "failed", str(e)[-2000:]

    threading.Thread(target=run, daemon=True).start()
    return job


# ---------------------------------------------------------------- simple UI actions


class ServerAdd(BaseModel):
    kind: str = "plex"
    url: str
    token: str


@app.post("/api/servers")
async def add_server(req: ServerAdd):
    s = config.load()
    s.servers = [x for x in s.servers if x.url.rstrip("/") != req.url.rstrip("/")]
    srv = config.ServerConfig(id=uuid.uuid4().hex[:8], kind=req.kind, name=req.kind.title(), url=req.url.rstrip("/"),
                              token=req.token)
    try:
        name = await _client(srv).ping()
    except Exception as e:
        raise HTTPException(400, f"Couldn't connect: {e}")
    s.servers.append(srv)
    config.save(s)
    return {"ok": True, "server": name}


class MakeRequest(BaseModel):
    title: str
    season: Optional[int] = None
    year: Optional[int] = None
    template: str = "classic"
    disc_type: DiscType = DiscType.DVD5
    priority: Priority = Priority.BALANCED
    preview: bool = False


def _slug(text: str) -> str:
    return "".join(c if c.isalnum() else "-" for c in text).strip("-").lower()[:60] or "disc"


def _run_make(job: Job, req: MakeRequest):
    import asyncio

    from dvdmaker.media.content import movie_content, season_contents
    from dvdmaker.pipeline import build_disc

    try:
        s = config.load()
        if not s.servers:
            raise RuntimeError("Add your Plex server first.")
        server = _client(s.servers[0])
        job.state, job.stage = "menus", "Finding it on your media server"

        async def gather():
            found = await server.find(req.title, req.year)
            want = "series" if req.season is not None else None
            found = [f for f in found if (f.kind == want if want else f.kind in ("movie", "video", "series"))]
            if not found:
                raise RuntimeError(f"Nothing called '{req.title}' found.")
            it = found[0]
            folder = config.WORK_DIR / "art" / _slug(f"{it.name}-{it.year or ''}-{req.season or ''}")
            job.stage = "Downloading artwork"
            if it.kind == "series":
                if req.season is None:
                    raise RuntimeError(f"{it.name} is a TV show: enter a season number.")
                contents, _ = await season_contents(server, it.id, req.season, folder, s.path_mappings,
                                                    req.disc_type, req.priority)
                return contents
            return [await movie_content(server, it.id, folder, s.path_mappings)]

        contents = asyncio.run(gather())
        spec = MenuSpec.from_template(req.template)
        job.discs = []
        for c in contents:
            name = _slug(f"{c.title} {c.subtitle or c.year or ''} d{c.disc_index}")
            if req.preview:
                out = config.OUTPUT_DIR / "previews" / name
                out.mkdir(parents=True, exist_ok=True)
                imgs = []
                for page in MenuRenderer(spec, c).render_all():
                    page.preview.save(out / f"{page.id}.png")
                    imgs.append(f"/files/previews/{name}/{page.id}.png")
                job.discs.append({"name": f"Disc {c.disc_index} of {c.disc_count}", "previews": imgs,
                                  "titles": len(c.titles)})
                continue

            def progress(stage, frac, n=c.disc_index, total=len(contents)):
                job.stage = f"Disc {n} of {total}: {stage}"
                job.progress = frac
                job.state = "encoding" if stage.startswith("Encoding") else "authoring"

            iso = config.OUTPUT_DIR / f"{name}.iso"
            build_disc(c, spec, config.WORK_DIR / name, iso, req.disc_type, progress=progress)
            job.discs.append({"name": f"Disc {c.disc_index} of {c.disc_count}", "iso": str(iso), "titles": len(c.titles)})
            job.iso = str(iso)
        job.state, job.stage, job.progress = "done", "Ready", 1.0
    except Exception as e:
        job.state, job.error = "failed", str(e)[-1500:]


@app.post("/api/make", response_model=Job)
def make(req: MakeRequest):
    job = Job(id=uuid.uuid4().hex[:10], created=time.time(),
              title=req.title + (f" · Season {req.season}" if req.season is not None else "") +
              (" · menu preview" if req.preview else ""))
    with _lock:
        _jobs[job.id] = job
    threading.Thread(target=_run_make, args=(job, req), daemon=True).start()
    return job


class BurnISO(BaseModel):
    iso: str


@app.post("/api/burn", response_model=Job)
def burn_iso(req: BurnISO):
    iso = config.OUTPUT_DIR / Path(req.iso).name
    if not iso.exists():
        raise HTTPException(404, "no such disc image")
    job = Job(id=uuid.uuid4().hex[:10], title=f"Burn {iso.name}", created=time.time(), iso=str(iso), state="waiting_for_disc")
    _jobs[job.id] = job
    return burn_job(job.id)


@app.get("/api/isos")
def isos():
    return [{"name": p.name, "gb": round(p.stat().st_size / 1e9, 2)} for p in sorted(config.OUTPUT_DIR.glob("*.iso"))]
