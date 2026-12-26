"""HTTP API for the web UI."""

from __future__ import annotations

import io
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from dvdmaker import burn, config, logs, notify
from dvdmaker.logs import log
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
logs.setup(config.CONFIG_DIR / "logs")


@app.middleware("http")
async def _log_failures(request, call_next):
    """Log requests that went wrong, with the reason, so the Logs page explains error messages."""
    try:
        response = await call_next(request)
    except Exception:
        log.exception("%s %s crashed", request.method, request.url.path)
        raise
    if response.status_code >= 500 or (response.status_code >= 400 and request.method != "GET"):
        body = b""
        async for chunk in response.body_iterator:
            body += chunk
        log.warning("%s %s → %s %s", request.method, request.url.path, response.status_code,
                    body.decode("utf-8", "replace")[:500])
        return Response(body, status_code=response.status_code, headers=dict(response.headers),
                        media_type=response.media_type)
    return response
try:
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    pass
app.mount("/files", StaticFiles(directory=str(config.OUTPUT_DIR), check_dir=False), name="files")


FAVICON = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="7" fill="#0F1115"/>'
           '<circle cx="16" cy="16" r="11.5" fill="none" stroke="#F5A524" stroke-width="2.5"/><circle cx="16" cy="16" r="4" fill="#F5A524"/></svg>')


@app.get("/favicon.svg", include_in_schema=False)
def favicon_svg():
    return Response(FAVICON, media_type="image/svg+xml", headers={"Cache-Control": "max-age=86400"})


@app.get("/favicon.ico", include_in_schema=False)
@app.get("/icon.png", include_in_schema=False)
def icon_png():
    from importlib.resources import files
    return Response(files("dvdmaker").joinpath("icon.png").read_bytes(), media_type="image/png",
                    headers={"Cache-Control": "max-age=86400"})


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
    from dvdmaker.encode.hardware import Encoder
    gpus = []
    if hw.intel_device:
        gpus.append({"name": "Intel GPU", "device": hw.intel_device, "does": "Decode, resize, HDR and the MPEG-2 encode"})
    if hw.nvidia_name:
        gpus.append({"name": hw.nvidia_name, "device": "NVIDIA", "does": "Decode, resize and HDR (NVIDIA can't encode MPEG-2)"})
    return {"encoders": [e.value for e in hw.encoders], "best": hw.best.value, "intel_device": hw.intel_device,
            "nvidia": hw.nvidia_name, "notes": hw.notes, "gpus": gpus}


@app.get("/api/drives")
def drives():
    busy = any(j.state in ("burning", "verifying") for j in _jobs.values())
    return [{**d.model_dump(), "media": burn.media(d.device).model_dump(), "busy": busy} for d in burn.drives()]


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


def _encoder_choice(s: config.Settings):
    from dvdmaker.encode.hardware import Encoder, detect

    if not s.hw_accel:
        return Encoder.CPU
    if s.encoder in ("auto", "", None):
        return None
    e = Encoder(s.encoder)
    return e if e in detect().encoders else None  # chosen GPU missing: fall back to the best available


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


_lib_cache: Dict[tuple, tuple] = {}  # (server, library) -> (time, items)


@app.get("/api/servers/{server_id}/libraries/{library_id}/items")
async def items(server_id: str, library_id: str, search: Optional[str] = None):
    """A library's titles. Searching is done here, not by the server: servers only match the exact
    title, so '101' wouldn't find 'One Hundred and One Dalmatians'. This also matches numbers
    written as words, other titles, the folder name and the year."""
    from dvdmaker.media.search import matches

    key = (server_id, library_id)
    hit = _lib_cache.get(key)
    if not hit or time.time() - hit[0] > 300 or not search:
        _lib_cache[key] = hit = (time.time(), await _server(server_id).items(library_id))
    found = hit[1] if not search else [x for x in hit[1] if matches(search, [x.name, *x.aka, str(x.year or "")])]
    return [x.model_dump() for x in found]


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


def resolve_spec(template: str, overrides: Optional[dict] = None) -> MenuSpec:
    """A built-in template name, or 'custom:<name>' for one saved in the Menu Designer."""
    overrides = {k: v for k, v in (overrides or {}).items() if k != "template"}
    if template.startswith("custom:"):
        saved = config.load_templates().get(template[7:])
        if saved is None:
            raise HTTPException(404, f"no saved template called {template[7:]}")
        base = MenuSpec.model_validate(saved)
        data = base.model_dump()
        for k, v in overrides.items():
            if isinstance(v, dict) and isinstance(data.get(k), dict):
                data[k].update(v)
            else:
                data[k] = v
        return MenuSpec.model_validate(data)
    return MenuSpec.from_template(template, **overrides)


@app.get("/api/menu/templates")
def templates():
    out = [{"id": t.value, "name": t.value.replace("_", " ").title(), "description": DESCRIPTIONS[t],
            "spec": MenuSpec.from_template(t).model_dump(), "custom": False} for t in Template]
    for name, spec in config.load_templates().items():
        out.append({"id": f"custom:{name}", "name": name, "description": "Your saved design",
                    "spec": MenuSpec.model_validate(spec).model_dump(), "custom": True})
    return out


class SaveTemplate(BaseModel):
    name: str
    spec: MenuSpec


@app.post("/api/menu/templates")
def save_template(req: SaveTemplate):
    name = req.name.strip()[:40]
    if not name:
        raise HTTPException(400, "give the template a name")
    t = config.load_templates()
    t[name] = req.spec.model_dump(mode="json")
    config.save_templates(t)
    return {"id": f"custom:{name}"}


@app.delete("/api/menu/templates/{name}")
def delete_template(name: str):
    t = config.load_templates()
    t.pop(name, None)
    config.save_templates(t)
    return {"ok": True}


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
    return [{"id": p.id, "kind": p.kind, "page": p.page_no, "of": p.page_count, "label": r.page_label(p)} for p in r.plans]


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
    note: Optional[str] = None  # shown on finished jobs, e.g. "burned but not checked"
    eta: Optional[int] = None   # seconds left in the current step (encoding, burning, checking)
    created: float = 0.0
    discs: List[dict] = []
    server_id: Optional[str] = None
    item_id: Optional[str] = None
    auto: bool = False
    burned: bool = False  # a disc was burned from this job's image (offers "Burn another copy")
    test: bool = False    # a short test disc
    task: bool = False  # background work (menu previews, artwork), listed under Settings → Tasks
    _last_stage: Optional[str] = None  # private: for logging stage changes once


