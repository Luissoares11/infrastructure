"""Docker containers module: lists and controls a machine's containers over SSH.

The backend connects to the Docker daemon of the machine through the Docker SDK's SSH
transport (`ssh://user@address:port`), so the daemon's socket is never exposed on the network.
The SSH login needs a key the backend can use without a password, and the machine's host key
must already be in the backend's known_hosts file (unknown hosts are rejected).
"""

from __future__ import annotations

import concurrent.futures
import re
import socket
from typing import Any, Callable

from .config import Machine

CONNECT_TIMEOUT_SECONDS = 3  # TCP reachability check before opening SSH
OPEN_TIMEOUT_SECONDS = 10  # whole SSH + Docker handshake
REQUEST_TIMEOUT_SECONDS = 8  # each Docker API call
CONTAINER_ACTIONS = ("start", "stop", "restart")
CONTAINER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")

_opener = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="docker-open")


class DockerUnavailable(Exception):
    """The machine's Docker daemon could not be reached. The message says why."""


class ContainerHidden(Exception):
    """The container is missing, or not in the machine's docker_containers list. Answered as 404."""


class DockerModule:
    """Talks to the Docker daemon of a machine. Tests pass their own `open_client`."""

    def __init__(self, open_client: Callable[[Machine], Any] | None = None):
        self._open = open_client or _open_ssh_client

    def containers(self, machine: Machine) -> list[dict]:
        client = self._client(machine)
        try:
            items = client.containers.list(all=True)
            return [_describe(c) for c in items if _shown(machine, c)]
        except Exception as exc:
            raise DockerUnavailable(f"Docker on {machine.name} did not answer: {exc}") from exc
        finally:
            _close(client)

    def action(self, machine: Machine, container_id: str, action: str) -> None:
        if action not in CONTAINER_ACTIONS:
            raise ValueError(f"unknown container action {action!r}")
        client = self._client(machine)
        try:
            container = _lookup(client, machine, container_id)
            getattr(container, action)()
        except (ContainerHidden, DockerUnavailable):
            raise
        except Exception as exc:
            raise DockerUnavailable(f"{action} failed on {machine.name}: {exc}") from exc
        finally:
            _close(client)

    def logs(self, machine: Machine, container_id: str, tail: int) -> str:
        client = self._client(machine)
        try:
            container = _lookup(client, machine, container_id)
            raw = container.logs(tail=tail, timestamps=True)
            return raw.decode("utf-8", errors="replace")
        except (ContainerHidden, DockerUnavailable):
            raise
        except Exception as exc:
            raise DockerUnavailable(f"Logs could not be read on {machine.name}: {exc}") from exc
        finally:
            _close(client)

    def _client(self, machine: Machine) -> Any:
        try:
            future = _opener.submit(self._open, machine)
            return future.result(timeout=OPEN_TIMEOUT_SECONDS)
        except concurrent.futures.TimeoutError as exc:
            raise DockerUnavailable(f"Docker on {machine.name} did not answer in time.") from exc
        except DockerUnavailable:
            raise
        except Exception as exc:
            raise DockerUnavailable(f"Could not connect to Docker on {machine.name}: {exc}") from exc


def _shown(machine: Machine, container: Any) -> bool:
    """With no docker_containers list every container is shown; otherwise only the listed names."""
    return machine.docker_containers is None or container.name in machine.docker_containers


def _lookup(client: Any, machine: Machine, container_id: str) -> Any:
    """Finds a container by id or name. A container outside the list is treated as not found."""
    try:
        container = client.containers.get(container_id)
    except Exception as exc:  # docker's NotFound: the id or name does not exist here
        raise ContainerHidden(f"No container {container_id} on {machine.name}.") from exc
    if not _shown(machine, container):
        raise ContainerHidden(f"No container {container_id} on {machine.name}.")
    return container


def _describe(container: Any) -> dict:
    # attrs is already fetched with the container list; container.image would cost one call each.
    image = (container.attrs.get("Config") or {}).get("Image") or "unknown"
    return {
        "id": container.id[:12],
        "name": container.name,
        "image": image,
        "state": container.status,  # running, exited, paused, restarting, created, ...
        "running": container.status == "running",
    }


def _close(client: Any) -> None:
    try:
        client.close()
    except Exception:
        pass


def _open_ssh_client(machine: Machine) -> Any:
    """Checks the port first (so a dead machine fails in seconds), then opens the Docker client."""
    import docker  # the SSH transport needs the `docker[ssh]` extra (paramiko)

    if machine.ssh is None or not machine.ssh_address:
        raise DockerUnavailable(f"{machine.name} has no SSH address for Docker.")
    address, port = machine.ssh_address, machine.ssh.port
    try:
        socket.create_connection((address, port), timeout=CONNECT_TIMEOUT_SECONDS).close()
    except OSError as exc:
        raise DockerUnavailable(f"{machine.name} is not reachable on {address}:{port} ({exc}).") from exc
    url = f"ssh://{machine.ssh.user}@{address}:{port}"
    return docker.DockerClient(base_url=url, timeout=REQUEST_TIMEOUT_SECONDS)
