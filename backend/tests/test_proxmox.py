import httpx
import pytest

from app.proxmox import ProxmoxAPI, ProxmoxError, ProxmoxUnavailable

GIB = 1024 ** 3

RESOURCES = {"data": [
    {"type": "node", "node": "proxmox", "status": "online", "cpu": 0.05,
     "mem": 13 * GIB, "maxmem": 14 * GIB},
    {"type": "qemu", "node": "proxmox", "vmid": 100, "name": "STORAGE", "status": "running",
     "cpu": 0.01, "mem": 2 * GIB, "maxmem": 6 * GIB},
    {"type": "qemu", "node": "proxmox", "vmid": 108, "name": "Minecraft", "status": "stopped",
     "cpu": 0, "mem": 0, "maxmem": 6 * GIB},
    {"type": "storage", "node": "proxmox", "storage": "local"},
]}


def make_api(handler, cache_seconds=0.0):
    client = httpx.Client(
        base_url="https://pve.test:8006/api2/json",
        headers={"Authorization": "PVEAPIToken=api-user@pve!app=secret"},
        transport=httpx.MockTransport(handler),
    )
    return ProxmoxAPI("https://pve.test:8006", "api-user@pve!app", "secret",
                      cache_seconds=cache_seconds, client=client)


def test_snapshot_parses_node_and_vms():
    api = make_api(lambda req: httpx.Response(200, json=RESOURCES))
    snap = api.snapshot()

    node = snap.nodes["proxmox"]
    assert node.online is True
    assert node.cpu_percent == 5.0
    assert node.ram_used_mb == 13 * 1024
    assert node.ram_total_mb == 14 * 1024

    storage = snap.vms[100]
    assert (storage.name, storage.status, storage.cpu_percent) == ("STORAGE", "running", 1.0)
    assert snap.vms[108].status == "stopped"
    assert set(snap.vms) == {100, 108}  # storage entries are ignored


def test_sends_token_header():
    seen = {}

    def handler(req):
        seen["auth"] = req.headers["Authorization"]
        return httpx.Response(200, json=RESOURCES)

    make_api(handler).snapshot()
    assert seen["auth"] == "PVEAPIToken=api-user@pve!app=secret"


def test_unreachable_raises_unavailable():
    def handler(req):
        raise httpx.ConnectError("no route")

    with pytest.raises(ProxmoxUnavailable):
        make_api(handler).snapshot()


def test_server_error_raises_unavailable():
    api = make_api(lambda req: httpx.Response(500))
    with pytest.raises(ProxmoxUnavailable):
        api.snapshot()


def test_snapshot_is_cached_within_ttl():
    calls = []

    def handler(req):
        calls.append(req.url.path)
        return httpx.Response(200, json=RESOURCES)

    api = make_api(handler, cache_seconds=60)
    api.snapshot()
    api.snapshot()
    assert len(calls) == 1


def test_vm_power_posts_to_status_endpoint_and_invalidates_cache():
    calls = []

    def handler(req):
        calls.append((req.method, req.url.path))
        if req.method == "POST":
            return httpx.Response(200, json={"data": "UPID:pve:task"})
        return httpx.Response(200, json=RESOURCES)

    api = make_api(handler, cache_seconds=60)
    api.snapshot()
    task = api.vm_power("proxmox", 108, "start")
    api.snapshot()

    assert task == "UPID:pve:task"
    assert ("POST", "/api2/json/nodes/proxmox/qemu/108/status/start") in calls
    assert calls.count(("GET", "/api2/json/cluster/resources")) == 2  # cache was dropped


def test_node_power_sends_command():
    seen = {}

    def handler(req):
        seen["path"] = req.url.path
        seen["body"] = req.content.decode()
        return httpx.Response(200, json={"data": "UPID:x"})

    make_api(handler).node_power("proxmox", "reboot")
    assert seen["path"] == "/api2/json/nodes/proxmox/status"
    assert seen["body"] == "command=reboot"


def test_refused_power_action_raises_proxmox_error():
    api = make_api(lambda req: httpx.Response(403, text="Permission check failed"))
    with pytest.raises(ProxmoxError, match="Permission check failed"):
        api.vm_power("proxmox", 100, "shutdown")
