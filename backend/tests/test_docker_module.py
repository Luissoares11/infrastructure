"""Docker containers module: endpoints, config and error handling. No real Docker host is contacted."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.config import ConfigError, Machine, SSHInfo, _parse_machine
from app.docker_module import DockerModule, DockerUnavailable
from app.main import Services, create_app
from app.notifications import Notifications

TOKEN = "test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class FakeContainer:
    def __init__(self, cid, name, status, image="nginx:latest", fail=None):
        self.id = cid + "0123456789abcdef" * 4
        self.name = name
        self.status = status
        self.attrs = {"Config": {"Image": image}}
        self._fail = fail
        self.calls = []

    def start(self):
        self._record("start")

    def stop(self):
        self._record("stop")

    def restart(self):
        self._record("restart")

    def logs(self, tail, timestamps):
        self.calls.append(("logs", tail, timestamps))
        return b"2026-12-25T10:00:00Z hello\nline two\n"

    def _record(self, action):
        if self._fail:
            raise self._fail
        self.calls.append(action)


class FakeClient:
    def __init__(self, containers):
        self._by_id = {c.id[:12]: c for c in containers}
        self._by_name = {c.name: c for c in containers}
        self.containers = SimpleNamespace(list=lambda all: list(self._by_id.values()), get=self._get)
        self.closed = False

    def _get(self, ref):
        if ref in self._by_name:
            return self._by_name[ref]
        for cid, c in self._by_id.items():
            if cid == ref or c.id.startswith(ref):
                return c
        raise LookupError(f"no such container {ref}")

    def close(self):
        self.closed = True


def _docker_box(**extra):
    return Machine(
        id="dash", name="Dashboard VM", type="vm", tailscale_ip="100.64.0.9",
        ssh=SSHInfo(user="admin"), modules=("docker",), **extra,
    )


def _client_for(client):
    return DockerModule(open_client=lambda m: client)


def _services(docker_module, machines=None, notifications=None):
    machines = machines or {"dash": _docker_box()}
    return Services(
        machines=machines, token=TOKEN, is_online=lambda m: True, wake=lambda m: None,
        ssh_power=lambda m, a: None, local_power=lambda a: None,
        local_metrics=lambda: {"cpu_percent": 0, "ram_used_mb": 0, "ram_total_mb": 0},
        docker=docker_module, notifications=notifications or Notifications(),
    )


def _api(docker_module, **kw):
    svc = _services(docker_module, **kw)
    return TestClient(create_app(svc)), svc


# ---- config ------------------------------------------------------------------

def test_modules_parse_and_default_to_empty():
    m = _parse_machine({"id": "a", "name": "A", "type": "vm", "modules": ["docker"]})
    assert m.modules == ("docker",)
    assert _parse_machine({"id": "b", "name": "B", "type": "vm"}).modules == ()


def test_unknown_module_is_a_config_error():
    with pytest.raises(ConfigError):
        _parse_machine({"id": "a", "name": "A", "type": "vm", "modules": ["minecraft"]})


def test_machine_view_lists_modules():
    client, _ = _api(_client_for(FakeClient([])))
    body = client.get("/api/machines", headers=AUTH).json()
    assert body[0]["modules"] == ["docker"]


# ---- listing ------------------------------------------------------------------

def test_lists_all_containers_with_state():
    fake = FakeClient([
        FakeContainer("aa", "web", "running", image="nginx:1.27"),
        FakeContainer("bb", "old-job", "exited", image="busybox"),
    ])
    client, _ = _api(_client_for(fake))
    rows = client.get("/api/machines/dash/docker/containers", headers=AUTH).json()
    assert [r["name"] for r in rows] == ["web", "old-job"]
    assert rows[0]["running"] is True and rows[0]["image"] == "nginx:1.27" and len(rows[0]["id"]) == 12
    assert rows[1]["running"] is False and rows[1]["state"] == "exited"
    assert fake.closed is True


def test_module_not_enabled_is_404():
    plain = Machine(id="pi", name="Pi", type="pi")
    client, _ = _api(_client_for(FakeClient([])), machines={"pi": plain})
    resp = client.get("/api/machines/pi/docker/containers", headers=AUTH)
    assert resp.status_code == 404


def test_unreachable_docker_is_502_not_an_empty_list():
    def broken(m):
        raise DockerUnavailable("Docker on Dashboard VM is not reachable on 100.64.0.9:22 (refused).")

    client, _ = _api(DockerModule(open_client=broken))
    resp = client.get("/api/machines/dash/docker/containers", headers=AUTH)
    assert resp.status_code == 502
    assert "not reachable" in resp.json()["message"]


def test_missing_auth_is_rejected():
    client, _ = _api(_client_for(FakeClient([])))
    assert client.get("/api/machines/dash/docker/containers").status_code == 401


# ---- actions ------------------------------------------------------------------

@pytest.mark.parametrize("action", ["start", "stop", "restart"])
def test_container_actions_are_sent(action):
    web = FakeContainer("aa", "web", "exited")
    client, _ = _api(_client_for(FakeClient([web])))
    resp = client.post(f"/api/machines/dash/docker/containers/web/{action}", headers=AUTH)
    assert resp.status_code == 200 and resp.json()["ok"] is True
    assert web.calls == [action]


def test_unknown_action_is_400():
    client, _ = _api(_client_for(FakeClient([FakeContainer("aa", "web", "running")])))
    resp = client.post("/api/machines/dash/docker/containers/web/pause", headers=AUTH)
    assert resp.status_code == 400
    assert resp.json()["message"] == "Unknown action."


def test_bad_container_id_is_rejected_before_docker_is_called():
    touched = []

    def opener(m):
        touched.append(m)
        return FakeClient([])

    client, _ = _api(DockerModule(open_client=opener))
    resp = client.post("/api/machines/dash/docker/containers/web;rm/start", headers=AUTH)
    assert resp.status_code == 400
    assert touched == []


def test_failed_action_is_notified():
    web = FakeContainer("aa", "web", "running", fail=RuntimeError("permission denied"))
    notes = Notifications()
    client, _ = _api(_client_for(FakeClient([web])), notifications=notes)
    resp = client.post("/api/machines/dash/docker/containers/web/stop", headers=AUTH)
    assert resp.status_code == 502
    entries = client.get("/api/notifications", headers=AUTH).json()
    assert entries[0]["level"] == "error" and entries[0]["machine_id"] == "dash"
    assert "Container stop failed" in entries[0]["message"]


# ---- logs ---------------------------------------------------------------------

def test_logs_are_returned_with_clamped_tail():
    web = FakeContainer("aa", "web", "running")
    client, _ = _api(_client_for(FakeClient([web])))
    body = client.get("/api/machines/dash/docker/containers/web/logs", params={"tail": 5000}, headers=AUTH).json()
    assert "hello" in body["logs"]
    assert web.calls == [("logs", 1000, True)]


def test_logs_bad_id_is_400():
    client, _ = _api(_client_for(FakeClient([])))
    assert client.get("/api/machines/dash/docker/containers/bad$id/logs", headers=AUTH).status_code == 400


# ---- docker_containers allowlist ----------------------------------------------

def _listed_box(names):
    return Machine(
        id="dash", name="Dashboard VM", type="vm", tailscale_ip="100.64.0.9",
        ssh=SSHInfo(user="admin"), modules=("docker",), docker_containers=tuple(names),
    )


def _allowlist_api(fake, names):
    machines = {"dash": _listed_box(names)}
    return _api(_client_for(fake), machines=machines)


def test_allowlist_shows_only_listed_containers():
    fake = FakeClient([
        FakeContainer("aa", "paper", "running"),
        FakeContainer("bb", "backup-job", "exited"),
        FakeContainer("cc", "restart-me", "exited"),
    ])
    client, _ = _allowlist_api(fake, ["paper", "restart-me"])
    names = [r["name"] for r in client.get("/api/machines/dash/docker/containers", headers=AUTH).json()]
    assert names == ["paper", "restart-me"]


def test_empty_allowlist_shows_nothing():
    fake = FakeClient([FakeContainer("aa", "paper", "running")])
    client, _ = _allowlist_api(fake, [])
    assert client.get("/api/machines/dash/docker/containers", headers=AUTH).json() == []


def test_hidden_container_cannot_be_controlled_or_read():
    hidden = FakeContainer("bb", "backup-job", "exited")
    client, _ = _allowlist_api(FakeClient([hidden]), ["paper"])
    resp = client.post("/api/machines/dash/docker/containers/backup-job/start", headers=AUTH)
    assert resp.status_code == 404 and hidden.calls == []
    assert client.get("/api/machines/dash/docker/containers/backup-job/logs", headers=AUTH).status_code == 404


def test_refused_hidden_action_is_not_notified_as_a_failure():
    notes = Notifications()
    machines = {"dash": _listed_box(["paper"])}
    client, _ = _api(_client_for(FakeClient([FakeContainer("bb", "backup-job", "exited")])),
                     machines=machines, notifications=notes)
    client.post("/api/machines/dash/docker/containers/backup-job/start", headers=AUTH)
    assert client.get("/api/notifications", headers=AUTH).json() == []


def test_docker_containers_parses_and_needs_the_docker_module():
    m = _parse_machine({"id": "a", "name": "A", "type": "vm", "modules": ["docker"],
                        "docker_containers": ["paper", "velocity"]})
    assert m.docker_containers == ("paper", "velocity")
    assert _parse_machine({"id": "b", "name": "B", "type": "vm", "modules": ["docker"]}).docker_containers is None
    with pytest.raises(ConfigError):
        _parse_machine({"id": "c", "name": "C", "type": "vm", "docker_containers": ["paper"]})
    with pytest.raises(ConfigError):
        _parse_machine({"id": "d", "name": "D", "type": "vm", "modules": ["docker"], "docker_containers": "paper"})


# ---- desktop app release info -------------------------------------------------

def test_app_latest_without_file_says_no_update_info(tmp_path):
    client, svc = _api(_client_for(FakeClient([])))
    svc.app_release_file = tmp_path / "missing.json"
    assert client.get("/api/app/latest", headers=AUTH).json() == {"version": None}


def test_app_latest_reads_the_release_file(tmp_path):
    release = tmp_path / "latest.json"
    release.write_text('{"version": "0.2.0", "download_url": "http://pi:8000/dl/app.tar.gz", "notes": "Docker module"}')
    client, svc = _api(_client_for(FakeClient([])))
    svc.app_release_file = release
    body = client.get("/api/app/latest", headers=AUTH).json()
    assert body == {"version": "0.2.0", "download_url": "http://pi:8000/dl/app.tar.gz", "notes": "Docker module"}


def test_app_latest_needs_the_token(tmp_path):
    client, svc = _api(_client_for(FakeClient([])))
    assert client.get("/api/app/latest").status_code == 401
