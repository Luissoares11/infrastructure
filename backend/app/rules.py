"""Decides which actions, warnings and problems a machine gets right now.

The rules follow backend.md: machine type first, then current status, then
whether the setup in machines.yaml makes each action possible. The backend
runs these checks on every request and never trusts the app.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .config import Machine

MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$")

PI_SHUTDOWN_WARNING = (
    "This is the machine that runs the backend. The app will lose its connection, "
    "and nothing can power it back on remotely: it needs a power cycle."
)
PI_REBOOT_WARNING = (
    "This reboots the machine that runs the backend. The backend and the app's "
    "connection are gone for a minute or two."
)


@dataclass(frozen=True)
class Problem:
    action: str
    message: str


@dataclass
class View:
    actions: list[str] = field(default_factory=list)
    warnings: dict[str, str] = field(default_factory=dict)
    problems: list[Problem] = field(default_factory=list)


def valid_mac(mac: str) -> bool:
    return bool(MAC_RE.match(mac))


def candidate_actions(machine_type: str, status: str) -> list[str]:
    """Actions the type and status allow, before checking setup."""
    if status == "unknown":
        return []
    if status == "offline":
        # Only boxes and VMs can be started. The Pi cannot start itself.
        return ["start"] if machine_type in ("boxes", "vm") else []
    return ["shutdown", "reboot"]


def evaluate(
    machine: Machine,
    status: str,
    running_vms: tuple[str, ...] = (),
    wol_problem: str | None = None,
) -> View:
    """wol_problem: the remembered Wake-on-LAN check result for a box, if it failed."""
    view = View()
    for action in candidate_actions(machine.type, status):
        problem = _setup_problem(machine, action)
        if problem is None and action == "start" and wol_problem:
            problem = wol_problem
        if problem:
            view.problems.append(Problem(action, problem))
            continue
        view.actions.append(action)
        warning = _warning(machine, action, running_vms)
        if warning:
            view.warnings[action] = warning
    return view


def _proxmox_problem(machine: Machine) -> str | None:
    if not machine.proxmox_node:
        return "Proxmox node is not set in machines.yaml."
    if machine.type == "vm" and machine.proxmox_vmid is None:
        return "Proxmox VM id is not set in machines.yaml."
    return None


def _setup_problem(machine: Machine, action: str) -> str | None:
    if action == "start":
        if machine.type == "vm":
            return _proxmox_problem(machine)
        # boxes: Wake-on-LAN, config layer
        if not machine.mac:
            return "Wake-on-LAN is not set up: no MAC address in machines.yaml."
        if not valid_mac(machine.mac):
            return "Wake-on-LAN is not set up: the MAC address in machines.yaml is not valid."
        if not machine.broadcast_ip:
            return "Wake-on-LAN is not set up: no broadcast address in machines.yaml."
        return None

    # shutdown / reboot
    if machine.type == "pi":
        return None  # local command
    if machine.type == "vm" or machine.proxmox_node:
        return _proxmox_problem(machine)
    # boxes over SSH
    if machine.ssh is None:
        return f"No SSH access is set up in machines.yaml, so the backend cannot {action} this machine."
    if machine.ssh_address is None:
        return "No IP address is set in machines.yaml, so the backend cannot reach this machine over SSH."
    return None


def _warning(machine: Machine, action: str, running_vms: tuple[str, ...]) -> str | None:
    if action == "start":
        return None

    parts: list[str] = []
    if machine.type == "pi":
        parts.append(PI_SHUTDOWN_WARNING if action == "shutdown" else PI_REBOOT_WARNING)
    elif machine.proxmox_node and machine.type != "vm":
        parts.append(_proxmox_warning(machine, action, running_vms))

    one_off = machine.shutdown_warning if action == "shutdown" else machine.reboot_warning
    if one_off:
        parts.append(one_off)

    return " ".join(parts) or None


def _proxmox_warning(machine: Machine, action: str, running_vms: tuple[str, ...]) -> str:
    if running_vms:
        vm_sentence = f"{len(running_vms)} VMs are running ({', '.join(running_vms)})."
    else:
        vm_sentence = "No VMs are known to be running."

    if action == "shutdown":
        return (
            f"This shuts down {machine.name}. {vm_sentence} They will all stop and be "
            "unreachable until the server is powered on again. It can only be powered on "
            "again with the wake page or the physical power button."
        )
    return (
        f"This reboots {machine.name}. {vm_sentence} They will be unreachable for a few minutes."
    )
