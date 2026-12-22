"""Remembers the Wake-on-LAN check (ethtool over SSH) for each box.

The check runs in the background, so the machine list never waits for SSH.
The last result is kept, so an offline machine still shows a disabled card.
A machine that cannot be checked (no SSH login, for example) is not blocked:
the problem is reported as a notification instead.
"""

from __future__ import annotations

import threading
import time
from typing import Callable

from .config import Machine
from .notifications import Notifications

CHECK_TTL_SECONDS = 600


class WolChecker:
    def __init__(
        self,
        check: Callable[[Machine], str],  # returns the Wake-on value, e.g. "g"; raises RuntimeError
        notifications: Notifications,
        ttl: float = CHECK_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        background: bool = True,
    ) -> None:
        self._check = check
        self._notifications = notifications
        self._ttl = ttl
        self._clock = clock
        self._background = background
        self._results: dict[str, dict] = {}  # machine id -> {"value", "error", "at"}
        self._running: set[str] = set()
        self._lock = threading.Lock()

    def problem(self, machine: Machine, online: bool) -> str | None:
        """The start problem for a box right now, or None if start is allowed."""
        if online and self._stale(machine.id):
            self._start(machine)
        result = self._results.get(machine.id)
        if result and result["value"] not in (None, "g"):
            return (
                f"Wake-on-LAN is off on the network card (ethtool reports Wake-on: {result['value']}). "
                "Turn it on, then the start button comes back."
            )
        return None

    def _stale(self, machine_id: str) -> bool:
        result = self._results.get(machine_id)
        return result is None or self._clock() - result["at"] > self._ttl

    def _start(self, machine: Machine) -> None:
        with self._lock:
            if machine.id in self._running:
                return
            self._running.add(machine.id)
        if self._background:
            threading.Thread(target=self.run, args=(machine,), daemon=True).start()
        else:
            self.run(machine)

    def run(self, machine: Machine) -> None:
        """Runs the check now and stores the result. Notifies when the result changes."""
        try:
            value, error = self._check(machine), None
        except RuntimeError as exc:
            value, error = None, str(exc)
        finally:
            with self._lock:
                self._running.discard(machine.id)
        previous = self._results.get(machine.id)
        self._results[machine.id] = {"value": value, "error": error, "at": self._clock()}

        if error is not None:
            if previous is None or previous.get("error") != error:
                self._notifications.add("warning", f"Could not run the Wake-on-LAN check on {machine.name}: {error}", machine.id)
        elif value != "g" and (previous is None or previous.get("value") != value):
            self._notifications.add("error", f"Wake-on-LAN is off on {machine.name} (Wake-on: {value}). Start is disabled.", machine.id)
        elif value == "g" and previous is not None and previous.get("value") not in (None, "g"):
            self._notifications.add("info", f"Wake-on-LAN is on again on {machine.name}.", machine.id)
