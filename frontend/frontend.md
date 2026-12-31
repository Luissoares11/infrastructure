# Homelab app: frontend plan

## Goal
A native desktop app to see every machine in my homelab at a glance, control their power and open an SSH terminal on them. Desktop first, then Android, then iOS.

## Stack
- Rust + Slint 1.19 (no webview, no HTML, no JavaScript)
- tokio + reqwest for requests, serde for JSON, arboard for the clipboard, dirs for the settings location
- The Python backend (FastAPI on a Raspberry Pi) does all the work. The app is only a client.
- Machine images are embedded in the binary (`frontend/assets/machines/`, loaded by `src/assets.rs` with `include_bytes!`).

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
Five neutral swatches, from the style: black, dark grey, medium grey, light grey, white (about `#000000`, `#404040`, `#808080`, `#C0C0C0`, `#FFFFFF`). Colour is used only for status dots, status badges, metric bars and notification levels: green for online, red for offline and errors, amber for warnings, grey for unknown.

### Font
JetBrains Mono everywhere.

### Machine images
- Card and detail images: 560 px thumbnails (`assets/machines/thumbs/<id>.png`), so they stay sharp without downscaling on the fly.
- Sidebar icons: 96 px crops (`assets/machines/icons/<id>.png`), zoomed 1.25x from the `side<id>.jpeg` originals.
- Machines without an image show the placeholder cube.

## Screens

### 1. All machines (start page)
- Header: icon and title "INFRASTRUCTURE", a connection indicator ("Connected", or "Disconnected, data from N min ago"), then on the right a reload pill, the Logs button (≡), the Notifications button (!) with a red count of unseen items, and the Settings button.
- Reload pill: clicking it refreshes the data. The pill widens to the left and shows a spinning arrow with "Reloading". When the refresh ends it shows "✓ Reloaded" (or "! Offline" if the backend is unreachable), holds for about 1.5 s, then collapses back to the arrow. The arrow stays "!" while the backend is unreachable.
- Grid of machine cards: as many per row as fit the window, with at least two rows (three per row for six machines at the default size). The grid does not scroll.
- Each card: image on top, name, status dot with label (ONLINE, OFFLINE, UNKNOWN) and a type chip (BOX, VM, PI).
- Online card: CPU percentage with a bar, RAM used / total with a bar.
- Offline card shows "Offline" instead of the metrics, unknown shows "Unreachable".
- Pi CPU and RAM are shown only when the backend reports them (`runs_backend`), otherwise "—".
- Clicking a card opens its detail view.

### 2. Machine detail, collapsed sidebar
- Narrow sidebar with one icon button per machine, a marker on the selected one, an "Expand" tooltip on the top button and the app version at the bottom
- Top of the page: the machine's image in a square panel, the power and SSH buttons at the far right of the title row
- Then: name with status badge, and a subtitle with description and machine type
- CPU Usage card with percentage and bar, RAM Usage card with used / total, percentage and bar
- Local IP and Tailscale IP cards, each with a copy button
- Notes card with the list of notes
- The page scrolls when its content is taller than the window

### 3. Machine detail, expanded sidebar
- Same detail view, with the sidebar expanded: title and collapse button at the top, a "Back to Main Page" tooltip on the title button
- Sidebar rows: icon, name, type chip and status dot, selected row highlighted
- Sidebar labels fade in as the sidebar opens
- Refresh (with a spinner while it runs), Notifications (with badge), Logs, Settings and the app version at the bottom

### 4. Logs
- Opens inside the same sidebar layout as the machine pages.
- Lists `GET /api/logs?since=<app start>`, newest first, with time, level and message in aligned columns. Only entries written after the app opened are shown. An empty state is shown when there is nothing yet.
- Scrolls when the list is long.

### 5. Notifications
- Opens inside the same sidebar layout.
- Lists `GET /api/notifications?since=<app start>`: failed power actions, failed Proxmox tasks, Wake-on-LAN check problems and recoveries, and warnings.
- Levels are coloured (error red, warning amber, info grey). The sidebar and header buttons show a red count of notifications not yet seen.
- Scrolls when the list is long.