_jobs: Dict[str, Job] = {}
_phase: Dict[str, tuple] = {}  # job id -> (phase, start time) for time-left estimates


def _overall(stage: str, frac: float) -> tuple:
    """Encoding is reported per title ('Encoding title 2 of 5'); turn it into progress for the whole disc."""
    m = re.search(r"Encoding title (\d+) of (\d+)", stage)
    if m:
        i, n = int(m.group(1)), int(m.group(2))
        return "encode", ((i - 1) + max(0.0, min(frac, 1.0))) / n
    return stage.split(":")[0].split(" ·")[0], frac


def _track(job: "Job", phase: str, done: float) -> None:
    """Estimate time left from how fast this phase has gone so far."""
    now = time.time()
    ph, t0 = _phase.get(job.id, (None, now))
    if ph != phase:
        _phase[job.id] = (phase, now)
        job.eta = None
        return
    if done >= 0.03 and now - t0 > 10:
        job.eta = int((now - t0) * (1 - done) / done)


def _set_progress(job: "Job", stage: str, frac: float) -> None:
    if stage != job._last_stage:
        log.info(stage)
    job._last_stage = stage
    job.stage, job.progress = stage, frac
    _track(job, *_overall(stage, frac))


def _logged(job: "Job", fn, *args) -> None:
    """Run a job's work with everything it logs tagged to the job."""
    logs.for_job(job.id, job.title)
    log.info("Started")
    try:
        fn(*args)
    except Exception:
        log.exception("Stopped by an unexpected error")
        raise
    finally:
        if job.state == "failed":
            log.error("Failed: %s", job.error)
        elif job.state == "cancelled":
            log.info("Cancelled")
        elif job.state == "done":
            log.info("Finished%s", f": {job.note}" if job.note else "")
        logs.for_job(None)
_lock = threading.Lock()


def _run_job(job: Job, req: JobRequest):
    from dvdmaker.pipeline import build_disc

    def progress(stage: str, frac: float):
        _set_progress(job, stage, frac)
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
    threading.Thread(target=_logged, args=(job, _run_job, job, req), daemon=True).start()
    return job


@app.get("/api/jobs", response_model=List[Job])
def list_jobs():
    return sorted(_jobs.values(), key=lambda j: j.created, reverse=True)


@app.post("/api/jobs/{job_id}/burn", response_model=Job)
def burn_job(job_id: str, confirm: bool = False):
    job = _jobs.get(job_id)
    if not job or not job.iso:
        raise HTTPException(404, "no finished disc image for that job")
    s = config.load()
    device = s.drive or (burn.drives()[0].device if burn.drives() else None)
    if not device:
        raise HTTPException(409, "no optical drive found")
    media = burn.media(device)
    if not media.blank:
        raise HTTPException(409, "put a blank disc in the drive first")
    size = os.path.getsize(job.iso)
    problem = burn.fit_problem(size, media)
    if problem:
        raise HTTPException(409, problem)
    if burn.wastes_dual_layer(size, media) and not confirm:
        raise HTTPException(409, {"code": "dual_layer", "message":
                                  f"The blank in the drive is dual-layer ({media.kind}), but this image is single-layer size "
                                  f"({size / 1e9:.1f} GB). It will burn fine, just slower and using an 8.5 GB disc. "
                                  "Burn it anyway?"})
    speed = s.burn_speed
    if media.dual_layer and s.dual_layer_slow and (speed == 0 or speed > burn.DL_SPEED):
        speed = burn.DL_SPEED
        log.info("Dual-layer blank: burning at %sx so the switch between layers goes smoothly", speed)

    def run():
        ejected, unchecked = False, None
        try:
            job.state, job.stage = "burning", "Burning"
            if s.booktype_dvdrom and "+R" in burn.media(device).kind:
                burn.set_booktype_dvdrom(device)
            threading.Thread(target=_watch_stall, args=(job, media.dual_layer), daemon=True).start()
            burn.burn(device, job.iso, speed,
                      progress=lambda f, sp: (setattr(job, "progress", f), setattr(job, "stage", f"Burning at {sp}"),
                                             _track(job, "burn", f)))
            job.burned = True
            if s.verify:
                job.state, job.progress, job.stage = "verifying", 0.0, "Waiting for the drive to reload the disc"
                if not burn.wait_for_disc(device, waiting=lambda: setattr(
                        job, "stage", "The drive opened its tray. Push it closed so the disc can be checked")):
                    job.state, job.note = "done", ("Burned, but not checked: the drive's tray stayed open. "
                                                   "The disc is most likely fine; try it in a player.")
                    notify.send("done", "Disc burned", f"{job.title} is burned (not checked).")
                    ejected = True  # tray is already open
                    return
                job.stage = "Reading the disc back and comparing it with the image"
                generic = next((d.generic for d in burn.drives() if d.device == device), None)
                try:
                    chk = burn.verify(device, job.iso, generic=generic,
                                      progress=lambda f: (setattr(job, "progress", f), _track(job, "verify", f)))
                except OSError as e:
                    raise RuntimeError(f"couldn't read the disc back to check it ({e.strerror})") from e
                gb = lambda b: f"{b / 1e9:.2f} GB"
                if chk.differ_at is not None:
                    raise RuntimeError(f"the disc doesn't match the image: it differs {gb(chk.differ_at)} in "
                                       f"(of {gb(chk.size)}){_where(job.iso, chk.differ_at)}. Try a new blank, or a slower burn speed in Settings.")
                if not chk.ok:
                    unchecked = _check_message(chk, burned=True, iso=job.iso)
            if s.eject:
                burn.eject(device)
                ejected = True
            job.state = "done"
            out = " Ejected." if ejected else ""
            job.note = (unchecked + out) if unchecked else \
                ("Burned and checked. The disc is good." if s.verify else "Burned.") + out
            notify.send("done", "Disc burned", f"{job.title} is burned" + (" (not fully checked)." if unchecked
                                                                            else " and checked." if s.verify else "."))
            if s.tag_after_burn and job.server_id and job.item_id:
                import asyncio
                srv = next((x for x in s.servers if x.id == job.server_id), None)
                if srv:
                    try:
                        asyncio.run(_client(srv).tag(job.item_id, s.tag_after_burn))
                    except Exception:
                        pass
        except Exception as e:
            job.state, job.error = "failed", str(e)[-2000:]
            notify.send("failed", "Burn failed", f"{job.title}: {job.error[-300:]}")
        finally:
            if s.eject and not ejected:  # a failed disc comes out too, ready for a fresh blank
                burn.eject(device)

    threading.Thread(target=_logged, args=(job, run), daemon=True).start()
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
    title: str = ""
    server_id: Optional[str] = None
    item_id: Optional[str] = None  # pick straight from the library instead of searching by title
    label: Optional[str] = None
    subtitles: bool = True
    menu: dict = {}  # MenuSpec overrides, e.g. {"buttons": {"highlight_color": "#FF5CA8"}}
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
            raise RuntimeError("Connect a media server under Settings first.")
        srv = next((x for x in s.servers if x.id == req.server_id), s.servers[0])
        server = _client(srv)
        job.state, job.stage = "menus", "Finding it on your media server"

        async def gather():
            if req.item_id:
                it = await server.item(req.item_id)
                found = [it]
            else:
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
                                                    req.disc_type, req.priority, scene_every=s.scene_every * 60)
                return contents
            return [await movie_content(server, it.id, folder, s.path_mappings, scene_every=s.scene_every * 60)]

        contents = asyncio.run(gather())
        spec = resolve_spec(req.template, req.menu)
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
                _set_progress(job, stage, frac)
                job.stage = f"Disc {n} of {total}: {stage}"
                job.state = "encoding" if stage.startswith("Encoding") else "authoring"

            iso = config.OUTPUT_DIR / f"{name}.iso"
            label = (req.label or "").strip() or None
            if label and len(contents) > 1:
                label = f"{label} {c.disc_index}"
            from dvdmaker.encode.hardware import Encoder
            build_disc(c, spec, config.WORK_DIR / name, iso, req.disc_type, progress=progress, label=label,
                       encoder=_encoder_choice(s),
                       max_audio_tracks=s.max_audio, audio_langs=s.audio_langs,
                       max_subtitles=s.max_subtitles if req.subtitles else 0, subtitle_langs=s.subtitle_langs)
            job.discs.append({"name": f"Disc {c.disc_index} of {c.disc_count}", "iso": str(iso), "titles": len(c.titles)})
            job.iso = str(iso)
            try:  # printable disc label and case cover
                from dvdmaker import labels
                labels.make(iso, c, spec, label)
            except Exception as e:
                log.warning("Couldn't make the printable label and cover: %s", e)
        job.state, job.stage, job.progress = "done", "Ready", 1.0
        if not req.preview:
            notify.send("insert", "Disc image ready", f"{job.title}: put a blank disc in the drive and press Burn.")
            if s.auto_burn:
                _auto_burn(job)
    except Exception as e:
        job.state, job.error = "failed", str(e)[-1500:]
        if not req.preview:
            notify.send("failed", "Disc build failed", f"{job.title}: {job.error[-300:]}")


