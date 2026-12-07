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
    h = sub.add_parser("hardware", help="show which encoders this machine can use")
    h.set_defaults(fn=_hardware)
    args = p.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
