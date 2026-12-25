"""Loads machines.yaml into typed Machine objects."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

VALID_TYPES = ("boxes", "vm", "pi")
VALID_MODULES = ("docker",)

DEFAULT_WOL_TIMEOUT_SECONDS = 90
DEFAULT_WOL_TIMEOUT_MESSAGE = (
    "The machine did not come online. Wake-on-LAN may be disabled in the BIOS "
    "or on the network card."
)


class ConfigError(Exception):
    """machines.yaml is missing or invalid."""


@dataclass(frozen=True)
class SSHInfo:
    user: str
    port: int = 22


@dataclass(frozen=True)
class Machine:
    id: str
    name: str
    type: str
    local_ip: str | None = None
    tailscale_ip: str | None = None
    description: str = ""
    notes: tuple[str, ...] = ()
    mac: str | None = None
    broadcast_ip: str | None = None
    proxmox_node: str | None = None
    proxmox_vmid: int | None = None
    ssh: SSHInfo | None = None
    ssh_hint: str | None = None  # shown on a greyed-out SSH button when ssh is not set
    shutdown_warning: str | None = None
    reboot_warning: str | None = None
    wol_timeout_seconds: int = DEFAULT_WOL_TIMEOUT_SECONDS
    wol_timeout_message: str = DEFAULT_WOL_TIMEOUT_MESSAGE
    # True only for the machine the backend itself runs on (the Pi in production).
    # Its CPU/RAM come from psutil, which reads whatever host runs the backend.
    runs_backend: bool = False
    # Network interface name for the ethtool Wake-on-LAN check over SSH, e.g. "eno1".
    wol_interface: str | None = None
    # Optional panels for what this machine runs, e.g. ("docker",). Empty means no modules.
    modules: tuple[str, ...] = ()
    # Docker containers (by name) shown and controllable on this machine. None means all.
    docker_containers: tuple[str, ...] | None = None

    @property
    def ssh_address(self) -> str | None:
        """Tailscale address if set, otherwise the local one (same rule as the app)."""
        return self.tailscale_ip or self.local_ip


def load_machines(path: Path) -> dict[str, Machine]:
    if not path.exists():
        raise ConfigError(f"Machines file not found: {path}")

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    entries = data.get("machines") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ConfigError("machines.yaml must contain a 'machines' list.")

    machines: dict[str, Machine] = {}
    for entry in entries:
        machine = _parse_machine(entry)
        if machine.id in machines:
            raise ConfigError(f"Duplicate machine id: {machine.id}")
        machines[machine.id] = machine
    return machines


def _opt_str(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        # YAML reads unquoted MACs like 00:11:22:33:44:55 as numbers. Quote them.
        raise ConfigError(f"Expected text, got {value!r}. Quote values such as MAC addresses.")
    return value


def _parse_machine(entry: Any) -> Machine:
    if not isinstance(entry, dict):
        raise ConfigError("Each machine must be a mapping.")

    for key in ("id", "name", "type"):
        if key not in entry:
            raise ConfigError(f"Machine is missing '{key}'.")

    machine_type = str(entry["type"])
    if machine_type not in VALID_TYPES:
        raise ConfigError(f"Machine '{entry['id']}' has unknown type '{machine_type}'.")

    ssh = None
    if entry.get("ssh"):
        raw = entry["ssh"]
        if "user" not in raw:
            raise ConfigError(f"Machine '{entry['id']}': ssh needs a 'user'.")
        ssh = SSHInfo(user=str(raw["user"]), port=int(raw.get("port", 22)))

    vmid = entry.get("proxmox_vmid")

    modules = tuple(str(m) for m in (entry.get("modules") or []))
    for module in modules:
        if module not in VALID_MODULES:
            raise ConfigError(f"Machine '{entry['id']}' has unknown module '{module}'.")

    docker_containers = None
    if entry.get("docker_containers") is not None:
        names = entry["docker_containers"]
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ConfigError(f"Machine '{entry['id']}': docker_containers must be a list of container names.")
        if "docker" not in modules:
            raise ConfigError(f"Machine '{entry['id']}': docker_containers needs modules: [docker].")
        docker_containers = tuple(names)

    return Machine(
        id=str(entry["id"]),
        name=str(entry["name"]),
        type=machine_type,
        local_ip=_opt_str(entry.get("local_ip")),
        tailscale_ip=_opt_str(entry.get("tailscale_ip")),
        description=str(entry.get("description") or ""),
        notes=tuple(str(n) for n in (entry.get("notes") or [])),
        mac=_opt_str(entry.get("mac")),
        broadcast_ip=_opt_str(entry.get("broadcast_ip")),
        proxmox_node=_opt_str(entry.get("proxmox_node")),
        proxmox_vmid=int(vmid) if vmid is not None else None,
        ssh=ssh,
        ssh_hint=_opt_str(entry.get("ssh_hint")),
        shutdown_warning=_opt_str(entry.get("shutdown_warning")),
        reboot_warning=_opt_str(entry.get("reboot_warning")),
        wol_timeout_seconds=int(entry.get("wol_timeout_seconds", DEFAULT_WOL_TIMEOUT_SECONDS)),
        wol_timeout_message=str(entry.get("wol_timeout_message", DEFAULT_WOL_TIMEOUT_MESSAGE)),
        runs_backend=bool(entry.get("runs_backend", False)),
        wol_interface=_opt_str(entry.get("wol_interface")),
        modules=modules,
        docker_containers=docker_containers,
    )
