# Homelab app: backend plan

## Goal
A FastAPI service on the Raspberry Pi (always on) that reports the state of every machine and lets the native app control them. The whole core is built in one go: list, live metrics, power controls and an SSH button.

## Stack
- Python + FastAPI
- Proxmox API for the Proxmox server and VMs
- psutil for the Pi itself
- Wake-on-LAN for powering on `boxes` machines, use this code:

  ```python
  from flask import Flask, jsonify, send_from_directory
  import socket
  import os

  app = Flask(__name__, static_folder="static", static_url_path="")

  # Your Proxmox server's details
  SERVER_MAC = "aa:bb:cc:dd:ee:01"
  BROADCAST_IP = "192.168.0.255"


  def send_magic_packet(mac_address: str, broadcast_ip: str = "255.255.255.255", port: int = 9):
      mac_bytes = bytes.fromhex(mac_address.replace(":", "").replace("-", ""))
      magic_packet = b"\xff" * 6 + mac_bytes * 16

      sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
      sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
      sock.sendto(magic_packet, (broadcast_ip, port))
      sock.close()


  @app.route("/api/wake", methods=["POST"])
  def wake_server():
      try:
          send_magic_packet(SERVER_MAC, BROADCAST_IP)
          return jsonify({"status": "ok", "message": "Magic packet sent"}), 200
  ```

- Reachable over the local network or Tailscale only

## Core scope
1. Machine list with status, CPU and RAM, refreshed live
2. Machine info: type, IPs, description, notes
3. Power controls, with rules per machine type
4. SSH button: every machine with SSH access gets a clickable button in the app that opens a terminal already connected to that machine

## Machine types

Every machine in `machines.yaml` has a `type`. The type decides which power actions exist and how they are done.

| Type | Start | Shutdown | Reboot |
|---|---|---|---|
| `boxes` | Wake-on-LAN | over SSH, or the Proxmox node API for the Proxmox server | over SSH, or the Proxmox node API for the Proxmox server |
| `vm` | Proxmox API | Proxmox API | Proxmox API |
| `pi` (the Raspberry Pi) | not offered | local command, with warning | local command, with warning |

Notes:
- **Not offered** means the type has no start button. The Pi cannot be started by the backend that runs on it.
- The Proxmox server is a `boxes` machine like the NAS. It only differs in how shutdown and reboot are done (the Proxmox node API, set with `proxmox_node` in `machines.yaml`).
- Machines with status `unknown` get no actions at all.
- Which actions appear right now also depends on status: an offline machine gets only `start`, an online one gets `shutdown` and `reboot`.

### Boxes: Wake-on-LAN check
`start` only appears when Wake-on-LAN is set up. The backend checks this in layers:

1. **Config check, always:** the machine has a valid MAC address in `machines.yaml` and a broadcast address the Pi can reach. If not, `start` is removed and `problems` says what is missing.
2. **Network card check, only while the machine is online and SSH works:** the backend runs `ethtool <wol_interface>` over SSH and requires `Wake-on: g`. The result is remembered (rechecked every 10 minutes while online), so the app learns about a disabled card before the machine is ever turned off. If it fails, `start` is removed and `problems` explains it. If the check cannot run (no SSH login, no `wol_interface`), `start` is not blocked; a warning goes to Notifications instead. The check uses key-based SSH (non-interactive), so a machine that only accepts a password cannot be checked.
3. **Result check, after every start:** the backend cannot verify the card of a machine that is off, so after sending the packet the app waits `timeout_seconds` for the machine to come online. If it does not, the app shows `timeout_message`.

`shutdown` and `reboot` go over SSH, except for the Proxmox server, which uses the Proxmox node API. If SSH is the method and the machine has no `ssh` set, they are removed and `problems` says so.

### Warnings
Some actions always return a `warning`. The app must show it in a confirmation dialog and require an explicit click. Warnings are not part of the type rules, except for the Pi. Everything else is set per machine in `machines.yaml`.

- **Pi shutdown:** says this is the machine that runs the backend, the app will lose its connection, and nothing can power it back on remotely: it needs a power cycle.
- **Pi reboot:** the backend and the app's connection are gone for a minute or two.
- **Proxmox server (any machine with `proxmox_node` set):** shutdown says it will turn off all the VMs, naming the ones running right now, and that they will be unreachable until the server is powered on again. Reboot says the same, for a few minutes.
- **One-off warnings:** any machine can have a `shutdown_warning` or `reboot_warning` text in `machines.yaml`, and the backend sends it as is.

