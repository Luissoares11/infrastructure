"""Newest desktop app release, read from the public GitHub repo's latest release.

The backend asks GitHub at most once per `ttl` seconds and serves the cached answer
in between, so the desktop apps never cause GitHub API calls of their own.
If GitHub cannot be reached, the last good answer is kept; with none, the caller
falls back to the hand-written release file.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import httpx

log = logging.getLogger("homelab.app_release")

GITHUB_API = "https://api.github.com"


@dataclass(frozen=True)
class Release:
    version: str
    download_url: str


class GitHubReleaseSource:
    def __init__(
        self,
        repo: str,
        *,
        ttl: float = 3600.0,
        client: httpx.Client | None = None,
        clock=time.monotonic,
    ) -> None:
        self._repo = repo
        self._ttl = ttl
        self._clock = clock
        self._client = client or httpx.Client(
            base_url=GITHUB_API,
            timeout=5.0,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "infrastructure-backend",
            },
        )
        self._cached: Release | None = None
        self._checked_at: float | None = None

    def latest(self) -> Release | None:
        """Returns the newest release, or None when unknown (never fetched, or GitHub failed)."""
        now = self._clock()
        if self._checked_at is None or now - self._checked_at >= self._ttl:
            self._checked_at = now  # back off on failure too, so GitHub is not hammered
            fresh = self._fetch()
            if fresh is not None:
                self._cached = fresh
        return self._cached

    def _fetch(self) -> Release | None:
        try:
            resp = self._client.get(f"/repos/{self._repo}/releases/latest")
        except httpx.HTTPError as exc:
            log.warning("could not reach GitHub for the app release: %s", exc)
            return None
        if resp.status_code == 404:
            return None  # no published release yet
        if resp.status_code != 200:
            log.warning("GitHub answered %s for the app release", resp.status_code)
            return None
        try:
            data = resp.json()
            tag = str(data["tag_name"])
            url = str(data["html_url"])
        except (ValueError, KeyError, TypeError):
            log.warning("unexpected GitHub release payload")
            return None
        return Release(version=tag.removeprefix("v"), download_url=url)
