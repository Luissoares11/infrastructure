"""FastAPI app: machine list, machine detail, power actions."""

from __future__ import annotations

import json
import logging
import os
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Callable, Literal

from fastapi import APIRouter, Depends, FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import system
from .app_release import GitHubReleaseSource
from .config import Machine, load_machines
from .docker_module import CONTAINER_ACTIONS, CONTAINER_ID_RE, ContainerHidden, DockerModule, DockerUnavailable
from .notifications import Notifications
from .proxmox import ProxmoxAPI, ProxmoxError, ProxmoxUnavailable, Snapshot
from .rules import View, evaluate
from .wol import WolChecker

VM_START_TIMEOUT_SECONDS = 120
VM_START_TIMEOUT_MESSAGE = "{name} did not come online within 2 minutes. Check the Notifications page."
TASK_WATCH_SECONDS = 180

log = logging.getLogger("homelab")

NO_METRICS: tuple[float | int | None, ...] = (None, None, None)
VM_STATUS = {"running": "online", "stopped": "offline"}


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass
class Services:
    """Everything the API depends on. Tests replace these with fakes."""

    machines: dict[str, Machine]
    token: str
    is_online: Callable[[Machine], bool | None]
    wake: Callable[[Machine], None]
    ssh_power: Callable[[Machine, str], None]
    local_power: Callable[[str], None]
    local_metrics: Callable[[], dict]
    proxmox: Any = None  # ProxmoxAPI, or None when Proxmox is not configured
    log_file: Path | None = None  # JSON-lines log that /api/logs reads
    wol: WolChecker | None = None  # Wake-on-LAN check over SSH, for boxes that set wol_interface
    notifications: Notifications = field(default_factory=Notifications)
    docker: DockerModule = field(default_factory=DockerModule)  # Docker containers module over SSH
    app_release_source: GitHubReleaseSource | None = None  # newest GitHub release, asked at most hourly
    app_release_file: Path | None = None  # fallback: hand-written JSON, used when GitHub has no answer


class PowerRequest(BaseModel):
    action: Literal["start", "shutdown", "reboot"]


def _snapshot(svc: Services) -> Snapshot | None:
    if svc.proxmox is None:
        return None
    try:
        return svc.proxmox.snapshot()
    except ProxmoxUnavailable:
        return None  # already logged; the node shows offline and VMs unknown


def _running_vms(snap: Snapshot | None, node: str | None) -> tuple[str, ...]:
    if snap is None or node is None:
        return ()
    return tuple(vm.name for vm in snap.vms.values() if vm.node == node and vm.status == "running")


def _state(svc: Services, m: Machine, snap: Snapshot | None) -> tuple[str, tuple]:
    """Returns (status, (cpu_percent, ram_used_mb, ram_total_mb))."""
    if m.type == "pi" and m.runs_backend:
        metrics = svc.local_metrics()
        return "online", (metrics["cpu_percent"], metrics["ram_used_mb"], metrics["ram_total_mb"])

    if m.proxmox_node and svc.proxmox is not None:
        if m.type == "vm":
            vm = snap.vms.get(m.proxmox_vmid) if snap else None
            if vm is None:
                return "unknown", NO_METRICS
            status = VM_STATUS.get(vm.status, "unknown")
            if status != "online":
                return status, NO_METRICS
            return status, (vm.cpu_percent, vm.ram_used_mb, vm.ram_total_mb)
        # The Proxmox server itself. If the API is down, the server is treated as offline.
        node = snap.nodes.get(m.proxmox_node) if snap else None
        if node is None or not node.online:
            return "offline", NO_METRICS
        return "online", (node.cpu_percent, node.ram_used_mb, node.ram_total_mb)

    if m.type == "vm":
        return "unknown", NO_METRICS  # VM without Proxmox configured

    try:
        online = svc.is_online(m)
    except Exception:  # a broken check must not take the whole list down
        log.exception("status check failed for %s", m.id)
        online = None
    if online is None:
        return "unknown", NO_METRICS
    return ("online" if online else "offline"), NO_METRICS


def _wol_problem(svc: Services, m: Machine, status: str) -> str | None:
    if svc.wol is None or m.type != "boxes" or m.ssh is None or not m.wol_interface:
        return None
    return svc.wol.problem(m, status == "online")


def _machine_state(svc: Services, m: Machine, snap: Snapshot | None) -> dict:
    status, (cpu, used, total) = _state(svc, m, snap)
    view = evaluate(m, status, _running_vms(snap, m.proxmox_node), _wol_problem(svc, m, status))
    return serialize(m, status, view, cpu, used, total)


