# Roadmap

## Next
- ~~Full web interface~~ (done: library, disc planner, menu designer, queue, logs, settings)
- ~~Subtitles on the disc~~ (done: text and PGS, up to 2 tracks)
- ~~Disc label field~~ (done)
- ~~Live system bar~~ (done)
- ~~Test disc~~ (done: the real menus with the first minute of each title)
- ~~Bad spots named by title and time in the disc check~~ (done)
- ~~Burn another copy~~ (done)

## Blu-ray
For people with a Blu-ray burner. Plays only in Blu-ray players.
- Disc sizes BD-25, BD-50, BD-66 (UHD), BD-100 and BD-128 (BDXL); `authoring/calculator.py` already budgets for them.
- Video: H.264 or HEVC, so NVIDIA (NVENC) and Intel encode it entirely on the GPU.
- Authoring with tsMuxeR (BDMV); straight copy when the source already fits Blu-ray rules.
- Menus: start with autoplay plus chapters; Blu-ray menus (HDMV/BD-J) are a larger project.
- Only offer Blu-ray sizes when the drive reports it can write them.

## Later
- Audio CDs from a music library.
- ~~Printable disc labels and case covers from the same artwork~~ (done)
- Community Applications listing.
