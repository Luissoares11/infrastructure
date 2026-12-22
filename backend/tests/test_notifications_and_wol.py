from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app import system
from app.config import Machine, SSHInfo
from app.main import Services, _watch_task, create_app
from app.notifications import Notifications
from app.rules import evaluate
from app.wol import WolChecker

TOKEN = "test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def _services(**overrides):
    base = dict(
        machines={}, token=TOKEN, is_online=lambda m: True, wake=lambda m: None,
        ssh_power=lambda m, a: None, local_power=lambda a: None,
        local_metrics=lambda: {"cpu_percent": 0, "ram_used_mb": 0, "ram_total_mb": 0},
    )
    base.update(overrides)
    return Services(**base)


def _box():
    return Machine(
        id="box", name="Box", type="boxes", local_ip="192.168.0.20", mac="00:11:22:33:44:55",
        broadcast_ip="192.168.0.255", ssh=SSHInfo(user="admin"), wol_interface="eno1",
    )


# ---- notifications endpoint -------------------------------------------------

def test_notifications_newest_first_and_since_filter():
    notes = Notifications()
    svc = _services(notifications=notes)
    notes.add("error", "first problem", "box")
    notes.add("info", "second thing")
    client = TestClient(create_app(svc))

    entries = client.get("/api/notifications", headers=AUTH).json()
    assert [e["message"] for e in entries] == ["second thing", "first problem"]
    assert entries[1]["machine_id"] == "box" and entries[1]["level"] == "error"

    future = datetime(2100, 1, 1, tzinfo=timezone.utc).isoformat()
    assert client.get("/api/notifications", params={"since": future}, headers=AUTH).json() == []
    assert client.get("/api/notifications", params={"since": "nope"}, headers=AUTH).status_code == 400


def test_notifications_reject_unknown_level():
    try:
        Notifications().add("loud", "x")
    except ValueError:
        return
    raise AssertionError("expected ValueError")


# ---- Wake-on-LAN check ------------------------------------------------------

def test_wol_problem_blocks_start_only_when_check_failed():
    box = _box()
    checker = WolChecker(lambda m: "d", Notifications(), background=False)
    problem = checker.problem(box, online=True)
    assert problem and "Wake-on: d" in problem

    view = evaluate(box, "offline", wol_problem=problem)
    assert "start" not in view.actions
    assert any(p.action == "start" and "Wake-on-LAN is off" in p.message for p in view.problems)


def test_wol_good_result_keeps_start_and_failed_check_does_not_block():
    box = _box()
    good = WolChecker(lambda m: "g", Notifications(), background=False)
    assert good.problem(box, online=True) is None
    assert "start" in evaluate(box, "offline", wol_problem=None).actions

    def cannot_login(m):
        raise RuntimeError("SSH to Box failed: Permission denied")

    notes = Notifications()
    unknown = WolChecker(cannot_login, notes, background=False)
    assert unknown.problem(box, online=True) is None  # not blocked: the check could not run
    entries = notes.since()
    assert entries[0]["level"] == "warning" and "Permission denied" in entries[0]["message"]


def test_wol_failure_notifies_once_and_recovery_is_announced():
    box = _box()
    values = iter(["d", "d", "g"])
    notes = Notifications()
    checker = WolChecker(lambda m: next(values), notes, ttl=0, background=False)
    checker.problem(box, online=True)
    checker.problem(box, online=True)
    checker.problem(box, online=True)
    levels = [e["level"] for e in notes.since()]
    assert levels == ["info", "error"]  # error once for "d", then the recovery info


def test_wol_check_is_not_repeated_while_fresh_and_skipped_when_offline():
    box = _box()
    calls = []

    def check(m):
        calls.append(m.id)
        return "g"

    checker = WolChecker(check, Notifications(), ttl=600, clock=lambda: 0.0, background=False)
    checker.problem(box, online=False)  # never checked while offline
    assert calls == []
    checker.problem(box, online=True)
    checker.problem(box, online=True)
    assert calls == ["box"]


def test_wake_on_lan_setting_parses_ethtool_output(monkeypatch):
    box = _box()
    output = "Settings for eno1:\n\tSupports Wake-on: pumbg\n\tWake-on: g\n\tLink detected: yes\n"
    monkeypatch.setattr(system, "_ssh", lambda m, cmd, timeout: output)
    assert system.wake_on_lan_setting(box) == "g"


def test_wake_on_lan_setting_rejects_bad_interface_and_missing_line(monkeypatch):
    bad = _box()
    bad = Machine(**{**bad.__dict__, "wol_interface": "eno1; reboot"})
    monkeypatch.setattr(system, "_ssh", lambda m, cmd, timeout: "should not run")
    try:
        system.wake_on_lan_setting(bad)
    except RuntimeError as exc:
        assert "not a valid interface" in str(exc)
    else:
        raise AssertionError("expected RuntimeError")

    monkeypatch.setattr(system, "_ssh", lambda m, cmd, timeout: "no wake line here")
    try:
        system.wake_on_lan_setting(_box())
    except RuntimeError as exc:
        assert "did not report Wake-on" in str(exc)
    else:
        raise AssertionError("expected RuntimeError")


# ---- Proxmox task watcher ---------------------------------------------------

class TaskFake:
    def __init__(self, results):
        self.results = list(results)

    def task_status(self, node, upid):
        return self.results.pop(0)


def test_failed_proxmox_task_becomes_error_notification(monkeypatch):
    monkeypatch.setattr("app.main.time.sleep", lambda s: None)
    notes = Notifications()
    svc = _services(notifications=notes, proxmox=TaskFake([(False, None), (True, "TASK ERROR: start failed")]))
    vm = Machine(id="minecraft", name="Minecraft", type="vm", proxmox_node="proxmox", proxmox_vmid=108)
    _watch_task(svc, vm, "start", "UPID:x")
    entry = notes.since()[0]
    assert entry["level"] == "error" and entry["machine_id"] == "minecraft"
    assert "TASK ERROR: start failed" in entry["message"]


def test_successful_proxmox_task_stays_quiet(monkeypatch):
    monkeypatch.setattr("app.main.time.sleep", lambda s: None)
    notes = Notifications()
    svc = _services(notifications=notes, proxmox=TaskFake([(True, "OK")]))
    vm = Machine(id="minecraft", name="Minecraft", type="vm", proxmox_node="proxmox", proxmox_vmid=108)
    _watch_task(svc, vm, "start", "UPID:x")
    assert notes.since() == []
