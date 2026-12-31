# INFRASTRUCTURE

A personal control panel for a homelab. A small backend runs on a Raspberry Pi and reports on every machine in the lab: whether it's online, its CPU and RAM use, and its Docker containers. A native desktop app shows all of this and can start, shut down, or reboot machines.

- **Backend:** FastAPI service, runs in Docker on the Pi. See [backend/README.md](backend/README.md).
- **Desktop app:** Rust and Slint, Linux first. See [frontend/frontend.md](frontend/frontend.md).
- **Docker containers module:** list, start, stop, restart, and read logs over SSH. See [docker-module.md](docker-module.md).

## What it does

- Live status, CPU, and RAM for each machine, with a Pi, Proxmox VMs, and plain PCs supported.
- Power actions (start with Wake-on-LAN, shut down, reboot) with a confirmation step.
- Wake-on-LAN check on machines that need it.
- Docker containers per machine, with an allowlist so only chosen containers are visible.
- Notifications for failed actions and failed checks, and a log page.
- Update banner in the desktop app when a newer release exists on GitHub.

## Repository layout

```
.
├── backend/            FastAPI service (Python), Dockerfile and docker-compose.yml
│   ├── app/            Application code
│   ├── host/           Power helper for the Pi (systemd unit)
│   └── tests/          pytest suite, no live calls
├── frontend/           Desktop app (Rust + Slint)
│   ├── src/            Application code
│   ├── ui/             Slint layout
│   ├── assets/         Machine images and icons
│   └── scripts/        Release packaging
├── backend.md          Backend design notes
├── frontend.md         Desktop app design notes, API contract, release steps
└── docker-module.md    Docker containers module spec
```

## Getting started

**Backend** (on the machine that runs the service):

```bash
cd backend
#   create .env with HOMELAB_TOKEN=<a long random string>
#   create machines.yaml describing your machines (see backend/README.md)
docker compose up -d --build
```

Full setup, configuration, and API details are in [backend/README.md](backend/README.md).

**Desktop app** (Linux):

```bash
cd frontend
cargo run
```

On first start, open Settings and enter the backend URL and token. They are saved to `~/.config/homelab-app/settings.json` with file mode 600.

To build a release package, run `frontend/scripts/package.sh`. It writes a tarball and checksum to `frontend/dist/`.

## Security

- The backend needs a bearer token (`HOMELAB_TOKEN`) for every request. It refuses to start without one.
- Secrets live in `backend/.env`, machine details in `backend/machines.yaml`. Both are git-ignored, and so are the built files in `frontend/dist/`.
- The Pi's power helper is installed as a systemd service (`backend/host/`).
- Do not commit tokens, SSH keys, or real machine addresses. Use placeholders in examples.

## Status

Built for one homelab, so some parts are specific to it. Known gaps are listed at the end of [backend/README.md](backend/README.md) and [frontend/frontend.md](frontend/frontend.md). Windows and macOS builds of the desktop app are not packaged yet.