def serialize(m: Machine, status: str, view: View, cpu, used, total) -> dict:
    return {
        "id": m.id,
        "name": m.name,
        "type": m.type,
        "status": status,
        "cpu_percent": cpu,
        "ram_used_mb": used,
        "ram_total_mb": total,
        "local_ip": m.local_ip,
        "tailscale_ip": m.tailscale_ip,
        "description": m.description,
        "notes": list(m.notes),
        "actions": view.actions,
        "warnings": view.warnings,
        "problems": [{"action": p.action, "message": p.message} for p in view.problems],
        "ssh": {"user": m.ssh.user, "port": m.ssh.port} if m.ssh else None,
        "ssh_hint": m.ssh_hint,
        "modules": list(m.modules),
    }


def _get_machine(svc: Services, machine_id: str) -> Machine:
    machine = svc.machines.get(machine_id)
    if machine is None:
        raise ApiError(404, f"Unknown machine: {machine_id}")
    return machine


def _watch_task(svc: Services, m: Machine, action: str, upid: str) -> None:
    """Follows a Proxmox task in the background and notifies if it fails."""
    deadline = time.monotonic() + TASK_WATCH_SECONDS
    while time.monotonic() < deadline:
        try:
            finished, exitstatus = svc.proxmox.task_status(m.proxmox_node, upid)
        except ProxmoxUnavailable:
            finished, exitstatus = False, None  # keep trying until the deadline
        if finished:
            if exitstatus != "OK":
                svc.notifications.add("error", f"{action.capitalize()} failed on {m.name}: {exitstatus}", m.id)
            return
        time.sleep(2)
    svc.notifications.add("warning", f"{action.capitalize()} on {m.name} is still running after 3 minutes.", m.id)


def _proxmox_power(svc: Services, m: Machine, action: str) -> dict:
    if svc.proxmox is None:
        raise ApiError(501, "Proxmox is not configured.")
    try:
        if m.type == "vm":
            upid = svc.proxmox.vm_power(m.proxmox_node, m.proxmox_vmid, action)
        else:
            svc.proxmox.node_power(m.proxmox_node, action)
            upid = None  # the node's own shutdown takes the API down, so it is not followed
    except ProxmoxUnavailable as exc:
        raise ApiError(502, f"Proxmox could not be reached: {exc}") from exc
    except ProxmoxError as exc:
        raise ApiError(502, str(exc)) from exc
    if upid:
        threading.Thread(target=_watch_task, args=(svc, m, action, upid), daemon=True).start()
    result: dict = {"ok": True, "message": f"{action.capitalize()} requested"}
    if m.type == "vm" and action == "start":
        result["timeout_seconds"] = VM_START_TIMEOUT_SECONDS
        result["timeout_message"] = VM_START_TIMEOUT_MESSAGE.format(name=m.name)
    return result


def _dispatch_power(svc: Services, machine: Machine, action: str) -> dict:
    """Runs an action that has already passed the rules check."""
    if action == "start" and machine.type == "boxes":
        try:
            svc.wake(machine)
        except (OSError, ValueError) as exc:
            raise ApiError(502, f"Could not send the Wake-on-LAN packet: {exc}") from exc
        return {
            "ok": True,
            "message": "Wake-on-LAN packet sent.",
            "timeout_seconds": machine.wol_timeout_seconds,
            "timeout_message": machine.wol_timeout_message,
        }

    if machine.type == "pi":
        try:
            svc.local_power(action)
        except OSError as exc:
            raise ApiError(502, f"Could not reach the power helper on the Pi: {exc}") from exc
        return {"ok": True, "message": f"{action.capitalize()} requested"}

    if machine.type == "vm" or machine.proxmox_node:
        return _proxmox_power(svc, machine, action)

    try:
        svc.ssh_power(machine, action)
    except RuntimeError as exc:
        raise ApiError(502, str(exc)) from exc
    return {"ok": True, "message": f"{action.capitalize()} requested"}


class JsonLineFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps({
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="seconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        })


def setup_logging(log_file: Path) -> None:
    """Logs to the console and to a rotating JSON-lines file that /api/logs reads."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    # httpx logs every Proxmox poll at INFO; keep those out of the log page.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    file_handler = RotatingFileHandler(log_file, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
    file_handler.setFormatter(JsonLineFormatter())
    console = logging.StreamHandler()
    console.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    root.addHandler(file_handler)
    root.addHandler(console)


def _parse_since(since: str | None) -> datetime | None:
    """An ISO 8601 time with a timezone, or None. Anything else is a 400."""
    if not since:
        return None
    try:
        cutoff = datetime.fromisoformat(since)
    except ValueError:
        raise ApiError(400, "Bad since value.")
    if cutoff.tzinfo is None:
        raise ApiError(400, "Bad since value.")
    return cutoff


def create_app(svc: Services) -> FastAPI:
    app = FastAPI(title="Homelab backend")

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError):
        return JSONResponse({"ok": False, "message": exc.message}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError):
        return JSONResponse({"ok": False, "message": "Unknown action."}, status_code=400)

    expected = f"Bearer {svc.token}".encode()

    def require_token(authorization: str | None = Header(default=None)) -> None:
        if authorization is None or not secrets.compare_digest(authorization.encode(), expected):
            raise ApiError(401, "Missing or invalid token.")

    router = APIRouter(dependencies=[Depends(require_token)])

    last_status: dict[str, str] = {}

    @router.get("/api/machines")
    def list_machines() -> list[dict]:
        snap = _snapshot(svc)  # one Proxmox read for the whole list
        views = [_machine_state(svc, m, snap) for m in svc.machines.values()]
        for view in views:  # log status changes (and the first status seen), not every poll
            if last_status.get(view["id"]) != view["status"]:
                last_status[view["id"]] = view["status"]
                log.info("%s is %s", view["name"], view["status"])
        return views

    @router.get("/api/machines/{machine_id}")
    def get_machine(machine_id: str) -> dict:
        machine = _get_machine(svc, machine_id)
        return _machine_state(svc, machine, _snapshot(svc))

    @router.post("/api/machines/{machine_id}/power")
    def power(machine_id: str, body: PowerRequest) -> dict:
        machine = _get_machine(svc, machine_id)
        snap = _snapshot(svc)
        # Rules are checked again here on every request. The app's dialog is not trusted.
        status, _ = _state(svc, machine, snap)
        view = evaluate(machine, status, _running_vms(snap, machine.proxmox_node), _wol_problem(svc, machine, status))
        action = body.action

        if action not in view.actions:
            problem = next((p for p in view.problems if p.action == action), None)
            if problem:
                raise ApiError(400, problem.message)
            raise ApiError(400, f"{action} is not allowed for this machine right now.")

        log.info("power requested action=%s machine=%s", action, machine.id)
        try:
            result = _dispatch_power(svc, machine, action)
        except ApiError as exc:
            log.warning("power failed action=%s machine=%s: %s", action, machine.id, exc.message)
            svc.notifications.add("error", f"{action.capitalize()} failed on {machine.name}: {exc.message}", machine.id)
            raise
        log.info("power accepted action=%s machine=%s", action, machine.id)
        return result

    def _docker_machine(machine_id: str) -> Machine:
        machine = _get_machine(svc, machine_id)
        if "docker" not in machine.modules:
            raise ApiError(404, f"The Docker module is not enabled for {machine.name}.")
        return machine

    def _docker_call(machine: Machine, fn, *args):
        """Runs a Docker call. A failure becomes a 502 and a Notification."""
        try:
            return fn(machine, *args)
        except ContainerHidden as exc:
            raise ApiError(404, str(exc)) from exc
        except DockerUnavailable as exc:
            raise ApiError(502, str(exc)) from exc

    @router.get("/api/machines/{machine_id}/docker/containers")
    def docker_containers(machine_id: str) -> list[dict]:
        machine = _docker_machine(machine_id)
        return _docker_call(machine, svc.docker.containers)

    @router.post("/api/machines/{machine_id}/docker/containers/{container_id}/{action}")
    def docker_action(machine_id: str, container_id: str, action: str) -> dict:
        machine = _docker_machine(machine_id)
        if action not in CONTAINER_ACTIONS:
            raise ApiError(400, "Unknown action.")
        if not CONTAINER_ID_RE.match(container_id):
            raise ApiError(400, "Bad container id.")
        log.info("docker %s requested container=%s machine=%s", action, container_id, machine.id)
        try:
            _docker_call(machine, lambda m: svc.docker.action(m, container_id, action))
        except ApiError as exc:
            log.warning("docker %s failed container=%s machine=%s: %s", action, container_id, machine.id, exc.message)
            if exc.status == 502:  # a refused request (404) is not a failure of the machine
                svc.notifications.add("error", f"Container {action} failed on {machine.name}: {exc.message}", machine.id)
            raise
        log.info("docker %s accepted container=%s machine=%s", action, container_id, machine.id)
        return {"ok": True, "message": f"Container {action} requested"}

    @router.get("/api/machines/{machine_id}/docker/containers/{container_id}/logs")
    def docker_logs(machine_id: str, container_id: str, tail: int = 200) -> dict:
        machine = _docker_machine(machine_id)
        if not CONTAINER_ID_RE.match(container_id):
            raise ApiError(400, "Bad container id.")
        tail = max(1, min(tail, 1000))
        return {"logs": _docker_call(machine, lambda m: svc.docker.logs(m, container_id, tail))}

    @router.get("/api/app/latest")
    def app_latest() -> dict:
        """Newest desktop app release: the latest GitHub release, else the fallback file.

        Shape: {"version": "0.2.0", "download_url": "https://github.com/.../releases/tag/v0.2.0", "notes": ""}
        Nothing known: {"version": null}, which means "no update information".
        """
        if svc.app_release_source is not None:
            release = svc.app_release_source.latest()
            if release is not None:
                return {"version": release.version, "download_url": release.download_url, "notes": ""}
        if svc.app_release_file is None or not svc.app_release_file.exists():
            return {"version": None}
        try:
            data = json.loads(svc.app_release_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            log.warning("app release file is unreadable: %s", svc.app_release_file)
            return {"version": None}
        return {
            "version": str(data.get("version") or "") or None,
            "download_url": data.get("download_url"),
            "notes": data.get("notes") or "",
        }

    @router.get("/api/notifications")
    def get_notifications(since: str | None = None) -> list[dict]:
        """Newest first. Each entry: time, level (info, warning, error), machine_id, message."""
        return svc.notifications.since(_parse_since(since))

    @router.get("/api/logs")
    def get_logs(limit: int = 200, since: str | None = None) -> list[dict]:
        """Newest entries first. Each entry: time, level, logger, message.

        `since` is an ISO 8601 timestamp with a timezone; entries older than it are skipped.
        """
        cutoff = _parse_since(since)
        if svc.log_file is None or not svc.log_file.exists():
            return []
        limit = max(1, min(limit, 1000))
        with svc.log_file.open(encoding="utf-8") as f:
            lines = deque(f, maxlen=5000)
        entries = []
        for line in lines:
            try:
                entry = json.loads(line)
                when = datetime.fromisoformat(entry["time"])
            except (json.JSONDecodeError, KeyError, TypeError, ValueError):
                continue
            if cutoff is not None and when < cutoff:
                continue
            entries.append(entry)
        return entries[::-1][:limit]

    app.include_router(router)
    return app


def _load_dotenv(path: Path) -> None:
    """Reads KEY=VALUE lines into the environment. Existing variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def build_services_from_env() -> Services:
    backend_dir = Path(__file__).resolve().parent.parent
    _load_dotenv(backend_dir / ".env")

    token = os.environ.get("HOMELAB_TOKEN")
    if not token:
        raise RuntimeError("HOMELAB_TOKEN is not set. Refusing to start without a token.")

    log_file = Path(os.environ.get("LOG_FILE", backend_dir / "data" / "logs" / "backend.log"))
    setup_logging(log_file)
    machines = load_machines(Path(os.environ.get("MACHINES_FILE", backend_dir / "machines.yaml")))

    proxmox = None
    url = os.environ.get("PROXMOX_URL")
    token_id = os.environ.get("PROXMOX_TOKEN_ID")
    secret = os.environ.get("PROXMOX_TOKEN")
    if url and token_id and secret:
        proxmox = ProxmoxAPI(url, token_id, secret,
                             verify_tls=os.environ.get("PROXMOX_VERIFY_TLS") == "1")
    else:
        log.warning("Proxmox is not configured (PROXMOX_URL, PROXMOX_TOKEN_ID, PROXMOX_TOKEN)")

    notifications = Notifications()
    return Services(
        machines=machines,
        token=token,
        is_online=system.is_online,
        wake=lambda m: system.send_magic_packet(m.mac, m.broadcast_ip),
        ssh_power=system.ssh_power,
        local_power=system.local_power,
        local_metrics=system.local_metrics,
        proxmox=proxmox,
        log_file=log_file,
        wol=WolChecker(system.wake_on_lan_setting, notifications),
        notifications=notifications,
        app_release_source=GitHubReleaseSource(os.environ.get("APP_RELEASE_REPO", "Luissoares11/infrastructure")),
        app_release_file=Path(os.environ.get("APP_RELEASE_FILE", backend_dir / "data" / "app" / "latest.json")),
    )


def create_app_from_env() -> FastAPI:
    """Entry point for: uvicorn app.main:create_app_from_env --factory --host 0.0.0.0 --port 8000"""
    return create_app(build_services_from_env())