def _auto_burn(job: Job):
    """Wait (up to 6 h) for a blank disc, then burn."""
    s = config.load()
    device = s.drive or (burn.drives()[0].device if burn.drives() else None)
    if not device:
        return
    job.state, job.stage = "waiting_for_disc", "Waiting for a blank disc"
    for _ in range(6 * 60 * 6):
        if burn.media(device).blank:
            try:
                burn_job(job.id, confirm=True)  # nobody to ask: a dual-layer blank is fine, just slower
            except HTTPException as e:
                job.state, job.error = "failed", str(e.detail)
                log.error("Automatic burn of %s didn't start: %s", job.title, e.detail)
            return
        time.sleep(10)


@app.post("/api/make", response_model=Job)
def make(req: MakeRequest):
    job = Job(id=uuid.uuid4().hex[:10], created=time.time(), server_id=req.server_id, item_id=req.item_id, task=req.preview,
              title=(req.label or req.title or "Disc") + (f" · Season {req.season}" if req.season is not None else "") +
              (" · menu preview" if req.preview else ""))
    with _lock:
        _jobs[job.id] = job
    threading.Thread(target=_logged, args=(job, _run_make, job, req), daemon=True).start()
    return job


def _watch_stall(job: "Job", dual_layer: bool) -> None:
    """If a burn stops moving for 2 minutes, say so in the Queue instead of showing a frozen bar."""
    last, since, warned = job.progress, time.time(), False
    while job.state == "burning":
        time.sleep(10)
        if job.progress != last:
            last, since = job.progress, time.time()
            if warned:
                warned = False
                log.info("The drive is writing again")
        elif not warned and time.time() - since > 120:
            warned = True
            job.stage = ("The drive is struggling" + (": on dual-layer discs this is usually the switch between "
                         "layers, and it often carries on by itself" if dual_layer else "; it may carry on by itself"))
            log.warning("No burn progress for 2 minutes at %.0f%%%s", job.progress * 100,
                        " (dual-layer disc: probably the layer change)" if dual_layer else "")


class BurnISO(BaseModel):
    iso: str
    confirm: bool = False  # burn even though the blank is dual-layer and the image is single-layer size


@app.post("/api/burn", response_model=Job)
def burn_iso(req: BurnISO):
    iso = config.OUTPUT_DIR / Path(req.iso).name
    if not iso.exists():
        raise HTTPException(404, "no such disc image")
    job = Job(id=uuid.uuid4().hex[:10], title=f"Burn {iso.name}", created=time.time(), iso=str(iso), state="waiting_for_disc")
    _jobs[job.id] = job
    try:
        return burn_job(job.id, confirm=req.confirm)
    except HTTPException:
        _jobs.pop(job.id, None)
        raise


