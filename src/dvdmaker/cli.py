"""Command line: run the server, render menu previews, or build a demo disc."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _serve(args):
    import uvicorn

    uvicorn.run("dvdmaker.api:app", host=args.host, port=args.port)


def _preview(args):
    from dvdmaker.menu.render import MenuRenderer
    from dvdmaker.menu.spec import MenuSpec
    from dvdmaker.models import DiscContent

    content = DiscContent.model_validate_json(Path(args.content).read_text())
    spec = MenuSpec.model_validate_json(Path(args.spec).read_text()) if args.spec else MenuSpec.from_template(args.template)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    r = MenuRenderer(spec, content)
    for page in r.render_all():
        page.preview.save(out / f"{page.id}.png")
        print(out / f"{page.id}.png")


def _disc(args):
    from dvdmaker.menu.spec import MenuSpec
    from dvdmaker.models import DiscContent
    from dvdmaker.pipeline import build_disc

    content = DiscContent.model_validate_json(Path(args.content).read_text())
    spec = MenuSpec.model_validate_json(Path(args.spec).read_text()) if args.spec else MenuSpec.from_template(args.template)
    iso = build_disc(content, spec, args.work, args.iso, keep_workdir=args.keep,
                     progress=lambda stage, f: print(f"\r{stage}: {f:4.0%}   ", end="", file=sys.stderr))
    print(f"\n{iso}")


def _server_add(args):
    import uuid

    from dvdmaker import config

    s = config.load()
    s.servers = [x for x in s.servers if not (x.kind == args.kind and x.url.rstrip("/") == args.url.rstrip("/"))]
    s.servers.append(config.ServerConfig(id=uuid.uuid4().hex[:8], kind=args.kind, name=args.name or args.kind.title(),
                                         url=args.url.rstrip("/"), token=args.token))
    config.save(s)
    print(f"Saved {args.kind} server {args.url}. Testing the connection...")
    import asyncio

    from dvdmaker.api import _client

    print("Connected:", asyncio.run(_client(s.servers[-1]).ping()))


def _slug(text: str) -> str:
    return "".join(c if c.isalnum() else "-" for c in text).strip("-").lower()[:60] or "disc"


def _gallery(folder: Path, title: str, pages) -> Path:
    imgs = "\n".join(f'<figure><img src="{p}"><figcaption>{p[:-4]}</figcaption></figure>' for p in pages)
    html = (f"<!doctype html><meta charset=utf-8><title>{title} menus</title><style>body{{background:#0F1115;color:#E8EAED;"
            f"font-family:system-ui;margin:24px}}figure{{margin:0 0 24px}}img{{width:100%;max-width:854px;display:block;"
            f"border-radius:6px}}figcaption{{color:#9AA0AA;font-size:14px;margin-top:6px}}</style><h1>{title}</h1>{imgs}")
    (folder / "index.html").write_text(html)
    return folder / "index.html"


def _make(args):
    import asyncio

    from dvdmaker import config
    from dvdmaker.api import _client
    from dvdmaker.media.content import movie_content, season_contents
    from dvdmaker.menu.render import MenuRenderer
    from dvdmaker.menu.spec import MenuSpec
    from dvdmaker.models import DiscType
    from dvdmaker.pipeline import build_disc
    from dvdmaker.plan import Priority

    s = config.load()
    servers = [x for x in s.servers if not args.server or args.server in (x.id, x.name, x.kind)]
    if not servers:
        sys.exit("No media server saved yet. Run: dvdmaker server add plex http://SERVER:32400 YOUR_PLEX_TOKEN")
    server = _client(servers[0])
    spec = MenuSpec.model_validate_json(Path(args.spec).read_text()) if args.spec else MenuSpec.from_template(args.template)

    async def gather():
        found = await server.find(args.title, args.year)
        wanted = "series" if args.season is not None else None
        found = [f for f in found if (f.kind == wanted if wanted else f.kind in ("movie", "video", "series"))]
        if not found:
            sys.exit(f"Nothing called '{args.title}' found on {servers[0].name}.")
        it = found[0]
        if len(found) > 1:
            print("Using:", it.name, it.year or "", f"({it.kind})", "- other matches:",
                  ", ".join(f"{f.name} {f.year or ''}" for f in found[1:4]))
        folder = config.WORK_DIR / "art" / _slug(f"{it.name}-{it.year or ''}-{args.season or ''}")
        if it.kind == "series":
            if args.season is None:
                sys.exit(f"{it.name} is a TV show: add --season N")
            contents, p = await season_contents(server, it.id, args.season, folder, s.path_mappings,
                                                DiscType(args.disc_type), Priority(args.priority))
            for d in p.discs:
                print(f"  Disc: {len(d.titles)} episodes, {d.minutes:.0f} min, {d.video_kbps} kbps ({d.quality})")
            return contents
        return [await movie_content(server, it.id, folder, s.path_mappings)]

    contents = asyncio.run(gather())
    if args.disc:
        contents = [c for c in contents if c.disc_index == args.disc]
    for c in contents:
        name = _slug(f"{c.title} {c.subtitle or c.year or ''} d{c.disc_index}")
        art_found = [k for k in ("backdrop", "poster", "logo", "theme_song") if getattr(c, k)]
        print(f"{c.title} {c.subtitle or ''} disc {c.disc_index}/{c.disc_count}: {len(c.titles)} title(s); "
              f"from the server: {', '.join(art_found) or 'no artwork'}")
        if args.preview:
            out = config.OUTPUT_DIR / "previews" / name
            out.mkdir(parents=True, exist_ok=True)
            pages = []
            for page in MenuRenderer(spec, c).render_all():
                page.preview.save(out / f"{page.id}.png")
                pages.append(f"{page.id}.png")
            g = _gallery(out, f"{c.title} {c.subtitle or ''} · disc {c.disc_index}", pages)
            print(f"  Menu previews: http://<your-server>:<port>/files/previews/{name}/index.html  ({g})")
            continue
        iso = config.OUTPUT_DIR / f"{name}.iso"
        build_disc(c, spec, config.WORK_DIR / name, iso, DiscType(args.disc_type),
                   progress=lambda stage, f: print(f"\r  {stage}: {f:4.0%}      ", end="", file=sys.stderr))
        print(f"\n  Disc image: {iso}")


def _hardware(_args):
    from dvdmaker.encode.hardware import detect

    hw = detect()
    print(json.dumps({"encoders": [e.value for e in hw.encoders], "best": hw.best.value, "notes": hw.notes}, indent=2))


def main(argv=None):
    p = argparse.ArgumentParser(prog="dvdmaker")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the web app")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=8080)
    s.set_defaults(fn=_serve)
    for name, fn, helptext in (("preview", _preview, "render menu pages to PNG"),
                               ("disc", _disc, "build a DVD image (ISO)")):
        q = sub.add_parser(name, help=helptext)
        q.add_argument("content", help="DiscContent JSON file")
        q.add_argument("--spec", help="MenuSpec JSON file")
        q.add_argument("--template", default="classic")
        if name == "preview":
            q.add_argument("--out", default="previews")
        else:
            q.add_argument("--iso", default="disc.iso")
            q.add_argument("--work", default="work")
            q.add_argument("--keep", action="store_true", help="keep intermediate files")
        q.set_defaults(fn=fn)
    sv = sub.add_parser("server", help="save a media server")
    svs = sv.add_subparsers(dest="action", required=True)
    add = svs.add_parser("add", help="save a Plex, Jellyfin or Emby server")
    add.add_argument("kind", choices=["plex", "jellyfin", "emby"])
    add.add_argument("url", help="e.g. http://192.168.1.10:32400")
    add.add_argument("token", help="Plex token, or Jellyfin/Emby API key")
    add.add_argument("--name")
    add.set_defaults(fn=_server_add)
    mk = sub.add_parser("make", help="build disc images for a movie or a TV season from your media server")
    mk.add_argument("title")
    mk.add_argument("--season", type=int, help="season number, for TV shows")
    mk.add_argument("--year", type=int)
    mk.add_argument("--template", default="classic")
    mk.add_argument("--spec", help="MenuSpec JSON file (overrides --template)")
    mk.add_argument("--disc-type", default="dvd5", choices=["dvd5", "dvd9"])
    mk.add_argument("--priority", default="balanced", choices=["best", "balanced", "fewer"])
    mk.add_argument("--disc", type=int, help="only this disc of a multi-disc season")
    mk.add_argument("--preview", action="store_true", help="only render the menus (fast), don't encode")
    mk.add_argument("--server", help="server id/name/kind, if you saved more than one")
    mk.set_defaults(fn=_make)
    h = sub.add_parser("hardware", help="show which encoders this machine can use")
    h.set_defaults(fn=_hardware)
    args = p.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