Because the backend dies when the Pi shuts down or reboots, it answers the request first and runs the command a couple of seconds later.

## API contract

All requests need the header `Authorization: Bearer <token>`.

### GET /api/machines

Returns a list:

```json
[
  {
    "id": "minecraft",
    "name": "Minecraft VM",
    "type": "vm",
    "status": "online",
    "cpu_percent": 23.5,
    "ram_used_mb": 3100,
    "ram_total_mb": 8192,
    "local_ip": "192.168.0.50",
    "tailscale_ip": "100.64.0.10",
    "description": "Paper server for friends",
    "notes": ["Runs on Docker"],
    "actions": ["shutdown", "reboot"],
    "warnings": {},
    "problems": [],
    "ssh": { "user": "admin", "port": 22 }
  },
  {
    "id": "nas",
    "name": "NAS",
    "type": "boxes",
    "status": "offline",
    "cpu_percent": null,
    "ram_used_mb": null,
    "ram_total_mb": null,
    "local_ip": "192.168.0.60",
    "tailscale_ip": null,
    "description": "Dedicated TrueNAS box",
    "notes": [],
    "actions": [],
    "warnings": {},
    "problems": [
      { "action": "start", "message": "Wake-on-LAN is not set up: no MAC address in machines.yaml." }
    ],
    "ssh": { "user": "admin", "port": 22 }
  },
  {
    "id": "proxmox",
    "name": "Proxmox Node 1",
    "type": "boxes",
    "status": "online",
    "cpu_percent": 34.0,
    "ram_used_mb": 49357,
    "ram_total_mb": 65536,
    "local_ip": "192.168.0.10",
    "tailscale_ip": "100.64.0.2",
    "description": "Main server",
    "notes": [],
    "actions": ["shutdown", "reboot"],
    "warnings": {
      "shutdown": "This shuts down the Proxmox server. 3 VMs are running (Minecraft VM, Jellyfin VM, Dev Sandbox) and they will all stop and be unreachable. It can only be powered on again with the wake page or the physical power button.",
      "reboot": "This reboots the Proxmox server. 3 VMs are running (Minecraft VM, Jellyfin VM, Dev Sandbox) and they will be unreachable for a few minutes."
    },
    "problems": [],
    "ssh": { "user": "root", "port": 22 }
  }
]
```

- `type`: `boxes`, `vm` or `pi`
- `status`: `online`, `offline` or `unknown`
- `cpu_percent`, `ram_used_mb`, `ram_total_mb`: `null` when not available
- `local_ip`, `tailscale_ip`: `null` if not set
- `actions`: what the app may offer right now, from the type rules and the current status. Empty list if nothing is allowed.
- `warnings`: text to show in the confirmation dialog, keyed by action. If an action has a warning, the app must show it before sending the request.
- `problems`: actions the type normally allows but that cannot work because of setup, each with a message for the user. The app shows these instead of hiding the problem.
- `ssh`: `null` if the machine has no SSH access. Otherwise the user and port the app needs to build the SSH button. Never contains passwords or keys.
- `ssh_hint`: `null`, or text to show on a greyed-out SSH button when `ssh` is `null`, for example "Use the TrueNAS web UI instead." (Proxmox and NAS use this.)
- `wol_interface` (in `machines.yaml`, boxes with `ssh`): the network interface name for the ethtool check, for example `eno1`.
- Only add fields. Never rename or remove them.
- Pi CPU and RAM are only reported when the machine config has `runs_backend: true`, meaning the backend runs on that Pi. Otherwise the Pi is pinged and its numbers are `null`.

### GET /api/notifications

Failed actions and checks, newest first, for the app's Notifications page. Each entry has `time`, `level` (`info`, `warning` or `error`), `machine_id` (or `null`) and `message`. The app passes `since`, like the logs. Raised by: failed power requests, failed Proxmox tasks (followed in the background for up to 3 minutes), Wake-on-LAN check results that fail, cannot run, or recover.

### GET /api/logs?limit=200&since=...

Recent backend log entries, newest first, for the app's log page (`limit` 1 to 1000, default 200). Each entry has `time`, `level`, `logger` and `message`. Power requests, accepted or failed, are logged with the machine id, and so is every machine status change. The app passes `since` (the time it was opened), so the page shows only newer entries.

### Docker containers module

Optional, enabled per machine with `modules: [docker]` in `machines.yaml`. The machine object carries `modules` (a list, empty when none). The backend connects to the machine's Docker daemon over SSH (`ssh://user@address:port`, Docker SDK for Python), so the Docker socket is never exposed on the network.