def _where(iso: Optional[str], byte: Optional[int]) -> str:
    """' (Twice Upon a Christmas, around 1:12:30)' for a byte on a disc, if the image has a map."""
    from dvdmaker import discmap
    if not iso or byte is None:
        return ""
    w = discmap.describe(discmap.load(iso), byte // discmap.SECTOR)
    return f" ({w})" if w else ""


def _check_message(chk, burned: bool, iso: Optional[str] = None) -> str:
    """Say what a read-back check found, for a disc that wasn't a perfect match."""
    gb = lambda b: f"{b / 1e9:.2f} GB"
    first = "Burned. " if burned else ""
    if chk.complete and chk.bad_sectors:
        from dvdmaker import discmap
        m = discmap.load(iso) if iso else None
        summary = chk.bad_summary(lambda sec: discmap.describe(m, sec))
        return (f"{first}Checked to the end: everything matched except {summary}, which the drive "
                "couldn't read even after retries. The disc may freeze or skip there; play that part to see. "
                "If it does, burn a new one (single-layer blanks are more reliable in slim drives).")
    return (f"{first}Only {gb(chk.read)} of {gb(chk.size)} could be read back, so the check couldn't finish"
            + (f" ({chk.error})" if chk.error else "") + ". Everything that was read matched. Try the disc in a "
            "player, or press Check under Disc images later.")


@app.post("/api/isos/{name}/check", response_model=Job)
def check_disc(name: str):
    """Compare a burned disc in the drive with its image, then eject it."""
    iso = config.OUTPUT_DIR / Path(name).name
    if not iso.exists():
        raise HTTPException(404, "no such disc image")
    s = config.load()
    device = s.drive or (burn.drives()[0].device if burn.drives() else None)
    if not device:
        raise HTTPException(409, "no DVD drive found")
    media = burn.media(device)
    if not media.present or media.blank:
        raise HTTPException(409, "put the burned disc in the drive first")
    job = Job(id=uuid.uuid4().hex[:10], title=f"Check {iso.name}", created=time.time(), iso=str(iso), state="verifying",
              stage="Reading the disc and comparing it with the image")
    _jobs[job.id] = job

    def run():
        generic = next((d.generic for d in burn.drives() if d.device == device), None)
        try:
            chk = burn.verify(device, str(iso), generic=generic,
                              progress=lambda f: (setattr(job, "progress", f), _track(job, "verify", f)))
        except OSError as e:
            job.state, job.error = "failed", f"couldn't read the disc ({e.strerror or e})"
            return
        gb = lambda b: f"{b / 1e9:.2f} GB"
        if chk.ok:
            job.state, job.note = "done", "The disc matches its image exactly. It's good."
        elif chk.differ_at is not None:
            job.state, job.error = "failed", (f"The disc doesn't match: it differs {gb(chk.differ_at)} in "
                                              f"(of {gb(chk.size)}){_where(str(iso), chk.differ_at)}. Burn a new one.")
        elif chk.complete and chk.bad_sectors:
            job.state, job.note = "done", _check_message(chk, burned=False, iso=str(iso))
        else:
            job.state, job.error = "failed", _check_message(chk, burned=False, iso=str(iso))
        if s.eject:
            burn.eject(device)

    threading.Thread(target=_logged, args=(job, run), daemon=True).start()
    return job


@app.get("/api/isos")
def isos():
    from dvdmaker import labels
    return [{"name": p.name, "gb": round(p.stat().st_size / 1e9, 2), "test": p.stem.endswith("-test"),
             "prints": sorted({k.split("_")[0] for k in labels.files(p)})}
            for p in sorted(config.OUTPUT_DIR.glob("*.iso"))]


@app.get("/api/isos/{name}/print/{what}")
def iso_print(name: str, what: str):
    """The printable case cover or disc label for a disc image: what = cover.pdf, label.pdf, cover.jpg, label.jpg"""
    from dvdmaker import labels
    iso = config.OUTPUT_DIR / Path(name).name
    f = labels.files(iso).get(what.replace(".", "_"))
    if not f:
        raise HTTPException(404, "not made for this disc (it's made when a disc image is built)")
    kind = "application/pdf" if f.suffix == ".pdf" else "image/jpeg"
    nice = f"{iso.stem} {'case cover' if f.stem == 'cover' else 'disc label'}{f.suffix}"
    return FileResponse(f, media_type=kind, headers={"Content-Disposition": f'inline; filename="{nice}"'})


# ---------------------------------------------------------------- library helpers for the UI


@app.get("/api/servers")
def list_servers():
    return [{"id": x.id, "kind": x.kind, "name": x.name, "url": x.url} for x in config.load().servers]


@app.delete("/api/servers/{server_id}")
def remove_server(server_id: str):
    s = config.load()
    s.servers = [x for x in s.servers if x.id != server_id]
    config.save(s)
    return {"ok": True}


_img_client = None
_img_slots = None


def _plex_resized(srv: config.ServerConfig, u: str, w: int) -> str:
    """Ask Plex for a resized copy: original posters can be several MB each, and a library page
    asks for hundreds at once, which is when some used to time out and stay blank."""
    from urllib.parse import parse_qsl, urlencode, urlsplit

    parts = urlsplit(u)
    q = [(k, v) for k, v in parse_qsl(parts.query) if k != "X-Plex-Token"]
    path = parts.path + ("?" + urlencode(q) if q else "")
    return (f"{srv.url.rstrip('/')}/photo/:/transcode?" +
            urlencode({"width": w, "height": round(w * 1.5), "minSize": 1, "upscale": 1, "url": path,
                       "X-Plex-Token": srv.token}))


@app.get("/api/img")
async def image(u: str, w: int = 0):
    """Fetch artwork from a connected server, so the browser never needs its token.
    w: width wanted (Plex resizes it); a failed fetch is tried again, then logged."""
    import asyncio

    import httpx

    global _img_client, _img_slots
    srv = next((x for x in config.load().servers if u.startswith(x.url)), None)
    if not srv:
        raise HTTPException(400, "not a connected server")
    if _img_client is None:
        _img_client = httpx.AsyncClient(timeout=httpx.Timeout(45, connect=10), follow_redirects=True)
        _img_slots = asyncio.Semaphore(8)  # don't flood the server with hundreds of requests at once
    urls = ([_plex_resized(srv, u, w)] if srv.kind == "plex" and w and "/library/" in u else []) + [u]
    last = ""
    async with _img_slots:
        for attempt, url in enumerate(urls + [u]):
            try:
                r = await _img_client.get(url)
                if r.status_code == 200 and r.content:
                    return Response(r.content, media_type=r.headers.get("content-type", "image/jpeg"),
                                    headers={"Cache-Control": "max-age=86400"})
                last = f"error {r.status_code}"
            except httpx.HTTPError as e:
                last = type(e).__name__
            await asyncio.sleep(0.5 * (attempt + 1))
    path = u.split("?")[0].replace(srv.url, "")
    log.warning("Couldn't get artwork %s from %s (%s)", path, srv.name, last)
    raise HTTPException(502, "image not available")


BG_DIR = config.CONFIG_DIR / "backgrounds"


def _save_background(data: bytes) -> dict:
    """Keep a picture for menu backgrounds: checked, turned into a JPEG, at most 1920 px wide."""
    import hashlib

    from PIL import Image, UnidentifiedImageError

    try:
        im = Image.open(io.BytesIO(data))
        im.load()
    except (UnidentifiedImageError, OSError):
        raise HTTPException(400, "That isn't a picture DVD Maker can read (JPEG, PNG, WebP or GIF).")
    im = im.convert("RGB")
    im.thumbnail((1920, 1920))
    BG_DIR.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha1(data).hexdigest()[:16] + ".jpg"
    im.save(BG_DIR / name, quality=92)
    return {"path": str(BG_DIR / name), "view": f"/api/backgrounds/{name}"}


@app.get("/api/servers/{server_id}/items/{item_id}/artwork")
async def artwork(server_id: str, item_id: str):
    """Backgrounds and posters to choose from for a title."""
    srv = next((x for x in config.load().servers if x.id == server_id), None)
    if not srv:
        raise HTTPException(404, "no such server")
    client = _client(srv)
    try:
        it = await client.item(item_id)  # an episode or season: the show's artwork
        if it.kind == "episode" and it.grandparent_id:
            item_id = it.grandparent_id
        elif it.kind == "season" and it.parent_id:
            item_id = it.parent_id
    except Exception:
        pass
    try:
        arts = await client.artwork(item_id)
    except Exception as e:
        raise HTTPException(502, f"Couldn't get artwork: {e}")
    seen, out = set(), []
    for a in arts:
        if a["url"] in seen:
            continue
        seen.add(a["url"])
        a["view"] = f"/api/img?u={quote(a['url'], safe='')}" if a["url"].startswith(srv.url) else a["url"]
        out.append(a)
    return out


class PictureLink(BaseModel):
    url: str


@app.post("/api/backgrounds/link")
async def background_from_link(req: PictureLink):
    """Download a picture (from a link, or a server's artwork) to use as a menu background."""
    import httpx

    if not req.url.startswith(("http://", "https://")):
        raise HTTPException(400, "Use a link that starts with http:// or https://")
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True,
                                     headers={"User-Agent": "Mozilla/5.0 (DVD Maker)"}) as c:
            r = await c.get(req.url)
    except Exception as e:
        raise HTTPException(400, f"Couldn't download that link: {e}")
    if r.status_code != 200:
        raise HTTPException(400, f"Couldn't download that link (error {r.status_code}).")
    if len(r.content) > 40 << 20:
        raise HTTPException(400, "That picture is too big (over 40 MB).")
    return _save_background(r.content)


