import pytest
from fastapi.testclient import TestClient

from app.config import Machine, SSHInfo
from app.main import Services, create_app

TOKEN = "test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class Recorder:
    def __init__(self):
        self.wol = []
        self.ssh = []
        self.local = []


@pytest.fixture
def setup():
    machines = {
        "pi": Machine(id="pi", name="Pi", type="pi", local_ip="192.168.0.5", runs_backend=True),
        "nas": Machine(
            id="nas", name="NAS", type="boxes", local_ip="192.168.0.60",
            mac="00:11:22:33:44:55", broadcast_ip="192.168.0.255",
            ssh=SSHInfo(user="admin"),
        ),
        "minecraft": Machine(
            id="minecraft", name="Minecraft VM", type="vm", proxmox_node="pve", proxmox_vmid=101,
        ),
    }
    online = {"nas": False}
    rec = Recorder()

    svc = Services(
        machines=machines,
        token=TOKEN,
        is_online=lambda m: online.get(m.id, True),
        wake=lambda m: rec.wol.append(m.id),
        ssh_power=lambda m, action: rec.ssh.append((m.id, action)),
        local_power=lambda action: rec.local.append(action),
        local_metrics=lambda: {"cpu_percent": 12.5, "ram_used_mb": 1000, "ram_total_mb": 4096},
    )
    client = TestClient(create_app(svc))
    return client, online, rec