- `GET /api/machines/{id}/docker/containers`: all containers, running and stopped. Each has `id` (12 characters), `name`, `image`, `state` (`running`, `exited`, `restarting`, ...) and `running`.
- `POST /api/machines/{id}/docker/containers/{container}/{action}`: `action` is `start`, `stop` or `restart`. Returns `{ "ok": true, "message": "..." }`.
- `GET /api/machines/{id}/docker/containers/{container}/logs?tail=200`: `{ "logs": "..." }`, the last lines with timestamps (`tail` 1 to 1000).

Errors: 404 when the machine has no `docker` module. 502 when Docker cannot be reached (machine down, SSH refused, key rejected, Docker not answering), with the reason in `message`. The app shows this as "unreachable", never as "no containers". A failed container action also raises an error notification. Container ids must match a simple pattern (letters, digits, `_`, `.`, `-`), otherwise 400. With `docker_containers` set, containers not in the list are left out of the list and answer 404 on every container endpoint.

Requirements for the SSH login: a key the backend can use without a password, and the machine's host key in the backend's `known_hosts` (unknown hosts are rejected). The SSH user must be allowed to use Docker (the `docker` group). A machine that only accepts a password cannot be used.

### GET /api/machines/{id}

Same object as above, for a single machine.

### POST /api/machines/{id}/power

Body: `{ "action": "start" | "shutdown" | "reboot" }`

Response: `{ "ok": true, "message": "Shutdown requested" }`

For `start` on a `boxes` or `vm` machine, the response also carries the wait rules. Boxes use the Wake-on-LAN timeout from `machines.yaml`; VMs get a fixed 2 minutes:

```json
{
  "ok": true,
  "message": "Wake-on-LAN packet sent.",
  "timeout_seconds": 90,
  "timeout_message": "The machine did not come online. Wake-on-LAN may be disabled in the BIOS or on the network card."
}
```

Errors return the right HTTP status with `{ "ok": false, "message": "..." }`:
- 400 action not allowed for that type or current state, or blocked by a problem (the message repeats the problem text). Also for an action name that is not start, shutdown or reboot.
- 401 missing or wrong token
- 404 unknown machine
- 501 Proxmox is not configured on the backend
- 502 the target (Proxmox, network, SSH) could not be reached, or Proxmox refused the action

The backend checks the rules on every request and never trusts the app's confirmation dialog.

## SSH button
The backend never opens SSH connections for the app. It only provides the details, and the terminal runs on the user's own computer.

1. The machine has `ssh` set, so the app shows an SSH button on its card and detail page.
2. On click, the app builds the command from the machine data: `ssh <user>@<address> -p <port>`. The address is `tailscale_ip` if set, otherwise `local_ip`.
3. The app opens the computer's terminal running that command. The terminal asks for the machine's SSH password, which the user types in. The app and backend never see or store it.
4. No SSH password or key is stored by the backend or the app. The backend never opens SSH connections, so it never needs one.

Notes:
- The button is disabled when the machine is offline.
- The terminal launcher differs per OS (Windows Terminal, GNOME Terminal, Terminal.app), so the app handles each one.
- Android and iOS have no system terminal to open, so the SSH button is desktop only for now.

## Machine info
Name, type, IPs, MAC address, broadcast address, description, notes and SSH user and port live in a `machines.yaml` file, plus `proxmox_node` for the Proxmox server, `wol_interface` for the network card check, `runs_backend: true` on the machine the backend runs on (the Pi), `modules` (for example `[docker]`), `docker_containers` (container names shown and controllable, with the docker module; missing means all), and optional `shutdown_warning`, `reboot_warning` and `wol_timeout_seconds` / `wol_timeout_message` texts. Status, CPU and RAM are read live and merged in.

## Security
- Bearer token on every request
- Proxmox API token with a minimal custom role: audit permissions plus VM power management (and node power management for the Proxmox server). Nothing else.
- The Pi's own shutdown and reboot run through a small root helper on the Pi, not the backend. The helper accepts only `shutdown` and `reboot` over a Unix socket, and the backend container can reach nothing else on the host
- SSH passwords are typed in the user's terminal when connecting, and are never stored by the backend or the app
- Secrets in `.env`, never committed
- Reachable from Tailscale and the LAN only, never exposed to the internet
- Log every power action with time and machine

## Behaviour
- The app polls every 3 to 5 seconds, only while it is open
- If Proxmox is unreachable, still answer: the Proxmox server `offline`, VMs `unknown`
- After a power action, the status shows the real state on the next poll, not a guess