@app.post("/api/backgrounds/upload")
async def background_upload(request: Request):
    """Upload a picture from your computer or phone (the file is the request body)."""
    data = await request.body()
    if not data:
        raise HTTPException(400, "No picture was sent.")
    if len(data) > 40 << 20:
        raise HTTPException(400, "That picture is too big (over 40 MB).")
    return _save_background(data)


@app.get("/api/logs")
def get_logs(lines: int = 500):
    return {"lines": logs.recent(max(50, min(lines, 5000)))}


@app.get("/api/logs/download")
def download_logs():
    f = logs.file()
    if not f or not f.exists():
        raise HTTPException(404, "no log file yet")
    return FileResponse(f, media_type="text/plain", filename="dvdmaker.log")


@app.get("/api/jobs/{job_id}/log")
def job_log(job_id: str):
    return {"lines": logs.job_lines(job_id)}


MUSIC_DIR = config.CONFIG_DIR / "music"


@app.post("/api/music/upload")
async def music_upload(request: Request, name: str = "music"):
    """Upload menu music (MP3, M4A, FLAC, WAV...). Checked with ffprobe; kept in /config/music."""
    import hashlib
    import subprocess

    data = await request.body()
    if not data:
        raise HTTPException(400, "No file was sent.")
    if len(data) > 100 << 20:
        raise HTTPException(400, "That file is too big (over 100 MB).")
    MUSIC_DIR.mkdir(parents=True, exist_ok=True)
    ext = (Path(name).suffix or ".audio").lower()[:6]
    f = MUSIC_DIR / (hashlib.sha1(data).hexdigest()[:16] + ext)
    f.write_bytes(data)
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_name",
                        "-of", "csv=p=0", str(f)], capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.strip():
        f.unlink(missing_ok=True)
        raise HTTPException(400, "That isn't a sound file DVD Maker can play.")
    log.info("Menu music uploaded: %s", name)
    return {"path": str(f), "name": name}


@app.get("/api/backgrounds/{name}")
def background_file(name: str):
    f = BG_DIR / Path(name).name
    if not f.exists():
        raise HTTPException(404, "no such picture")
    return FileResponse(f, media_type="image/jpeg")


_cpu_prev = [0, 0]


