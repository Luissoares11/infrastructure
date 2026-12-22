"""Talks to the outside world: Wake-on-LAN, SSH, the Pi itself, reachability checks.

Kept apart from main.py so the API code can be tested with fakes.
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import threading

import psutil

from .config import Machine

WOL_PORT = 9
SSH_COMMANDS = {
    "shutdown": "sudo -n systemctl poweroff",
    "reboot": "sudo -n systemctl reboot",
}


def build_magic_packet(mac: str) -> bytes:
    mac_bytes = bytes.fromhex(mac.replace(":", "").replace("-", ""))
    if len(mac_bytes) != 6:
        raise ValueError("MAC address must be 6 bytes")
    return b"\xff" * 6 + mac_bytes * 16


def send_magic_packet(mac: str, broadcast_ip: str, port: int = WOL_PORT) -> None:
    packet = build_magic_packet(mac)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.sendto(packet, (broadcast_ip, port))


def is_online(machine: Machine) -> bool | None:
    """True/False from a reachability check, None if the machine has no address.

    Uses a TCP connect to the SSH port when SSH is set (works without root and
    where ICMP is blocked), otherwise a single ping.
    """
    addresses = [a for a in (machine.local_ip, machine.tailscale_ip) if a]
    if not addresses:
        return None
    for address in addresses:
        if machine.ssh:
            try:
                with socket.create_connection((address, machine.ssh.port), timeout=1):
                    return True
            except OSError:
                continue
        else:
            try:
                result = subprocess.run(
                    ["ping", "-c", "1", "-W", "1", address],
                    capture_output=True,
                    timeout=3,
                )
                if result.returncode == 0:
                    return True
            except (OSError, subprocess.TimeoutExpired):
                continue
    return False


def _ssh(machine: Machine, remote_command: str, timeout: float) -> str:
    """Runs one command over SSH (key login only: BatchMode). Returns stdout. Raises RuntimeError."""
    assert machine.ssh is not None and machine.ssh_address is not None
    target = f"{machine.ssh.user}@{machine.ssh_address}"
    command = [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=5",
        "-p", str(machine.ssh.port),
        target,
        remote_command,
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Could not reach {machine.name} over SSH.") from exc
    if result.returncode != 0:
        raise _SSHFailed(machine, result.stderr)
    return result.stdout


class _SSHFailed(RuntimeError):
    def __init__(self, machine: Machine, stderr: str) -> None:
        detail = stderr.strip().splitlines()[-1] if stderr.strip() else "no error text"
        super().__init__(f"SSH to {machine.name} failed: {detail}")


def ssh_power(machine: Machine, action: str) -> None:
    """Runs shutdown or reboot on a boxes machine over SSH. Raises RuntimeError on failure."""
    try:
        _ssh(machine, SSH_COMMANDS[action], timeout=30)
    except _SSHFailed:
        raise RuntimeError(f"The {action} command failed on {machine.name} over SSH.")


IFACE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,15}$")
WAKE_RE = re.compile(r"^\s*Wake-on:\s*(\S+)\s*$", re.MULTILINE)


def wake_on_lan_setting(machine: Machine) -> str:
    """Runs `ethtool <interface>` on the machine and returns its Wake-on value (e.g. "g").

    Raises RuntimeError if SSH fails or ethtool does not report Wake-on.
    """
    iface = machine.wol_interface or ""
    if not IFACE_RE.match(iface):
        raise RuntimeError(f"wol_interface for {machine.name} is missing or not a valid interface name.")
    output = _ssh(machine, f"ethtool {iface}", timeout=20)
    match = WAKE_RE.search(output)
    if match is None:
        raise RuntimeError(f"ethtool on {machine.name} did not report Wake-on for {iface}.")
    return match.group(1)


POWER_SOCKET_DEFAULT = "/run/homelab-power/power.sock"


def local_power(action: str, delay_seconds: float = 2.0) -> None:
    """Shuts down or reboots the Pi itself, after a short delay.

    The delay lets the HTTP response leave before the backend dies. The request
    goes to the host helper (host/homelab-power) over a Unix socket, because the
    backend runs in a container and cannot call the host's systemctl.
    """
    threading.Timer(delay_seconds, send_power_request, args=(action,)).start()


def send_power_request(action: str, socket_path: str | None = None) -> str:
    """Sends 'shutdown' or 'reboot' to the host helper. Returns the helper's reply."""
    path = socket_path or os.environ.get("POWER_SOCKET", POWER_SOCKET_DEFAULT)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(5)
        sock.connect(path)
        sock.sendall(action.encode())
        return sock.recv(64).decode().strip()


def local_metrics() -> dict:
    memory = psutil.virtual_memory()
    return {
        "cpu_percent": psutil.cpu_percent(interval=None),
        "ram_used_mb": int((memory.total - memory.available) / (1024 * 1024)),
        "ram_total_mb": int(memory.total / (1024 * 1024)),
    }
