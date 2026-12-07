"""Phone / chat notifications through Apprise (ntfy, Discord, Pushover, Telegram, email...)."""

from __future__ import annotations

import logging

from dvdmaker import config

log = logging.getLogger("dvdmaker")


def send(event: str, title: str, body: str) -> bool:
    s = config.load()
    if not s.apprise_url or event not in s.notify_on:
        return False
    try:
        import apprise
    except ImportError:
        log.warning("apprise is not installed; notifications are off")
        return False
    a = apprise.Apprise()
    for url in s.apprise_url.split():
        a.add(url)
    return bool(a.notify(title=title, body=body))
