# Modules: Docker containers

## Modules page

Each machine has a Modules page. A module is an optional panel for something that machine runs.
"Docker containers" is the first one. A Minecraft panel can be another later.

## Docker containers module

A control panel for the machine's containers.

- List all containers, running and stopped
- Show the status of each one
- Start, stop, restart
- View logs

## How it works

`app → backend → SSH → Docker on the machine`

- The backend uses the Docker SDK for Python (`pip install docker`).
- One SSH key on the backend, its public key on every Docker machine.
- The SSH user must be in the `docker` group (effectively root).

## machines.yaml

New attribute: `modules`, a list. No list means no modules.
The backend only connects to Docker on machines that list `docker`.

```yaml
# example entries, keep your existing fields
- name: dashboard-vm
  modules: [docker]

- name: nas
  modules: []
```

## Notes

- Set timeouts and query machines in parallel.
- An unreachable machine shows as unreachable, not as having stopped containers.
- Never expose the Docker API on port 2375.