### 6. Settings
- Backend URL and token, saved to `~/.config/homelab-app/settings.json` (mode 600).
- Scrolls when the content is taller than the window.

### 7. Modules (per machine)
- Opened with the MODULES button on the detail page. Opens inside the sidebar layout.
- Lists the optional modules the machine has (`modules` in the machine data). Right now that is Docker containers. A machine without modules shows a short note instead.

### 8. Docker containers (per machine)
- Opened from the Docker containers row on the Modules page.
- Lists `GET /api/machines/{id}/docker/containers`: name, image, state (green running, grey exited, amber restarting or paused, red dead), and the actions START, STOP, RESTART and LOGS. Actions are enabled only when they make sense for the state (START for stopped containers, STOP and RESTART for running ones).
- The REFRESH button reloads the list. Actions show their result under the title (for example "Container stop requested").
- If Docker cannot be reached, the page shows the reason in red ("Docker is unreachable: ...") instead of an empty list.
- Requests run beside the poll loop, so a slow machine does not hold up the other machines.

### 9. Container logs
- Opened with LOGS. Shows the last 300 lines of the container log, with timestamps, and a BACK button to the container list.

### Built beyond the mockup
- **Power buttons** on the detail page, in the same style as the cards. Only the actions listed in `actions` are shown.
- **Confirmation dialog** for shutdown and reboot, showing the `warning` text when there is one, with an explicit confirm button.
- **Problems:** when `problems` is not empty, the messages are shown on the detail page, so the user knows why an action is missing.
- **SSH button** on the detail page, shown when `ssh` is not null, disabled when the machine is offline. When `ssh` is null and `ssh_hint` is set, it is shown greyed out with the hint as a tooltip.
- **Waiting state** after a start: "Starting..." until the machine is online. For VMs and boxes, the state ends with the backend's `timeout_message` if `timeout_seconds` pass without the machine coming online (VMs: 2 minutes).
- **Modules and Docker containers:** see screens 7 to 9.
- **Disconnected state:** the header shows "Disconnected, data from N min ago". The last known data is kept.

## Behaviour
- The app never decides what is allowed. It shows exactly what the backend sends in `actions`, `warnings` and `problems`.
- Poll `GET /api/machines` every 4 seconds, only while the app is open, without blocking the UI. Notifications are fetched on each tick too.
- Manual refresh (reload pill or sidebar Refresh) fetches machines and notifications and spins for at least 900 ms, so the animation is always visible.
- After a power action, show the real state from the next poll, not a guess.
- Copy buttons copy the IP to the clipboard.
- The main page and the sidebar do not scroll. Logs, Notifications, Settings and the detail page do.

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

For `start` on a `boxes` or `vm` machine, the response also carries the wait rules:

```json
{
  "ok": true,
  "message": "Start requested",
  "timeout_seconds": 120,
  "timeout_message": "Minecraft VM did not come online within 2 minutes. Check the Notifications page."
}
```

(Boxes use the Wake-on-LAN timeout and message from `machines.yaml`, 90 seconds by default.) The backend follows the Proxmox task of a VM start or shutdown in the background; if it fails, a notification appears on the Notifications page.

Errors return the right HTTP status with `{ "ok": false, "message": "..." }`:
- 400 action not allowed for that type or current state, or blocked by a problem (the message repeats the problem text). Also for an action name that is not start, shutdown or reboot, with the message "Unknown action."
- 401 missing or wrong token ("Missing or invalid token.")
- 404 unknown machine
- 501 Proxmox is not configured on the backend ("Proxmox is not configured."). Also returned for Proxmox machines when Proxmox is not set up.
- 502 the target could not be reached (Proxmox, network, SSH), or Proxmox refused the action. The message says which.

The backend checks the rules on every request and never trusts the app's confirmation dialog.

### GET /api/notifications?since=...