@app.get("/api/stats")
def stats():
    """CPU, RAM and GPU use for the status bar."""
    out = {"cpu": None, "ram_used_gb": None, "ram_total_gb": None, "gpu": None}
    try:
        vals = [int(v) for v in open("/proc/stat").readline().split()[1:]]
        idle, total = vals[3] + vals[4], sum(vals)
        d_idle, d_total = idle - _cpu_prev[0], total - _cpu_prev[1]
        _cpu_prev[:] = [idle, total]
        out["cpu"] = round(100 * (1 - d_idle / d_total), 1) if d_total > 0 else 0.0
        mem = {l.split(":")[0]: int(l.split()[1]) for l in open("/proc/meminfo")}
        out["ram_total_gb"] = round(mem["MemTotal"] / 1048576, 1)
        out["ram_used_gb"] = round((mem["MemTotal"] - mem["MemAvailable"]) / 1048576, 1)
    except (OSError, KeyError, ValueError):
        pass
    import shutil
    import subprocess

    if shutil.which("nvidia-smi"):
        try:
            r = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu",
                                "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5)
            u, mu, mt, t = [x.strip() for x in r.stdout.splitlines()[0].split(",")]
            out["gpu"] = {"util": float(u), "mem_used_gb": round(float(mu) / 1024, 1),
                          "mem_total_gb": round(float(mt) / 1024, 1), "temp": float(t)}
        except Exception:
            pass
    return out


# ---------------------------------------------------------------- menu designer


class DesignLoad(BaseModel):
    server_id: Optional[str] = None
    item_id: Optional[str] = None
    season: Optional[int] = None
    entries: Optional[List[dict]] = None  # a mix: [{"server_id", "id"}]
    title: Optional[str] = None
    features: bool = False  # the entries are movies for a double feature


_design_cache: Dict[str, DiscContent] = {}


@app.post("/api/design/content", response_model=DiscContent)
async def design_content(req: DesignLoad):
    """Download a title's artwork once, for previewing designs with it."""
    from dvdmaker.media.content import movie_content, season_contents

    s = config.load()
    if req.entries:
        from dvdmaker.media.content import entries_content

        key = ("features:" if req.features else "mix:") + ",".join(f"{e.get('server_id')}:{e['id']}" for e in req.entries)
        if key not in _design_cache:
            clients = {x.id: _client(x) for x in s.servers}
            try:
                c = await entries_content(clients, [(e.get("server_id") or s.servers[0].id, e["id"]) for e in req.entries[:24]],
                                          config.WORK_DIR / "art" / ("mix-" + uuid.uuid4().hex[:8]), s.path_mappings,
                                          title=req.title or ("" if req.features else "Mix"), mix=not req.features,
                                          scene_every=s.scene_every * 60, features=req.features)
            except FileNotFoundError as e:
                raise HTTPException(404, str(e))
            _design_cache[key] = c
        c = _design_cache[key].model_copy(update={"title": req.title or _design_cache[key].title})
        return c
    key = f"{req.server_id}:{req.item_id}:{req.season}"
    if key in _design_cache:
        return _design_cache[key]
    srv = next((x for x in s.servers if x.id == req.server_id), s.servers[0] if s.servers else None)
    if not srv:
        raise HTTPException(400, "connect a media server first")
    server = _client(srv)
    it = await server.item(req.item_id)
    folder = config.WORK_DIR / "art" / _slug(f"{it.name}-{it.year or ''}-{req.season or ''}")
    try:
        if it.kind == "series":
            season = req.season
            if season is None:
                seasons = sorted((x.index for x in await server.children(it.id) if x.kind == "season" and x.index is not None))
                season = next((n for n in seasons if n > 0), seasons[0] if seasons else 1)
            contents, _ = await season_contents(server, it.id, season, folder, s.path_mappings,
                                                scene_every=s.scene_every * 60)
            c = contents[0]
        else:
            c = await movie_content(server, it.id, folder, s.path_mappings, scene_every=s.scene_every * 60)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    if len(c.audio_tracks) < 2 and not c.subtitle_tracks:
        from dvdmaker.models import Track
        c.subtitle_tracks = [Track(lang="en", label="English")]  # so the Audio & Subtitles page can be previewed
    _design_cache[key] = c
    return c


# ---------------------------------------------------------------- storage


@app.get("/api/storage")
def storage():
    import shutil as sh

    out = {}
    for name, path in (("work", config.WORK_DIR), ("output", config.OUTPUT_DIR)):
        try:
            u = sh.disk_usage(path)
            out[name] = {"path": str(path), "free_gb": round(u.free / 1e9, 1), "total_gb": round(u.total / 1e9, 1)}
        except OSError:
            out[name] = None
    out["images"] = len(list(config.OUTPUT_DIR.glob("*.iso")))
    return out


@app.post("/api/storage/clean")
def clean(all_images: bool = False):
    import shutil as sh

    keep = config.load().keep_images_days * 86400
    removed = 0
    for iso in config.OUTPUT_DIR.glob("*.iso"):
        if all_images or time.time() - iso.stat().st_mtime > keep:
            iso.unlink(missing_ok=True)
            removed += 1
    busy = {j.id for j in _jobs.values() if j.state not in ("done", "failed")}
    if not busy:
        for d in config.WORK_DIR.iterdir() if config.WORK_DIR.exists() else []:
            if d.is_dir() and d.name != "art":
                sh.rmtree(d, ignore_errors=True)
    return {"removed_images": removed}


@app.post("/api/notify/test")
def notify_test():
    s = config.load()
    if not s.apprise_url:
        raise HTTPException(400, "add a notification URL first")
    old = s.notify_on
    ok = notify.send(old[0] if old else "done", "DVD Maker", "Test notification: it works.")
    if not ok:
        raise HTTPException(400, "sending failed; check the URL")
    return {"ok": True}


# ---------------------------------------------------------------- automation


_seen_file = config.CONFIG_DIR / "watched.json"


