# Homelab app: frontend plan

## Goal
A native desktop app to see every machine in my homelab at a glance, control their power and open an SSH terminal on them. Desktop first, then Android, then iOS.

## Stack
- Rust + Slint (no webview, no HTML, no JavaScript)
- tokio + reqwest for requests, serde for JSON
- The Python backend (FastAPI on a Raspberry Pi) does all the work. The app is only a client.

## Design reference
- Gemini style: https://gemini.google.com/shared-style/0694179d-62c8-4736-a194-5b2d99c163a5.uveuONN-94uLPDnjDQfQJA
- Mockup: three screens (all machines, detail with collapsed sidebar, detail with expanded sidebar), attached as an image. Follow its layout and look.

### Style guidelines (from the Gemini style)
Ultra-minimalist dark desktop UI aesthetic built on pure black and neutral grey surfaces with crisp white monospace typography, isometric wireframe line-art icons, and vibrant status accents reserved strictly for small indicators and metric bars.

Do:
- Use pure black and layered dark and medium neutral grey backgrounds, with thin crisp borders
- Render UI elements, machine cards and hardware visuals as clean isometric wireframe line-art illustrations
- Set typography in a crisp monospace font (JetBrains Mono) with high-contrast white headings and light grey secondary text

(The list was cut off in the screenshot. Anything beyond this follows the mockup.)

### Colors
Five neutral swatches, from the style: black, dark grey, medium grey, light grey, white (about `#000000`, `#404040`, `#808080`, `#C0C0C0`, `#FFFFFF`). Colour is used only for status dots, status badges and metric bars: green for online, red for offline, grey for unknown.

### Font
JetBrains Mono everywhere.

## Screens

### 1. All machines (start page)
- Header: icon and title "INFRASTRUCTURE", a connection indicator ("Connected", "Refreshes in 4s"), and refresh and settings buttons on the right
- Grid of machine cards, four per row
- Each card: line-art icon on top, name, status dot with label (ONLINE, OFFLINE, UNKNOWN) and a type chip (BOX, VM, PI)
- Online card: CPU percentage with a bar, RAM used / total with a bar
- Offline card shows "Offline" instead of the metrics, unknown shows "Unreachable"
- Clicking a card opens its detail view

### 2. Machine detail, collapsed sidebar
- Narrow sidebar with one icon button per machine, a marker on the selected one, an "Expand" tooltip on the top button and the app version at the bottom
- Top of the page: large line-art illustration of the machine
- Then: name with status badge, and a subtitle with description and machine type
- CPU Usage card with percentage and bar, RAM Usage card with used / total, percentage and bar
- Local IP and Tailscale IP cards, each with a copy button
- Notes card with the list of notes

### 3. Machine detail, expanded sidebar
- Same detail view, with the sidebar expanded: title and collapse button at the top, a "Back to Main Page" tooltip on the title button
- Sidebar rows: icon, name, type chip and status dot, selected row highlighted
- Refresh and settings buttons and the app version at the bottom

### Not in the mockup yet (needs designing in the same style)
- **Power buttons** on the detail page, in the same style as the cards. Only the actions listed in `actions` are shown.
- **SSH button** on the detail page, shown when `ssh` is not null, disabled when the machine is offline. When `ssh` is null and `ssh_hint` is set, show it greyed out with the hint as a tooltip.
- **Notifications page:** a page listing `GET /api/notifications?since=<app start>`: failed power actions, failed Proxmox tasks, Wake-on-LAN check problems. Levels are coloured (error red, warning amber). The sidebar button shows a red count of notifications not yet seen.
- **VM start:** the reply carries a 2-minute timeout (`timeout_seconds`, `timeout_message`), so "Starting..." ends with the message if the VM does not come online. Failed starts also appear on the Notifications page.
- **Logs page:** a page listing `GET /api/logs?since=<app start>`, newest first, showing time, level and message. Only entries written after the app opened are shown. Logs, Settings and machine pages all open inside the same sidebar layout.
- **Confirmation dialog** for shutdown and reboot, showing the `warning` text when there is one, with an explicit confirm button.
- **Problems:** when `problems` is not empty, show each message next to where the action would be, so the user knows why it is missing.
- **Waiting state** after a start: show "Starting..." until the machine is online, and show `timeout_message` if `timeout_seconds` pass without it coming online.
- **Disconnected state:** a red indicator in the header ("Disconnected, data from 2 min ago"), with the last known data kept and marked as stale.
- **Settings:** backend URL and token.

