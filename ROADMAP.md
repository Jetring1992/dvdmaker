# Roadmap

## Next
- **Full web interface** matching the [UI demo](https://claude.ai/artifact/54sMgpQcQfx9sjvc2RY81o): library browser with posters, disc planner, menu designer with live preview (the engine and `/api/menu/preview` already exist), burn queue.
- **Subtitles on the disc**: SRT and PGS to DVD subpictures (`authoring/pgs.py` is already in the repo), selectable from the Audio & Subtitles menu.
- **Disc label** field (the name a computer shows for the disc).
- **Live system bar**: CPU, RAM, GPU use and temperature while encoding.
- **Test burn**: a 1-minute disc image with the real menus, to check a player before burning the whole thing.

## Blu-ray
For people with a Blu-ray burner. Plays only in Blu-ray players.
- Disc sizes BD-25, BD-50, BD-66 (UHD), BD-100 and BD-128 (BDXL); `authoring/calculator.py` already budgets for them.
- Video: H.264 or HEVC, so NVIDIA (NVENC) and Intel encode it entirely on the GPU.
- Authoring with tsMuxeR (BDMV); straight copy when the source already fits Blu-ray rules.
- Menus: start with autoplay plus chapters; Blu-ray menus (HDMV/BD-J) are a larger project.
- Only offer Blu-ray sizes when the drive reports it can write them.

## Later
- Audio CDs from a music library.
- Printable disc labels and case inserts from the same artwork.
- Community Applications listing.
