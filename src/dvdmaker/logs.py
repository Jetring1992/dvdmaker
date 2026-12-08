"""What happened, and when: one log file for the app, plus each job's own lines.

Anything logged from a job's thread is tagged with that job, so the Queue can show
a job's log and the Logs page shows everything."""

from __future__ import annotations

import logging
import threading
from collections import deque
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Deque, Dict, List, Optional

log = logging.getLogger("dvdmaker")
_local = threading.local()
_jobs: Dict[str, Deque[str]] = {}
_recent: Deque[str] = deque(maxlen=3000)
_file: Optional[Path] = None


class _Tag(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.job = getattr(_local, "job", None)
        title = getattr(_local, "title", None)
        record.tag = f"[{title}] " if title else ""
        return True


class _Memory(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        line = self.format(record)
        _recent.append(line)
        if getattr(record, "job", None):
            _jobs.setdefault(record.job, deque(maxlen=4000)).append(line)


def setup(folder: Path) -> None:
    global _file
    if log.handlers:
        return
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(tag)s%(message)s", "%Y-%m-%d %H:%M:%S")
    log.setLevel(logging.INFO)
    log.propagate = False
    log.addFilter(_Tag())
    mem = _Memory()
    mem.setFormatter(fmt)
    log.addHandler(mem)
    console = logging.StreamHandler()  # also shows in Unraid's container log
    console.setFormatter(fmt)
    log.addHandler(console)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        _file = folder / "dvdmaker.log"
        fh = RotatingFileHandler(_file, maxBytes=5 << 20, backupCount=3, encoding="utf-8")
        fh.setFormatter(fmt)
        log.addHandler(fh)
    except OSError:
        _file = None


def for_job(job_id: Optional[str], title: Optional[str] = None) -> None:
    """Tag everything logged from this thread with a job."""
    _local.job, _local.title = job_id, title


def job_lines(job_id: str) -> List[str]:
    return list(_jobs.get(job_id, []))


def forget(job_id: str) -> None:
    _jobs.pop(job_id, None)


def recent(lines: int = 500) -> List[str]:
    """The end of the log file (survives restarts), else what's in memory."""
    if _file and _file.exists():
        with open(_file, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 2_000_000))
            text = f.read().decode("utf-8", "replace")
        return text.splitlines()[-lines:]
    return list(_recent)[-lines:]


def file() -> Optional[Path]:
    return _file