## Behaviour
- The app never decides what is allowed. It shows exactly what the backend sends in `actions`, `warnings` and `problems`.
- Poll `GET /api/machines` every 4 seconds, only while the app is open, without blocking the UI.
- One icon per machine type for the first version (box, VM, Pi).
- After a power action, show the real state from the next poll, not a guess.
- Copy buttons copy the IP to the clipboard.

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
    "ssh": { "user": "minecraftuser", "port": 22 }
  },
  {
    "id": "storage",
    "name": "STORAGE",
    "type": "vm",
    "status": "offline",
    "cpu_percent": null,
    "ram_used_mb": null,
    "ram_total_mb": null,
    "local_ip": null,
    "tailscale_ip": "100.x.x.x",
    "description": "NAS, 600 GB data disk",
    "notes": [],
    "actions": ["start"],
    "warnings": {},
    "problems": [],
    "ssh": null,
    "ssh_hint": "Use the TrueNAS web UI instead."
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
      "shutdown": "This shuts down Proxmox Node 1. 4 VMs are running (STORAGE, Jellyfin, EDITH, Minecraft). They will all stop and be unreachable until the server is powered on again. It can only be powered on again with the wake page or the physical power button.",
      "reboot": "This reboots Proxmox Node 1. 4 VMs are running (STORAGE, Jellyfin, EDITH, Minecraft). They will be unreachable for a few minutes."
    },
    "problems": [],
    "ssh": null,
    "ssh_hint": "Use the Proxmox web UI instead."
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
- `ssh_hint`: `null`, or text for a greyed-out SSH button when `ssh` is `null` (for example "Use the Proxmox web UI instead."). The hint is the tooltip.
- `local_ip`, `tailscale_ip`, `cpu_percent`, `ram_used_mb`, `ram_total_mb` can be `null` for any machine, including online ones (VMs without a guest agent have no IP).
- `actions` for a stopped VM is `["start"]`; a running VM gets `["shutdown", "reboot"]`. The rules are the same for every machine type, so the app never has to special-case a type.
- Only add fields. Never rename or remove them.

### GET /api/machines/{id}

Same object as above, for a single machine.

### POST /api/machines/{id}/power

Body: `{ "action": "start" | "shutdown" | "reboot" }`

Response: `{ "ok": true, "message": "Shutdown requested" }`

For `start` on a `boxes` machine, the response also carries the wait rules:

```json
{
  "ok": true,
  "message": "Wake-on-LAN packet sent.",
  "timeout_seconds": 90,
  "timeout_message": "The machine did not come online. Wake-on-LAN may be disabled in the BIOS or on the network card."
}
```

For `start` on a `vm`, the response is only `{ "ok": true, "message": "Start requested" }`. There is no wait timer from the backend for VMs, so the app's "Starting..." state has to use its own limit, or none.

Errors return the right HTTP status with `{ "ok": false, "message": "..." }`:
- 400 action not allowed for that type or current state, or blocked by a problem (the message repeats the problem text). Also for an action name that is not start, shutdown or reboot, with the message "Unknown action."
- 401 missing or wrong token ("Missing or invalid token.")
- 404 unknown machine
- 501 Proxmox is not configured on the backend ("Proxmox is not configured."). Also returned for Proxmox machines when Proxmox is not set up.
- 502 the target could not be reached (Proxmox, network, SSH), or Proxmox refused the action. The message says which.

The backend checks the rules on every request and never trusts the app's confirmation dialog.

### GET /api/logs?limit=200

Recent backend log entries, newest first, for the logs page. `limit` is 1 to 1000 (default 200). Each entry:

```json
{ "time": "2026-12-22T11:57:45+00:00", "level": "INFO", "logger": "homelab", "message": "power accepted action=shutdown machine=minecraft" }
```

Power requests, accepted and failed, are in here with the machine id.

## SSH button
The backend never opens SSH connections for the app. It only provides the details, and the terminal runs on the user's own computer.

1. The machine has `ssh` set, so the app shows an SSH button on its card and detail page. If `ssh` is `null` and `ssh_hint` is set, the button is shown greyed out with the hint as its tooltip.
2. On click, the app builds the command from the machine data: `ssh <user>@<address> -p <port>`. The address is `tailscale_ip` if set, otherwise `local_ip`.
3. The app opens the computer's terminal running that command. The terminal asks for the machine's SSH password, which the user types in.
4. No SSH password or key is stored by the backend or the app. The backend never opens SSH connections.

Notes:
- The button is disabled when the machine is offline.
- The terminal launcher differs per OS (Windows Terminal, GNOME Terminal, Terminal.app), so the app handles each one.
- Android and iOS have no system terminal to open, so the SSH button is desktop only for now.