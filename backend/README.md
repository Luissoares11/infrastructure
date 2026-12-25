# Homelab backend

A small FastAPI service that runs on the Raspberry Pi. It reports the state of every machine in the homelab (live status, CPU and RAM) and performs power actions. The native app is the only client.

The design lives in [`../backend.md`](../backend.md). This README describes what is built and how to run it.

## Contents

- [Layout](#layout)
- [Setup](#setup)
- [Configuration](#configuration)
- [Running](#running)
- [API](#api)
- [How actions are decided](#how-actions-are-decided)
- [Proxmox integration](#proxmox-integration)
- [Raspberry Pi requirements](#raspberry-pi-requirements)
- [Tests](#tests)
- [Known gaps](#known-gaps)

## Layout

```
backend/
├── app/
│   ├── main.py        FastAPI app, auth, endpoints, dispatch of power actions
│   ├── config.py      Loads machines.yaml into Machine objects
│   ├── rules.py       Decides actions, warnings and problems per machine
│   ├── proxmox.py     Proxmox VE API client (node and VM state, power actions, task status)
│   ├── notifications.py  In-memory list of failed actions and checks, for GET /api/notifications
│   ├── docker_module.py  Docker containers over SSH (Docker SDK): list, start/stop/restart, logs
│   ├── wol.py         Wake-on-LAN network card check (ethtool over SSH), cached and run in the background
│   └── system.py      Wake-on-LAN packet, SSH power and ethtool, Pi power and metrics, reachability
├── host/              Pi power helper (root service) and its systemd unit
├── tests/             pytest suite (no live calls; Proxmox is mocked)
├── machines.example.yaml   Template for machines.yaml
├── machines.yaml      Your inventory (gitignored)
├── .env               Secrets and connection settings (gitignored)
└── requirements.txt
```

## Setup

Requires Python 3.12 or newer.

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp machines.example.yaml machines.yaml   # then edit it
```

## Configuration

### Environment (`backend/.env`)

The app reads `backend/.env` on startup. Variables already set in the shell take precedence.

| Variable | Required | Meaning |
|---|---|---|
| `HOMELAB_TOKEN` | yes | Bearer token the app sends on every request. The app refuses to start without it. |
| `PROXMOX_URL` | for Proxmox | Base URL of the Proxmox API, for example `https://<host>:8006`. |
| `PROXMOX_TOKEN_ID` | for Proxmox | API token id, for example `api-user@pve!app`. |
| `PROXMOX_TOKEN` | for Proxmox | API token secret. |
| `PROXMOX_VERIFY_TLS` | no | Set to `1` to verify the Proxmox certificate. Default off, because the node uses a self-signed one. |
| `MACHINES_FILE` | no | Path to the inventory. Default: `backend/machines.yaml`. |

If the three Proxmox variables are missing, the backend still starts. Proxmox machines then show `unknown` (VMs) or `offline` (the Proxmox server), and their power actions return 501.

Generate a token for the app with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.

### Inventory (`backend/machines.yaml`)

```yaml
machines:
  - id: proxmox            # unique, used in URLs
    name: Proxmox Node 1   # shown in the app
    type: boxes            # boxes | vm | pi
    tailscale_ip: 100.x.x.x
    local_ip: 192.168.0.x
    description: Main server
    notes: ["Runs on Docker"]          # optional, list of strings
    mac: "aa:bb:cc:dd:ee:ff"           # quote MAC addresses (YAML reads bare ones as numbers)
    broadcast_ip: 192.168.0.255        # needed for Wake-on-LAN
    proxmox_node: proxmox              # Proxmox node name; set on the Proxmox server and on VMs
    proxmox_vmid: 100                  # VMs only
    ssh: { user: root, port: 22 }      # optional; enables the SSH button and SSH power actions
    shutdown_warning: "..."            # optional one-off text, appended to the generated warning
    reboot_warning: "..."              # optional one-off text
    wol_interface: eno1                # optional; network interface for the ethtool check (boxes with ssh)
    modules: [docker]                  # optional; docker = containers panel over SSH (see below)
    docker_containers: [paper]         # optional, with modules: [docker]; only these containers are listed and controllable
    runs_backend: true                 # Pi only: this is the machine the backend runs on (CPU and RAM come from it)
    wol_timeout_seconds: 90            # optional, default 90
    wol_timeout_message: "..."         # optional
```

Fields:

| Field | Used for |
|---|---|
| `type` | Which actions exist and how they run. See [How actions are decided](#how-actions-are-decided). |
| `local_ip`, `tailscale_ip` | Reachability checks. The app's SSH button uses `tailscale_ip` if set, otherwise `local_ip`. |
| `mac`, `broadcast_ip` | Wake-on-LAN. Without them, `start` is not offered. |
| `proxmox_node`, `proxmox_vmid` | Status, metrics and power for Proxmox machines. |
| `ssh` | SSH button, shutdown/reboot over SSH for `boxes` machines that are not Proxmox, and the ethtool check. |
| `wol_interface` | Network interface whose Wake-on-LAN setting is checked with `ethtool` (needs `ssh`). |
| `runs_backend` | Set on the Pi that runs the backend. Without it the Pi is only pinged and shows no CPU or RAM. |
| `modules` | Optional panels. `docker` enables the containers endpoints for this machine. Empty or missing means none. |
| `docker_containers` | Container names to show and control on this machine. Missing means all containers. An empty list shows none. Containers not listed get 404 from every container endpoint. Needs `modules: [docker]`. |

Machine types:

| Type | Meaning |
|---|---|
| `boxes` | A physical machine. Started with Wake-on-LAN. Shut down over SSH, or through the Proxmox API when `proxmox_node` is set (the Proxmox server itself). |
| `vm` | A Proxmox VM. Everything goes through the Proxmox API. Needs `proxmox_node` and `proxmox_vmid`. |
| `pi` | The machine running this backend. No start button, because the backend cannot start itself. Shutdown and reboot run locally. |

## Running

Development:

```bash
cd backend
set -a && . ./.env && set +a      # optional: the app also reads .env itself
HOMELAB_TOKEN=... .venv/bin/uvicorn app.main:create_app_from_env --factory --host 0.0.0.0 --port 8000
```

Production runs in Docker on the Pi:

```bash
docker compose up -d --build     # from backend/
docker compose logs -f           # console output
```

`docker-compose.yml` uses host networking (so the backend reaches the LAN and Tailscale), reads `.env` and `machines.yaml`, keeps logs in `data/logs/backend.log`, and mounts the power helper's socket (see [Raspberry Pi requirements](#raspberry-pi-requirements)). It restarts unless stopped.

The app is meant for the LAN and Tailscale only. Do not expose it to the internet.

## API

All requests need the header:

```
Authorization: Bearer <HOMELAB_TOKEN>
```

Missing or wrong token: `401 {"ok": false, "message": "Missing or invalid token."}`.

### `GET /api/machines`

Returns a list of machine objects, one per machine in `machines.yaml`. Every call reads live state.

```json
{
  "id": "storage",
  "name": "STORAGE",
  "type": "vm",
  "status": "online",
  "cpu_percent": 2.4,
  "ram_used_mb": 2440,
  "ram_total_mb": 6144,
  "local_ip": "192.168.0.x",
  "tailscale_ip": "100.x.x.x",
  "description": "NAS, 600 GB data disk",
  "notes": [],
  "actions": ["shutdown", "reboot"],
  "warnings": {},
  "problems": [],
  "ssh": null
}
```

| Field | Meaning |
|---|---|
| `status` | `online`, `offline` or `unknown`. |
| `cpu_percent` | CPU use as a percentage. For VMs, the share of the VM's own vCPUs. `null` when not available. |
| `ram_used_mb`, `ram_total_mb` | Memory in MB. `null` when not available. |
| `actions` | Actions the app may offer right now. Empty if none. |
| `warnings` | Text per action, which the app must show in a confirmation dialog before sending the action. |
| `problems` | Actions the type normally allows but that cannot work because of setup. Each has `action` and `message`. |
| `ssh` | `null`, or `{"user", "port"}` for the SSH button. Never contains keys or passwords. |
| `ssh_hint` | `null`, or text for a greyed-out SSH button when `ssh` is `null` (for example, "Use the TrueNAS web UI instead."). |
| `runs_backend` | `true` only for the machine the backend runs on (the Pi in production). Its CPU and RAM come from this host. Default `false`: the Pi is then only pinged and shows no CPU or RAM. |

### `GET /api/machines/{id}`

The same object for one machine. Unknown id: `404`.

### `GET /api/machines/{id}/docker/containers`, `.../{container}/{action}`, `.../{container}/logs`

The Docker containers module, for machines with `modules: [docker]`. See the API contract in `../backend.md` for the fields. In short: list all containers, `POST` a `start`, `stop` or `restart`, and read the last `tail` lines of a container's log.

The backend opens the connection with the Docker SDK over SSH (`ssh://user@address:port`), using the key the backend has. Setup on the backend host:

1. `pip install "docker[ssh]"` (already in `requirements.txt`).
2. A key the backend can use without a password, in the backend's `~/.ssh` (or the container's mounted `.ssh` folder).
3. The machine's host key in the backend's `known_hosts` (`ssh-keyscan` or a first manual `ssh` login). Unknown hosts are rejected.
4. The SSH user must be able to run Docker (the `docker` group).

Failures return 502 with the reason (machine down, SSH refused, key rejected, Docker not answering) and an error notification for actions. The connection check is a TCP probe first, so a machine that is off fails in about 3 seconds.

### `GET /api/notifications?since=...`

Failed actions and checks, newest first, for the app's Notifications page. Each entry has `time`, `level` (`info`, `warning` or `error`), `machine_id` (or `null`) and `message`. `since` works like the logs: only newer entries are returned. Raised by:

- failed power requests
- failed Proxmox VM tasks: followed for up to 3 minutes after the start or stop (a node shutdown or reboot is not followed, because it takes the API down)
- Wake-on-LAN check results that fail, cannot run, or recover (see [How actions are decided](#how-actions-are-decided))

The list keeps the last 200 entries in memory, so it is cleared when the backend restarts.

### `POST /api/machines/{id}/power`

Body:

```json
{ "action": "start" | "shutdown" | "reboot" }
```

Success:

```json
{ "ok": true, "message": "Shutdown requested" }
```

For `start` on a `boxes` or `vm` machine, the response also carries the wait rules. The app waits `timeout_seconds` for the machine to come online and shows `timeout_message` if it does not. Boxes use their `wol_timeout_*` settings; VMs use a fixed 2 minutes:

```json
{
  "ok": true,
  "message": "Wake-on-LAN packet sent.",
  "timeout_seconds": 90,
  "timeout_message": "The machine did not come online. ..."
}
```

Errors use the same shape, `{"ok": false, "message": "..."}`:

| Status | When |
|---|---|
| 400 | Action not allowed for this machine right now. The message is the setup problem, if there is one. Also for an unknown action name. |
| 401 | Missing or wrong token. |
| 404 | Unknown machine id. |
| 501 | Proxmox action requested but Proxmox is not configured. |
| 502 | Proxmox or the target could not be reached, or Proxmox refused the action. |

The backend checks the rules on every request and never trusts the app's confirmation dialog. Every power action is logged with its time and machine id.

### `GET /api/logs?limit=200&since=...`

Recent backend log entries, newest first (`limit` 1 to 1000, default 200). `since` is an ISO 8601 time with a timezone; older entries are skipped. The app sends the time it was opened. Machine status changes are logged here too, not every Proxmox poll. The `httpx` logger is kept at WARNING so polling does not flood the log. Read from `data/logs/backend.log`, a rotating JSON-lines file (5 MB per file, 3 kept).

```json
[
  { "time": "2026-12-22T11:57:45+00:00", "level": "INFO", "logger": "homelab",
    "message": "power accepted action=shutdown machine=minecraft" }
]
```

The app's log page reads this endpoint. Power requests, accepted and failed, are logged here with the machine id. Unreadable lines are skipped.

## How actions are decided

Actions depend on three things: the machine type, its current status, and whether its setup in `machines.yaml` allows the action.

Candidate actions by status:

| Status | Candidates |
|---|---|
| `online` | `shutdown`, `reboot` |
| `offline` | `start` (only `boxes` and `vm`) |
| `unknown` | none |

A candidate becomes an action only if its setup is complete. If not, it is removed from `actions` and its reason goes into `problems`:

| Action | Setup needed |
|---|---|
| `start` on `boxes` | Valid `mac` and `broadcast_ip` (Wake-on-LAN) |
| `start` on `vm`, `shutdown` and `reboot` on `vm` | `proxmox_node` and `proxmox_vmid` |
| `shutdown` and `reboot` on Proxmox `boxes` | `proxmox_node` |
| `shutdown` and `reboot` on other `boxes` | `ssh` and an IP address |
| `shutdown` and `reboot` on `pi` | nothing |

Wake-on-LAN for `boxes`, in three layers:

1. **Config check, always:** a valid `mac` and `broadcast_ip`. Missing values remove `start` and add a problem.
2. **Network card check:** while the machine is online and SSH works, the backend runs `ethtool <wol_interface>` over key-based SSH and requires `Wake-on: g`. The result is cached for 10 minutes. A failure removes `start` and adds a problem. If the check cannot run (no key login, no `wol_interface`), `start` is still offered and a warning goes to Notifications. Changes and recoveries are also notified.
3. **Result check, after every start:** the app waits `timeout_seconds` for the machine to come online, then shows `timeout_message`.

Warnings (text per action, shown before confirming):

- **Pi shutdown and reboot:** the backend is on this machine, so the app will lose its connection and the Pi needs a power cycle to come back (shutdown).
- **Proxmox server:** names the VMs running on it right now, and says they will be unreachable.
- **One-off text:** `shutdown_warning` and `reboot_warning` from `machines.yaml` are appended.

## Proxmox integration

Status and metrics for the Proxmox server and its VMs come from one Proxmox API call, `GET /cluster/resources`. It returns the node and every VM with CPU and memory. The backend converts the values: CPU fractions become percentages, bytes become MB.

- **Caching:** a snapshot is kept for 2 seconds, so several clients polling at once do not multiply the calls. A power action clears the cache.
- **Proxmox unreachable:** the Proxmox server shows `offline`, its VMs show `unknown`, and nothing crashes. The failure is logged.
- **VM status:** `running` maps to `online`, `stopped` to `offline`, anything else to `unknown`.
- **Power actions:** `POST /nodes/{node}/qemu/{vmid}/status/{start|shutdown|reboot}` for VMs, `POST /nodes/{node}/status` with `command=shutdown|reboot` for the Proxmox server. Proxmox returns a task id; the backend does not wait for the task to finish.
- **Memory caveat:** for VMs, Proxmox reports the memory the host sees, not what the guest OS uses. Numbers can differ from free memory inside the VM until the QEMU guest agent is installed.

### Token permissions

The current token is `api-user@pve!app` with privilege separation off, so it has full root rights. It is a temporary setup. Before relying on the backend, replace it with a token that has only what the backend needs: the `PVEAuditor` role on `/`, plus VM and node power permissions (`VM.PowerMgmt` on the VMs and `Sys.PowerMgmt` on the node). Keep privilege separation on for that token.

## Raspberry Pi requirements

The backend runs in a container, so it can't call the Pi's `systemctl`. Shutdown and reboot of the Pi go through a small root helper on the Pi, `host/homelab-power`, run by systemd (`host/homelab-power.service`).

- The helper listens on `/run/homelab-power/power.sock` (owned by root, group `docker`) and accepts exactly two requests: `shutdown` and `reboot`. Anything else gets `refused`.
- The container mounts that directory, so a compromised backend can only power the Pi off or reboot it. It gets no shell and no other commands.
- The directory is root-only, so other users on the Pi can't reach the socket through the filesystem.

Install on the Pi (needs `sudo`):

```bash
sudo install -m 0755 -o root -g root host/homelab-power /usr/local/sbin/homelab-power
sudo install -m 0644 -o root -g root host/homelab-power.service /etc/systemd/system/homelab-power.service
sudo systemctl daemon-reload
sudo systemctl enable --now homelab-power.service
```

Check it with `systemctl is-active homelab-power.service`. The helper only refuses bad requests until the backend container sends a valid one.

Shutdown and reboot over SSH (for non-Proxmox `boxes`, none are configured right now) would need a `sudo -n` rule for the SSH user. Proxmox machines use the Proxmox API instead.

## Tests

```bash
cd backend
.venv/bin/python -m pytest -q
```

The suite covers:

- `test_rules.py`: action, warning and problem rules per type and status.
- `test_proxmox.py`: the Proxmox client, using a mock HTTP transport.
- `test_api.py`: the endpoints, auth, and Proxmox-backed machines with a fake Proxmox. Also the Pi metrics rule (`runs_backend`).
- `test_logs_and_power.py`: the logs endpoint and its `since` filter, and power request logging.
- `test_docker_module.py`: the Docker endpoints with a fake Docker client: listing, actions, logs, unreachable (502), the `modules` config, and the 404/400 cases. No real Docker host is contacted.
- `test_notifications_and_wol.py`: the notifications endpoint, the Wake-on-LAN check (problem, recovery, notify-once), the ethtool parser, and the Proxmox task watcher.

The last full run passed 66 tests (one pre-existing warning).

No test contacts a real Proxmox host or sends a real power action.

## Known gaps

- **Power helper on the Pi:** the helper is in this repo, but it is not installed on the Pi right now. Pi shutdown and reboot fail until it is.
- **Pi shutdown and reboot:** not tested end to end, because a real test takes the Pi down with the backend.
- **Wake-on-LAN network card check:** implemented, but it only runs for a machine that has `ssh` with a key login and a `wol_interface`. The Proxmox server has no SSH right now, so the check is inactive for it.
- **Pi `runs_backend`:** must be set to `true` in `machines.yaml` on the Pi before deploying, or the Pi shows no CPU or RAM.
- **Notifications are in memory:** they are lost when the backend restarts.
- **Docker module on real hosts:** the code is tested with a fake Docker client. It has not been run against a real Docker host yet; that needs the SSH key and `known_hosts` set up on the backend and on the machine (see above).
- **No machine has the Docker module enabled yet:** add `modules: [docker]` to a machine in `machines.yaml`.
- **Proxmox token:** still `api-user@pve!app` with privilege separation off, to be replaced before the backend is finished.
- **Pi CPU reading:** the first reading after start is about 0%, because psutil needs a previous sample.
- **VM SSH details:** none are set, so VMs have no SSH button.
