"""Notifications: failed power tasks, failed checks. Shown by the app's Notifications page.

Kept in memory (the last 200) and also written to the log, so nothing is lost silently.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from datetime import datetime, timezone

log = logging.getLogger("homelab")

LEVELS = ("info", "warning", "error")


class Notifications:
    def __init__(self, limit: int = 200) -> None:
        self._items: deque[dict] = deque(maxlen=limit)
        self._lock = threading.Lock()

    def add(self, level: str, message: str, machine_id: str | None = None) -> None:
        if level not in LEVELS:
            raise ValueError(f"unknown level {level!r}")
        entry = {
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "level": level,
            "machine_id": machine_id,
            "message": message,
        }
        with self._lock:
            self._items.append(entry)
        {"info": log.info, "warning": log.warning, "error": log.error}[level]("%s", message)

    def since(self, cutoff: datetime | None = None) -> list[dict]:
        """Newest first. With a cutoff, only entries at or after it."""
        with self._lock:
            items = list(self._items)
        if cutoff is not None:
            items = [i for i in items if datetime.fromisoformat(i["time"]) >= cutoff]
        return items[::-1]