def _watch_loop():
    import asyncio
    import json as js

    while True:
        time.sleep(120)
        try:
            s = config.load()
            if s.keep_images_days:
                clean()
            if not (s.watch_enabled and s.watch_collection and s.servers):
                continue
            seen = set(js.loads(_seen_file.read_text())) if _seen_file.exists() else set()
            for srv in s.servers:
                items = asyncio.run(_client(srv).collection_items(s.watch_collection))
                for it in items:
                    key = f"{srv.id}:{it.id}"
                    if key in seen or it.kind not in ("movie", "video", "season"):
                        continue
                    seen.add(key)
                    req = MakeRequest(server_id=srv.id, title=it.parent_name or it.name,
                                      item_id=it.parent_id if it.kind == "season" else it.id,
                                      season=it.index if it.kind == "season" else None,
                                      template=s.template_tv if it.kind == "season" else s.template_movie,
                                      disc_type=DiscType(s.disc_type), priority=Priority(s.priority),
                                      menu={"standard": s.standard,
                                            "behaviour": {"on_insert": s.on_insert, "after_title": s.after_title}})
                    job = make(req)
                    job.auto = True
            _seen_file.write_text(js.dumps(sorted(seen)))
        except Exception:
            pass


@app.on_event("startup")
def _start_background():
    import platform

    log.info("DVD Maker started (Python %s)", platform.python_version())
    try:
        hw = detect()
        log.info("Video encoding available: %s (best: %s)%s", ", ".join(e.value for e in hw.encoders), hw.best.value,
                 f" · NVIDIA: {hw.nvidia_name}" if hw.nvidia_name else "")
        drives = burn.drives()
        log.info("DVD drives: %s", ", ".join(f"{d.device} ({d.generic or 'no sg'}) {d.vendor} {d.model}".strip()
                                             for d in drives) or "none found")
    except Exception as e:
        log.warning("Couldn't check hardware at startup: %s", e)
    threading.Thread(target=_watch_loop, daemon=True).start()


# ---------------------------------------------------------------- disc planner


class PlanSeason(BaseModel):
    server_id: Optional[str] = None
    item_id: str
    season: Optional[int] = None
    disc_type: DiscType = DiscType.DVD5
    priority: Priority = Priority.BALANCED


@app.post("/api/plan/item")
async def plan_item(req: PlanSeason):
    """What's in a movie or a season, and a suggested split into discs."""
    s = config.load()
    srv = next((x for x in s.servers if x.id == req.server_id), s.servers[0] if s.servers else None)
    if not srv:
        raise HTTPException(400, "connect a media server first")
    server = _client(srv)
    it = await server.item(req.item_id)
    if it.kind == "series":
        seasons = [x for x in await server.children(it.id) if x.kind == "season"]
        season = next((x for x in seasons if x.index == req.season), None) or (seasons[0] if seasons else None)
        if not season:
            raise HTTPException(404, "no seasons found")
        eps = sorted([e for e in await server.children(season.id) if e.kind == "episode"], key=lambda e: e.index or 0)
        entries = [{"server_id": srv.id, "id": e.id, "name": e.name, "show": it.name, "season": season.index,
                    "number": e.index, "duration": e.duration, "thumb": e.images.get("thumb"), "kind": "episode"} for e in eps]
        title, subtitle = it.name, season.name or f"Season {season.index}"
    else:
        entries = [{"server_id": srv.id, "id": it.id, "name": it.name, "show": None, "season": None, "number": None,
                    "duration": it.duration, "thumb": it.images.get("poster"), "kind": "movie",
                    "year": it.year}]
        title, subtitle = it.name, str(it.year) if it.year else None
    p = plan([e["duration"] or 2700 for e in entries], req.disc_type, req.priority)
    tracks = await _tracks(server, [e["id"] for e in entries[:1]])
    return {**tracks, "title": title, "subtitle": subtitle, "kind": "season" if it.kind == "series" else "movie",
            "entries": entries, "discs": [d.titles for d in p.discs]}


def _norm_lang(code: str) -> str:
    code = (code or "und").lower()
    return {"en": "eng", "es": "spa", "fr": "fre", "fra": "fre", "de": "ger", "deu": "ger", "it": "ita", "ja": "jpn",
            "pt": "por", "zh": "chi", "zho": "chi", "ko": "kor", "ru": "rus"}.get(code, code)


async def _tracks(server, ids: List[str]) -> dict:
    """The audio and subtitle languages found in these titles (one entry per language)."""
    audio, subs = {}, {}
    for iid in ids:
        it = await server.item(iid)
        for a in it.audio:
            audio.setdefault(_norm_lang(a.lang), {"lang": _norm_lang(a.lang), "channels": a.channels})
        for t in it.subtitles:
            subs.setdefault(_norm_lang(t.lang), {"lang": _norm_lang(t.lang)})
    return {"audio": list(audio.values()), "subs": list(subs.values())}


class TrackRequest(BaseModel):
    entries: List[dict]


@app.post("/api/tracks")
async def tracks(req: TrackRequest):
    s = config.load()
    out = {"audio": {}, "subs": {}}
    for sv in s.servers:
        ids = [e["id"] for e in req.entries if (e.get("server_id") or s.servers[0].id) == sv.id][:24]
        if ids:
            t = await _tracks(_client(sv), ids)
            for k in ("audio", "subs"):
                for x in t[k]:
                    out[k].setdefault(x["lang"], x)
    return {k: list(v.values()) for k, v in out.items()}


class BuildDisc(BaseModel):
    label: str = ""
    entries: List[dict]  # {"server_id", "id"}


class BuildRequest(BaseModel):
    kind: str = "season"  # season | movie | mix | features (2-4 movies, each with its own menu)
    title: str = ""
    subtitle: Optional[str] = None
    discs: List[BuildDisc]
    template: str = "classic"
    menu: dict = {}
    disc_type: DiscType = DiscType.DVD5
    subtitles: bool = True
    audio_langs: Optional[List[str]] = None     # the languages ticked in the planner
    subtitle_langs: Optional[List[str]] = None  # empty list = no subtitles
    test: bool = False  # a short test disc: the same menus, the first minute of each title


TEST_SECONDS = 60

import queue as _queue

_build_q: "_queue.Queue" = _queue.Queue()  # one disc encodes at a time, in order


def _build_worker():
    while True:
        job, req, n = _build_q.get()
        try:
            _logged(job, _run_build, job, req, n)
        except Exception:
            pass
        finally:
            _build_q.task_done()


threading.Thread(target=_build_worker, daemon=True).start()


