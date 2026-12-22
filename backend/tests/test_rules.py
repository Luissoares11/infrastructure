from app.config import Machine, SSHInfo
from app.rules import PI_SHUTDOWN_WARNING, evaluate, valid_mac


def boxes(**overrides) -> Machine:
    base = dict(
        id="nas", name="NAS", type="boxes", local_ip="192.168.0.60",
        mac="00:11:22:33:44:55", broadcast_ip="192.168.0.255",
        ssh=SSHInfo(user="admin"),
    )
    base.update(overrides)
    return Machine(**base)


def test_offline_boxes_without_mac_gets_no_actions_and_a_problem():
    view = evaluate(boxes(mac=None), "offline")
    assert view.actions == []
    assert [p.action for p in view.problems] == ["start"]


def test_offline_boxes_with_wol_setup_can_start():
    view = evaluate(boxes(), "offline")
    assert view.actions == ["start"]
    assert view.problems == []


def test_online_boxes_can_shutdown_and_reboot_over_ssh():
    view = evaluate(boxes(), "online")
    assert view.actions == ["shutdown", "reboot"]


def test_online_boxes_without_ssh_loses_shutdown_and_reboot():
    view = evaluate(boxes(ssh=None), "online")
    assert view.actions == []
    assert {p.action for p in view.problems} == {"shutdown", "reboot"}


def test_unknown_status_gets_no_actions():
    view = evaluate(boxes(), "unknown")
    assert view.actions == [] and view.problems == []


def test_invalid_mac_is_a_problem():
    view = evaluate(boxes(mac="not-a-mac"), "offline")
    assert view.actions == []
    assert "not valid" in view.problems[0].message


def test_pi_never_offers_start_and_warns_on_shutdown():
    pi = Machine(id="pi", name="Pi", type="pi", local_ip="192.168.0.5")
    view = evaluate(pi, "online")
    assert view.actions == ["shutdown", "reboot"]
    assert view.warnings["shutdown"] == PI_SHUTDOWN_WARNING
    assert evaluate(pi, "offline").actions == []


def test_proxmox_server_warns_and_names_running_vms():
    proxmox = boxes(id="proxmox", name="Proxmox Node 1", proxmox_node="pve", ssh=SSHInfo(user="root"))
    view = evaluate(proxmox, "online", running_vms=("Minecraft VM", "Jellyfin VM"))
    assert "2 VMs are running (Minecraft VM, Jellyfin VM)" in view.warnings["shutdown"]
    assert "reboot" in view.warnings


def test_one_off_warning_is_appended():
    view = evaluate(boxes(reboot_warning="Plex will drop."), "online")
    assert view.warnings["reboot"] == "Plex will drop."


def test_vm_start_needs_proxmox_setup():
    vm = Machine(id="mc", name="MC", type="vm", proxmox_node="pve", proxmox_vmid=None)
    view = evaluate(vm, "offline")
    assert view.actions == []
    assert view.problems[0].action == "start"


def test_valid_mac():
    assert valid_mac("aa:bb:cc:dd:ee:01")
    assert valid_mac("34-5A-60-10-33-9B")
    assert not valid_mac("34:5a:60")
