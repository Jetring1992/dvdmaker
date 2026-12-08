<p align="center"><img src="docs/icon.png" width="120" alt="DVD Maker logo"></p>

# DVD Maker

**The opposite of [ARM](https://github.com/automatic-ripping-machine/automatic-ripping-machine):** pick something in your Jellyfin, Plex or Emby library and get a DVD that plays in any DVD player, with a menu you designed.

> Status: beta. Library, disc planner, menu designer, queue, burning and logs all work; tested in CI and on a real Unraid server. Screenshots are [below](#screenshots).

## What it does

- **Library first.** Browse Jellyfin, Plex or Emby with posters; pick a movie, a season, a collection or home videos. A "To Burn" collection on your server can queue things automatically, and burned items get tagged.
- **Discs that play everywhere.** NTSC or PAL MPEG-2 at sane bitrates (≤ 8 Mbps), AC-3 audio, DVD-R friendly, 16:9 menus with a letterboxed highlight stream for old 4:3 TVs.
- **Proper film motion.** 23.976 fps sources get *soft pulldown* like commercial DVDs, instead of duplicated frames (`src/dvdmaker/encode/pulldown.py`).
- **Seasons split across discs**, balanced by runtime and a quality floor you pick (best picture / balanced / fewer discs).
- **Double features.** Put 2 to 4 movies on one disc: a poster menu (with a cinema-marquee template), each movie's own menu and scene selection, and Play All with an optional intermission card. Movies are ordered oldest first; change the order in the planner.
- **Mix discs** of episodes from different shows, and **scene marks** added through long movies and episodes, placed on shot changes.
- **GPU encoding where the hardware allows it:**

  | Hardware | Decode, HDR→SDR, resize | MPEG-2 encode |
  |---|---|---|
  | Intel iGPU 5th–14th gen (Broadwell → Raptor Lake), DG1 | GPU | **GPU** (`mpeg2_qsv`) |
  | NVIDIA | GPU (CUDA) | CPU, since NVENC can't encode MPEG-2 |
  | Intel Arc / Core Ultra, AMD, none | CPU | CPU |

  Everything runs in one pass, with no intermediate file.
- **Burn, verify, eject.** It reads every disc back and compares it with the image. Dual-layer blanks are detected: it asks before putting a single-layer image on one, suggests DVD-9 when one is loaded, and burns them gently.

## Menus

Every menu option is plain data (`MenuSpec`, `src/dvdmaker/menu/spec.py`), so the UI, the API and saved templates all use the same model. Every option stays inside what DVD players can actually do.

| Area | Options |
|---|---|
| **Templates** | Classic · Cinematic · Episode Grid · Poster Wall · Scrapbook (home videos) · Kids · Minimal · Retro. Each is just a starting point; every value below can be changed |
| **Pages** | Main · Episodes (paged, with thumbnails or as a list, 2–12 per page) · Scene Selection (chapter thumbnails, 2–12 per page) · Audio & Subtitles (only when there's a choice) |
| **Background** | Backdrop art · blurred poster · solid colour · your own picture · **motion** (a looping clip from the video) · dim · blur · vignette |
| **Title** | Clear-logo art or typed title · position (top-left, top-centre, centre, bottom-left) · size S–XL · 9 fonts · colour · shadow · subtitle line ("Season 2") · "Disc 1 of 3" · synopsis · your own line ("Merry Christmas from the Lees") |
| **Buttons** | Style: text colour change, underline, pill, box, arrow · vertical or horizontal · left/centre/right · font, size, colours for normal/highlight/pressed · UPPERCASE · rename any button |
| **Music** | Theme song from your media server · the motion clip's own sound · your own file · volume, fade, loop length |
| **Behaviour** | On insert: menu, play, or play all · after an episode: back to menu or straight to the next · idle timeout that starts Play All · remote **Menu** button returns to the menu page you left from |
| **Format** | NTSC/PAL · 16:9/4:3 · TV-safe-area guides |

Try it without a server:

```sh
dvdmaker preview content.json --template kids --out previews/
dvdmaker disc content.json --template cinematic --iso movie.iso
```

`content.json` is a `DiscContent` (`src/dvdmaker/models.py`): title, art paths, and the titles with their source files.

See [ROADMAP.md](ROADMAP.md) for what is coming, including Blu-ray.

## Screenshots

| Plan discs | Design menus |
|---|---|
| ![Disc Planner](docs/screenshots/planner.png) | ![Menu Designer](docs/screenshots/designer.png) |

## Install on Unraid

Search for **DVD Maker** in Community Applications. Until the listing is live, save
[`templates/dvdmaker.xml`](templates/dvdmaker.xml) to `/boot/config/plugins/dockerMan/templates-user/my-DVD-Maker.xml`
and add the container from **Docker → Add Container → Template**. You map:

- `/config`: settings, saved designs and uploaded menu pictures
- `/media`: your media share, **read-only**
- `/work`: scratch space, about 10–15 GB per disc; put it on cache/SSD
- `/output`: finished disc images (the template suggests `/mnt/user/media/DVD Images`)
- your drive: `/dev/sr0` **and** its `/dev/sg*` (run `lsscsi -g` on the Unraid console)
- `/dev/dri` for Intel Quick Sync, or `--runtime=nvidia` for NVIDIA

Docker Compose users: see `docker-compose.yml`.

## Development

```sh
pip install -e '.[dev]'
sh scripts/fetch_fonts.sh ./fonts && export DVDMAKER_FONT_DIR=$PWD/fonts
pytest                     # the end-to-end disc test needs ffmpeg, dvdauthor, spumux, genisoimage
dvdmaker serve             # web interface on :8080 (API docs at /docs)
```

Layout:

```
src/dvdmaker/
  menu/        spec (all options), templates, render (Pillow), author (spumux + dvdauthor navigation)
  encode/      hardware detection, ffmpeg command builder, soft pulldown, runner
  authoring/   dvdauthor XML + ISO; calculator / layer_break / pgs adapted from DVDCompress
  media/       Jellyfin + Emby, Plex, path mapping
  plan.py      split seasons across discs
  burn.py      drive detection, burn, verify, eject
  pipeline.py  content + menu spec → ISO
  api.py       HTTP API for the web UI
```

## Contributors

- **[Jetring1992](https://github.com/Jetring1992)**: creator and maintainer

## Credits

Bitrate budgeting, DVD-9 layer-break calculation and PGS subtitle conversion are adapted from [DVDCompress](https://github.com/hoveeman/DVDCompress) by Trent Hoverman (MIT). See `THIRD_PARTY_NOTICES.md`.

## License

MIT