def _run_build(job: Job, req: BuildRequest, n: int):
    import asyncio

    from dvdmaker.media.content import entries_content
    from dvdmaker.pipeline import build_disc
    from dvdmaker.encode.hardware import Encoder

    disc = req.discs[n - 1]
    if job.state == "cancelled":
        return
    if True:
        try:
            s = config.load()
            clients = {x.id: _client(x) for x in s.servers}
            job.state, job.stage = "menus", "Downloading artwork"
            name = _slug(disc.label or f"{req.title} d{n}") + ("-test" if req.test else "")
            c = asyncio.run(entries_content(clients, [(e.get("server_id") or s.servers[0].id, e["id"]) for e in disc.entries],
                                            config.WORK_DIR / "art" / name, s.path_mappings,
                                            title=req.title or None, subtitle=req.subtitle, disc_index=n,
                                            disc_count=len(req.discs), mix=req.kind == "mix",
                                            scene_every=s.scene_every * 60, features=req.kind == "features"))
            spec = resolve_spec(req.template, req.menu)

            def progress(stage, frac):
                if job.state == "cancelled":
                    raise RuntimeError("cancelled")
                _set_progress(job, stage, frac)
                job.state = "encoding" if stage.startswith("Encoding") else "authoring"

            iso = config.OUTPUT_DIR / f"{name}.iso"
            a_langs = req.audio_langs if req.audio_langs else s.audio_langs
            s_langs = req.subtitle_langs if req.subtitle_langs is not None else s.subtitle_langs
            build_disc(c, spec, config.WORK_DIR / name, iso, req.disc_type, progress=progress, label=disc.label or None,
                       encoder=_encoder_choice(s),
                       max_audio_tracks=len(req.audio_langs) if req.audio_langs else s.max_audio, audio_langs=a_langs,
                       max_subtitles=(len(s_langs) if req.subtitle_langs is not None else s.max_subtitles) if req.subtitles else 0,
                       subtitle_langs=s_langs, test_seconds=TEST_SECONDS if req.test else None)
            job.iso = str(iso)
            job.discs = [{"name": disc.label or f"Disc {n}", "iso": str(iso), "titles": len(c.titles)}]
            try:  # printable disc label and case cover, from the same artwork
                from dvdmaker import labels
                labels.make(iso, c, spec, disc.label or None)
            except Exception as e:
                log.warning("Couldn't make the printable label and cover: %s", e)
            job.state, job.stage, job.progress = "done", "Ready", 1.0
            if req.test:
                job.note = (f"Test disc ready: the same menus, with the first {TEST_SECONDS} seconds of each title. "
                            "Burn it (a rewritable disc is ideal) and try every button in your player.")
            notify.send("insert", "Test disc ready" if req.test else "Disc image ready",
                        f"{job.title}: put a blank disc in the drive and press Burn.")
        except Exception as e:
            if job.state == "cancelled":
                import shutil as sh
                sh.rmtree(config.WORK_DIR / _slug(disc.label or f"{req.title} d{n}"), ignore_errors=True)
                return
            job.state, job.error = "failed", str(e)[-1500:]
            notify.send("failed", "Disc build failed", f"{job.title}: {job.error[-300:]}")
            return
    if config.load().auto_burn and not req.test:  # a test disc is only burned when you press Burn
        threading.Thread(target=_auto_burn, args=(job,), daemon=True).start()


@app.post("/api/build", response_model=List[Job])
def build(req: BuildRequest):
    if not req.discs or not all(d.entries for d in req.discs):
        raise HTTPException(400, "every disc needs at least one title")
    jobs = []
    for n, d in enumerate(req.discs, start=1):
        if req.test and n > 1:
            break  # a test disc is made from the first disc of the plan
        first = d.entries[0]
        job = Job(id=uuid.uuid4().hex[:10], created=time.time() - n * 0.001, test=req.test,
                  title=("Test disc · " if req.test else "") + (d.label or f"{req.title} disc {n}"),
                  server_id=first.get("server_id"), item_id=first.get("id") if req.kind == "movie" else None,
                  stage="Waiting for its turn")
        _jobs[job.id] = job
        jobs.append(job)
        _build_q.put((job, req, n))
    return jobs


@app.get("/api/servers/{server_id}/items/{item_id}")
async def one_item(server_id: str, item_id: str):
    return (await _server(server_id).item(item_id)).model_dump()


@app.get("/api/servers/{server_id}/search")
async def search(server_id: str, q: str):
    """Movies and shows across the server's libraries whose title contains q."""
    found = await _server(server_id).find(q)
    return [x.model_dump() for x in found if x.kind in ("movie", "series", "video")][:20]


# ---------------------------------------------------------------- queue housekeeping


@app.delete("/api/jobs/{job_id}")
def remove_job(job_id: str):
    """Remove a finished job, cancel a waiting one, or stop one that is encoding."""
    job = _jobs.get(job_id)
    if not job:
        raise HTTPException(404, "no such job")
    if job.state in ("burning", "verifying"):
        raise HTTPException(409, "a burn can't be stopped safely once it has started")
    if job.state in ("done", "failed", "cancelled"):
        _jobs.pop(job_id, None)
        logs.forget(job_id)
        return {"removed": True}
    was_running = job.state in ("menus", "encoding", "authoring")
    job.state, job.stage = "cancelled", "Cancelled"
    if was_running:
        from dvdmaker.encode.run import stop_all
        stop_all()
    return {"cancelled": True}


@app.post("/api/jobs/clear")
def clear_jobs():
    for jid in [j.id for j in _jobs.values() if j.state in ("done", "failed", "cancelled")]:
        _jobs.pop(jid, None); logs.forget(jid)
    return {"ok": True}


@app.delete("/api/isos/{name}")
def delete_iso(name: str):
    iso = config.OUTPUT_DIR / Path(name).name
    if iso.suffix != ".iso" or not iso.exists():
        raise HTTPException(404, "no such disc image")
    if any(j.iso == str(iso) and j.state in ("burning", "verifying") for j in _jobs.values()):
        raise HTTPException(409, "that disc image is being burned")
    iso.unlink()
    from dvdmaker import discmap, labels
    discmap.remove(iso)
    labels.remove(iso)
    return {"ok": True}
