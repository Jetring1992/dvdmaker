"""Run the command lists produced by ffmpeg.build_title_commands."""

from __future__ import annotations

import re
import subprocess
from typing import Callable, List, Optional

from dvdmaker.encode.pulldown import apply_pulldown

RUNNING: set = set()  # live ffmpeg processes, so a cancelled job can stop them


def stop_all() -> None:
    for proc in list(RUNNING):
        try:
            proc.terminate()
        except OSError:
            pass


_TIME = re.compile(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)")


def run_commands(cmds: List[List[str]], duration: float = 0.0,
                 progress: Optional[Callable[[float], None]] = None) -> None:
    import shlex
    import time

    from dvdmaker.logs import log

    for cmd in cmds:
        if cmd and cmd[0] == "#pulldown":
            log.info("Adding 3:2 pulldown flags (film plays at the right speed on NTSC players)")
            apply_pulldown(cmd[1])
            continue
        log.info("Running: %s", shlex.join(cmd)[:1500])
        t0 = time.time()
        proc = subprocess.Popen(cmd, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True,
                                bufsize=1, universal_newlines=True)
        RUNNING.add(proc)
        tail: List[str] = []
        assert proc.stderr is not None
        for line in proc.stderr:
            tail = (tail + [line])[-40:]
            m = _TIME.search(line)
            if m and progress and duration:
                t = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
                progress(min(1.0, t / duration))
        code = proc.wait()
        RUNNING.discard(proc)
        if code != 0:
            log.error("%s failed (exit %s):\n%s", cmd[0], code, "".join(tail).rstrip())
            raise RuntimeError(f"{cmd[0]} failed:\n{''.join(tail)}")
        log.info("%s finished in %.0f s", cmd[0], time.time() - t0)