Failed actions and checks, newest first, for the Notifications page (the example message is illustrative). Each entry: `time`, `level` (`info`, `warning` or `error`), `machine_id` (or `null`) and `message`. `since` is the time the app opened, so only newer entries are shown.

```json
[
  { "time": "2026-12-22T12:04:10+00:00", "level": "error", "machine_id": "minecraft",
    "message": "Minecraft VM: start failed: no space left on device" }
]
```

### Docker containers module

Only for machines with `modules: [docker]`. The machine data carries `modules`.

- `GET /api/machines/{id}/docker/containers`: list of `{ id, name, image, state, running }`.
- `POST /api/machines/{id}/docker/containers/{container}/{start|stop|restart}`: `{ "ok": true, "message": "..." }`.
- `GET /api/machines/{id}/docker/containers/{container}/logs?tail=300`: `{ "logs": "..." }`.

A 502 means Docker could not be reached; the app shows the message as "unreachable".

### GET /api/logs?limit=200&since=...

Recent backend log entries, newest first, for the logs page (`limit` is 1 to 1000, default 200). `since` is an ISO 8601 time with a timezone. Each entry:

```json
{ "time": "2026-12-22T11:57:45+00:00", "level": "INFO", "logger": "homelab", "message": "power accepted action=shutdown machine=minecraft" }
```

Power requests, accepted and failed, are in here with the machine id, and so is every machine status change.

## SSH button
The backend never opens SSH connections for the app. It only provides the details, and the terminal runs on the user's own computer.

1. The machine has `ssh` set, so the app shows an SSH button on its card and detail page. If `ssh` is `null` and `ssh_hint` is set, the button is shown greyed out with the hint as its tooltip.
2. On click, the app builds the command from the machine data: `ssh <user>@<address> -p <port>`. The address is `tailscale_ip` if set, otherwise `local_ip`.
3. The app opens the computer's terminal running that command. The terminal asks for the machine's SSH password, which the user types in.
4. No SSH password or key is stored by the backend or the app. The backend never opens SSH connections.

Launchers:
- Linux: the first of `gnome-terminal`, `konsole`, `xfce4-terminal` or `xterm` found on the PATH.
- Windows: `wt.exe` (Windows Terminal) if it is on the PATH, otherwise `cmd`. Written but not yet tested on Windows.
- macOS: not implemented. The SSH button reports that no launcher exists.

Notes:
- The button is disabled when the machine is offline.
- Android and iOS have no system terminal to open, so the SSH button is desktop only for now.

## Releases
The app is called INFRASTRUCTURE. Its version comes from `frontend/Cargo.toml`, and the update banner only shows when the backend reports a newer version.

1. Bump `version` in `frontend/Cargo.toml` (for example 0.2.0).
2. Run `frontend/scripts/package.sh`. It builds the release and writes `frontend/dist/infrastructure-<version>-linux-x86_64.tar.gz` and a `.sha256` file.
3. Create the GitHub release and attach both files: `gh release create v<version> frontend/dist/infrastructure-<version>-linux-x86_64.tar.gz frontend/dist/infrastructure-<version>-linux-x86_64.tar.gz.sha256`. The repo is public, so no login is needed to download.
4. Nothing to do on the Pi. The backend asks GitHub for the latest release (`APP_RELEASE_REPO`, default `Luissoares11/infrastructure`) and caches the answer for an hour. `backend/data/app/latest.json` is only a fallback for when GitHub can't be reached.
5. Commit the version bump and the docs.

## Known gaps
- **Docker module on a real host:** tested in the app with a mock backend (the list, actions and logs screens), and the unreachable path with a real machine. The SSH login to a real Docker host is not set up yet (key and known_hosts on the backend).
- **Windows and macOS terminal launchers:** the Windows one is written but untested. The macOS one is not done.
- **Badge and fade checks:** the sidebar fade and unseen badges are not yet verified in every state.
- **Settings file:** stored in plain text (mode 600), with the token in it.
