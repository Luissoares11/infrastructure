import json
import socket
import threading

from fastapi.testclient import TestClient

from app.config import Machine
from app.main import Services, create_app
from app.system import send_power_request

TOKEN = "t"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def _svc(log_file=None):
    return Services(
        machines={"pi": Machine(id="pi", name="Pi", type="pi", local_ip="192.168.0.5")},
        token=TOKEN, is_online=lambda m: True, wake=lambda m: None,
        ssh_power=lambda m, a: None, local_power=lambda a: None,
        local_metrics=lambda: {"cpu_percent": 1, "ram_used_mb": 1, "ram_total_mb": 2},
        log_file=log_file,
    )


def test_logs_endpoint_returns_newest_first_and_skips_bad_lines(tmp_path):
    log = tmp_path / "backend.log"
    log.write_text(
        json.dumps({"time": "2026-12-22T10:00:00+00:00", "level": "INFO", "logger": "x", "message": "first"}) + "\n"
        + "not json\n"
        + json.dumps({"time": "2026-12-22T11:00:00+00:00", "level": "WARNING", "logger": "x", "message": "second"}) + "\n"
    )
    client = TestClient(create_app(_svc(log)))
    entries = client.get("/api/logs", headers=AUTH).json()
    assert [e["message"] for e in entries] == ["second", "first"]


def test_logs_since_skips_older_entries(tmp_path):
    log = tmp_path / "backend.log"
    log.write_text(
        json.dumps({"time": "2026-12-22T10:00:00+00:00", "level": "INFO", "logger": "x", "message": "old"}) + "\n"
        + json.dumps({"time": "2026-12-22T11:00:00+00:00", "level": "INFO", "logger": "x", "message": "new"}) + "\n"
    )
    client = TestClient(create_app(_svc(log)))
    entries = client.get("/api/logs", params={"since": "2026-12-22T10:30:00+00:00"}, headers=AUTH).json()
    assert [e["message"] for e in entries] == ["new"]
    assert client.get("/api/logs", params={"since": "yesterday"}, headers=AUTH).status_code == 400
    assert client.get("/api/logs", params={"since": "2026-12-22T10:30:00"}, headers=AUTH).status_code == 400


def test_logs_endpoint_is_empty_without_file_and_needs_token(tmp_path):
    client = TestClient(create_app(_svc(tmp_path / "missing.log")))
    assert client.get("/api/logs", headers=AUTH).json() == []
    assert client.get("/api/logs").status_code == 401


def test_power_request_reaches_socket_and_returns_reply(tmp_path):
    path = str(tmp_path / "power.sock")
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(path)
    server.listen(1)
    received = {}

    def serve():
        conn, _ = server.accept()
        with conn:
            received["request"] = conn.recv(64).decode()
            conn.sendall(b"ok\n")

    t = threading.Thread(target=serve)
    t.start()
    reply = send_power_request("reboot", socket_path=path)
    t.join()
    server.close()
    assert received["request"] == "reboot"
    assert reply == "ok"