def test_requires_token(setup):
    client, _, _ = setup
    r = client.get("/api/machines")
    assert r.status_code == 401
    assert r.json() == {"ok": False, "message": "Missing or invalid token."}
    assert client.get("/api/machines", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_list_shape_and_actions(setup):
    client, _, _ = setup
    machines = {m["id"]: m for m in client.get("/api/machines", headers=AUTH).json()}

    assert machines["pi"]["actions"] == ["shutdown", "reboot"]
    assert machines["pi"]["cpu_percent"] == 12.5
    assert machines["nas"]["status"] == "offline"
    assert machines["nas"]["actions"] == ["start"]
    assert machines["nas"]["ssh"] == {"user": "admin", "port": 22}
    assert machines["minecraft"]["status"] == "unknown"
    assert machines["minecraft"]["actions"] == []


def test_detail_and_404(setup):
    client, _, _ = setup
    assert client.get("/api/machines/nas", headers=AUTH).json()["name"] == "NAS"
    r = client.get("/api/machines/nope", headers=AUTH)
    assert r.status_code == 404 and r.json()["ok"] is False


def test_start_sends_wol_and_returns_wait_rules(setup):
    client, _, rec = setup
    r = client.post("/api/machines/nas/power", json={"action": "start"}, headers=AUTH)
    body = r.json()
    assert r.status_code == 200 and body["ok"] is True
    assert body["timeout_seconds"] == 90
    assert "timeout_message" in body
    assert rec.wol == ["nas"]


def test_disallowed_action_is_400_with_problem_message(setup):
    client, _, rec = setup
    r = client.post("/api/machines/minecraft/power", json={"action": "start"}, headers=AUTH)
    assert r.status_code == 400
    # minecraft is "unknown" (no Proxmox yet), so no actions and no problems
    assert r.json()["message"] == "start is not allowed for this machine right now."
    assert rec.wol == []


def test_backend_rechecks_rules_even_if_app_asks_for_anything(setup):
    client, _, rec = setup
    r = client.post("/api/machines/nas/power", json={"action": "shutdown"}, headers=AUTH)
    assert r.status_code == 400  # nas is offline, shutdown not allowed
    assert rec.ssh == []


def test_online_boxes_shutdown_goes_over_ssh(setup):
    client, online, rec = setup
    online["nas"] = True
    r = client.post("/api/machines/nas/power", json={"action": "reboot"}, headers=AUTH)
    assert r.status_code == 200
    assert rec.ssh == [("nas", "reboot")]


def test_pi_shutdown_is_scheduled_locally(setup):
    client, _, rec = setup
    r = client.post("/api/machines/pi/power", json={"action": "shutdown"}, headers=AUTH)
    assert r.json() == {"ok": True, "message": "Shutdown requested"}
    assert rec.local == ["shutdown"]


def test_unknown_action_is_400(setup):
    client, _, _ = setup
    r = client.post("/api/machines/pi/power", json={"action": "explode"}, headers=AUTH)
    assert r.status_code == 400 and r.json() == {"ok": False, "message": "Unknown action."}


# --- Proxmox-backed machines ---------------------------------------------

from app.proxmox import ProxmoxError, ProxmoxUnavailable, NodeState, Snapshot, VmState


class FakeProxmox:
    def __init__(self):
        self.down = False
        self.calls = []
        self.snap = Snapshot(
            nodes={"proxmox": NodeState("proxmox", True, 5.0, 13000, 14000)},
            vms={
                100: VmState(100, "proxmox", "STORAGE", "running", 1.0, 2000, 6000),
                108: VmState(108, "proxmox", "Minecraft", "stopped", 0.0, 0, 6000),
            },
        )

    def snapshot(self):
        if self.down:
            raise ProxmoxUnavailable("down")
        return self.snap

    def vm_power(self, node, vmid, action):
        self.calls.append(("vm", node, vmid, action))
        return "UPID:x"

    def task_status(self, node, upid):
        return True, "OK"

    def node_power(self, node, action):
        self.calls.append(("node", node, action))
        return "UPID:y"


@pytest.fixture
def pve():
    machines = {
        "proxmox": Machine(
            id="proxmox", name="Proxmox Node 1", type="boxes", tailscale_ip="100.64.0.20",
            mac="aa:bb:cc:dd:ee:01", broadcast_ip="192.168.0.255", proxmox_node="proxmox",
            ssh=SSHInfo(user="root"),
        ),
        "storage": Machine(id="storage", name="STORAGE", type="vm", proxmox_node="proxmox", proxmox_vmid=100),
        "minecraft": Machine(id="minecraft", name="Minecraft", type="vm", proxmox_node="proxmox", proxmox_vmid=108),
    }
    fake = FakeProxmox()
    svc = Services(
        machines=machines, token=TOKEN,
        is_online=lambda m: True, wake=lambda m: None,
        ssh_power=lambda m, a: None, local_power=lambda a: None,
        local_metrics=lambda: {"cpu_percent": 0, "ram_used_mb": 0, "ram_total_mb": 0},
        proxmox=fake,
    )
    return TestClient(create_app(svc)), fake


def test_vm_status_and_live_metrics_come_from_proxmox(pve):
    client, _ = pve
    machines = {m["id"]: m for m in client.get("/api/machines", headers=AUTH).json()}

    storage = machines["storage"]
    assert storage["status"] == "online"
    assert storage["cpu_percent"] == 1.0
    assert (storage["ram_used_mb"], storage["ram_total_mb"]) == (2000, 6000)
    assert storage["actions"] == ["shutdown", "reboot"]

    minecraft = machines["minecraft"]
    assert minecraft["status"] == "offline"
    assert minecraft["cpu_percent"] is None and minecraft["ram_used_mb"] is None
    assert minecraft["actions"] == ["start"]


def test_proxmox_node_metrics_and_running_vm_warning(pve):
    client, _ = pve
    node = client.get("/api/machines/proxmox", headers=AUTH).json()
    assert node["status"] == "online"
    assert (node["cpu_percent"], node["ram_used_mb"], node["ram_total_mb"]) == (5.0, 13000, 14000)
    assert "1 VMs are running (STORAGE)" in node["warnings"]["shutdown"]


def test_proxmox_down_marks_node_offline_and_vms_unknown(pve):
    client, fake = pve
    fake.down = True
    machines = {m["id"]: m for m in client.get("/api/machines", headers=AUTH).json()}
    assert machines["proxmox"]["status"] == "offline"
    assert machines["storage"]["status"] == "unknown"
    assert machines["storage"]["actions"] == []


def test_vm_start_goes_through_proxmox_not_wol(pve):
    client, fake = pve
    r = client.post("/api/machines/minecraft/power", json={"action": "start"}, headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["message"] == "Start requested"
    assert body["timeout_seconds"] == 120
    assert body["timeout_message"].startswith("Minecraft did not come online")
    assert fake.calls == [("vm", "proxmox", 108, "start")]


def test_vm_shutdown_goes_through_proxmox(pve):
    client, fake = pve
    r = client.post("/api/machines/storage/power", json={"action": "shutdown"}, headers=AUTH)
    assert r.status_code == 200
    assert fake.calls == [("vm", "proxmox", 100, "shutdown")]


def test_proxmox_server_reboot_uses_node_api(pve):
    client, fake = pve
    r = client.post("/api/machines/proxmox/power", json={"action": "reboot"}, headers=AUTH)
    assert r.status_code == 200
    assert fake.calls == [("node", "proxmox", "reboot")]


def test_proxmox_refusal_is_502(pve):
    client, fake = pve

    def refuse(node, vmid, action):
        raise ProxmoxError("Permission check failed")

    fake.vm_power = refuse
    r = client.post("/api/machines/storage/power", json={"action": "shutdown"}, headers=AUTH)
    assert r.status_code == 502
    assert r.json() == {"ok": False, "message": "Permission check failed"}


def test_ssh_hint_is_exposed_when_ssh_is_not_set(setup):
    client, _, _ = setup
    nas = client.get("/api/machines/nas", headers=AUTH).json()
    assert nas["ssh"] is not None  # fixture NAS has ssh set
    pi = client.get("/api/machines/pi", headers=AUTH).json()
    assert pi["ssh_hint"] is None



def test_pi_without_runs_backend_is_pinged_not_measured():
    """The backend's own psutil numbers must not be shown for a Pi it does not run on."""
    svc = Services(
        machines={"pi": Machine(id="pi", name="Pi", type="pi", local_ip="192.168.0.5")},
        token=TOKEN,
        is_online=lambda m: True,
        wake=lambda m: None,
        ssh_power=lambda m, action: None,
        local_power=lambda action: None,
        local_metrics=lambda: {"cpu_percent": 99.0, "ram_used_mb": 1, "ram_total_mb": 2},
    )
    client = TestClient(create_app(svc))
    pi = client.get("/api/machines", headers=AUTH).json()[0]
    assert pi["status"] == "online"
    assert pi["cpu_percent"] is None
    assert pi["ram_total_mb"] is None
