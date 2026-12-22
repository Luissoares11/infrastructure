"""Client for the Proxmox VE API: live state of the node and its VMs, plus power actions.

One call to /cluster/resources returns the node and every VM with CPU and RAM,
so a snapshot costs a single request. Snapshots are cached for a couple of
seconds so several clients polling at once do not hammer Proxmox.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any

import httpx

log = logging.getLogger("homelab.proxmox")

MB = 1024 * 1024


class ProxmoxUnavailable(Exception):
    """Proxmox could not be reached, or it failed or refused the read."""


class ProxmoxError(Exception):
    """Proxmox refused a power action. The message comes from Proxmox."""


@dataclass(frozen=True)
class NodeState:
    name: str
    online: bool
    cpu_percent: float | None
    ram_used_mb: int | None
    ram_total_mb: int | None


@dataclass(frozen=True)
class VmState:
    vmid: int
    node: str
    name: str
    status: str  # running, stopped, paused, ...
    cpu_percent: float | None  # share of the VM's own vCPUs
    ram_used_mb: int | None
    ram_total_mb: int | None


@dataclass(frozen=True)
class Snapshot:
    nodes: dict[str, NodeState]
    vms: dict[int, VmState]


def _mb(value: float | None) -> int | None:
    return int(value / MB) if value is not None else None


def _pct(fraction: float | None) -> float | None:
    # Proxmox reports CPU as a fraction (0.05 = 5%).
    return round(fraction * 100, 1) if fraction is not None else None


class ProxmoxAPI:
    def __init__(
        self,
        base_url: str,
        token_id: str,
        token_secret: str,
        *,
        verify_tls: bool = False,
        cache_seconds: float = 2.0,
        client: httpx.Client | None = None,
    ):
        self._client = client or httpx.Client(
            base_url=base_url.rstrip("/") + "/api2/json",
            headers={"Authorization": f"PVEAPIToken={token_id}={token_secret}"},
            verify=verify_tls,  # the node uses a self-signed certificate
            timeout=4.0,
        )
        self._ttl = cache_seconds
        self._lock = threading.Lock()
        self._cache: tuple[float, Snapshot | None, ProxmoxUnavailable | None] | None = None

    # --- reads -------------------------------------------------------------

    def snapshot(self) -> Snapshot:
        """Current state of every node and VM. Raises ProxmoxUnavailable if the API is down."""
        with self._lock:
            now = time.monotonic()
            if self._cache and now - self._cache[0] < self._ttl:
                _, snap, error = self._cache
            else:
                try:
                    snap, error = self._fetch(), None
                except ProxmoxUnavailable as exc:
                    snap, error = None, exc
                    log.warning("Proxmox unreachable: %s", exc)
                self._cache = (now, snap, error)
        if error is not None:
            raise error
        assert snap is not None
        return snap

    def _fetch(self) -> Snapshot:
        entries = self._get("/cluster/resources")
        nodes: dict[str, NodeState] = {}
        vms: dict[int, VmState] = {}
        for entry in entries:
            kind = entry.get("type")
            if kind == "node":
                name = entry["node"]
                nodes[name] = NodeState(
                    name=name,
                    online=entry.get("status") == "online",
                    cpu_percent=_pct(entry.get("cpu")),
                    ram_used_mb=_mb(entry.get("mem")),
                    ram_total_mb=_mb(entry.get("maxmem")),
                )
            elif kind == "qemu":
                vmid = int(entry["vmid"])
                vms[vmid] = VmState(
                    vmid=vmid,
                    node=entry["node"],
                    name=entry.get("name", f"VM {vmid}"),
                    status=entry.get("status", "unknown"),
                    cpu_percent=_pct(entry.get("cpu")),
                    ram_used_mb=_mb(entry.get("mem")),
                    ram_total_mb=_mb(entry.get("maxmem")),
                )
        return Snapshot(nodes=nodes, vms=vms)

    def _get(self, path: str) -> list[dict[str, Any]]:
        try:
            response = self._client.get(path)
        except httpx.HTTPError as exc:
            raise ProxmoxUnavailable(str(exc)) from exc
        if response.status_code != 200:
            raise ProxmoxUnavailable(f"GET {path} returned HTTP {response.status_code}")
        return response.json()["data"]

    # --- power actions -----------------------------------------------------

    def vm_power(self, node: str, vmid: int, action: str) -> str:
        """action: start, shutdown or reboot. Returns the Proxmox task id."""
        task = self._post(f"/nodes/{node}/qemu/{vmid}/status/{action}")
        self._invalidate()
        return task

    def task_status(self, node: str, upid: str) -> tuple[bool, str | None]:
        """Returns (finished, exitstatus). exitstatus is "OK" on success, else the error text."""
        try:
            response = self._client.get(f"/nodes/{node}/tasks/{upid}/status")
        except httpx.HTTPError as exc:
            raise ProxmoxUnavailable(str(exc)) from exc
        if response.status_code != 200:
            raise ProxmoxUnavailable(f"GET task status returned HTTP {response.status_code}")
        data = response.json().get("data") or {}
        if data.get("status") != "stopped":
            return False, None
        return True, data.get("exitstatus")

    def node_power(self, node: str, action: str) -> str:
        """action: shutdown or reboot."""
        task = self._post(f"/nodes/{node}/status", {"command": action})
        self._invalidate()
        return task

    def _post(self, path: str, data: dict[str, str] | None = None) -> str:
        try:
            response = self._client.post(path, data=data or {})
        except httpx.HTTPError as exc:
            raise ProxmoxUnavailable(str(exc)) from exc
        if 400 <= response.status_code < 500:
            raise ProxmoxError(f"Proxmox refused the request: {response.text.strip()}")
        if response.status_code != 200:
            raise ProxmoxUnavailable(f"POST {path} returned HTTP {response.status_code}")
        return response.json().get("data")

    def _invalidate(self) -> None:
        with self._lock:
            self._cache = None
