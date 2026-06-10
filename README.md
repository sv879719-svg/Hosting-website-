# Sandbox Hosting

A small hosting platform: upload a `.zip` containing a **Python** or **Node.js**
app and it is built and run **for real** — but inside a hardened, isolated
**Docker sandbox** so untrusted code cannot harm the host or attack others.

> Why the sandbox? Uploaded Python/Node code can do *anything* (delete files,
> attack other servers, mine crypto, steal data). Running arbitrary uploads with
> no isolation would get the host compromised within minutes. The sandbox lets
> the code run while containing what it can do.

## Features

- Upload a `.zip` from a web dashboard, get a live URL at `/d/<id>/`.
- Auto-detects the runtime:
  - **Node** — `index.js` / `package.json` (`npm start` if a `start` script exists, deps via `npm install`).
  - **Python** — `main.py` / `app.py` / `bot.py` / `server.py` / `run.py` (deps via `requirements.txt`).
- Live logs, stop and delete from the dashboard.
- One public URL serves the dashboard **and** every deployed app (reverse proxy).

## Isolation / security model

| Layer | What it does |
|-------|--------------|
| `--user` non-root | code runs as an unprivileged uid |
| isolated network + firewall | **no outbound network** from run containers (no scanning/DDoS/exfil) |
| `--memory`, `--cpus`, `--memory-swap` | bounded RAM & CPU |
| `--pids-limit` | fork-bomb protection |
| `--cap-drop ALL`, `--security-opt no-new-privileges` | no Linux capabilities / privilege escalation |
| `--read-only` + tmpfs | read-only root filesystem |
| ports bound to `127.0.0.1` | apps never bind a public interface directly |
| TTL reaper | containers are stopped automatically after a time limit |
| safe unzip | rejects path traversal, symlinks and zip bombs |

Dependency installation (the **build** phase) runs in a separate, resource-limited
container *with* internet (needed for `npm`/`pip`); the long-running **run** phase
has its egress blocked.

Egress blocking is enforced with an iptables rule in the `DOCKER-USER` chain that
DROPs new connections originating from the sandbox subnet. This requires
privileges to install; if it cannot be applied the dashboard shows the
`egress blocked` badge only when it is actually active.

## Requirements

- Docker (the host running this app needs access to the Docker daemon)
- Python 3.11+

## Run locally

```bash
uv sync                       # or: pip install -e .
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
# open http://localhost:8000
```

To enable outbound-network blocking for deployed apps, the process that starts
the server needs passwordless `sudo iptables` access (it installs one
`DOCKER-USER` rule on startup).

## Try it

Zip one of the examples and upload it:

```bash
(cd examples/node-hello && zip -r /tmp/node-hello.zip .)
(cd examples/python-hello && zip -r /tmp/python-hello.zip .)
```

Upload via the dashboard, then click **open ↗**.

## Your app must…

- listen on the port given by the `PORT` environment variable, on `0.0.0.0`.
- for web apps, keep running; plain scripts also work — they run, exit, and you
  can read their output under **Logs**.

## Tests

```bash
uv run pytest        # unit tests (no Docker required)
```

## Configuration

All limits are environment variables — see [`app/config.py`](app/config.py)
(upload size, memory/CPU/pids limits, build timeout, deployment TTL, etc.).
