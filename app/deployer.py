"""Deployment manager: validates uploads, builds dependencies and runs each
app inside a hardened Docker container.

Isolation layers applied to every run container:
    --user <non-root>          run as an unprivileged uid
    --network sandboxnet       egress blocked at the firewall (see sandbox.py)
    --memory / --cpus          bounded RAM and CPU
    --pids-limit               bounded process count (fork-bomb protection)
    --cap-drop ALL             no Linux capabilities
    --security-opt no-new-privileges
    --read-only + tmpfs        read-only root filesystem
    publish to 127.0.0.1 only  ports are never bound to a public interface
    TTL reaper                 containers are killed after a time limit
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import subprocess
import threading
import time
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

from . import config, sandbox


class DeployError(Exception):
    """Raised for user-facing deployment problems (bad zip, no entrypoint...)."""


@dataclass
class Deployment:
    id: str
    name: str
    runtime: str  # "python" | "node"
    run_cmd: str
    status: str = "pending"  # pending|building|running|exited|failed|stopped
    host_port: Optional[int] = None
    created_at: float = field(default_factory=time.time)
    message: str = ""

    @property
    def container_name(self) -> str:
        return f"deploy_{self.id}"


def _run(cmd: list[str], timeout: Optional[int] = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _free_port() -> int:
    """Find a free TCP port on the loopback interface within the configured range."""
    for _ in range(200):
        port = secrets.choice(range(config.HOST_PORT_MIN, config.HOST_PORT_MAX + 1))
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise DeployError("No free host port available")


def _safe_extract(zip_path: Path, dest: Path) -> None:
    """Extract a zip while defending against path traversal (zip-slip), symlinks
    and zip bombs."""
    dest = dest.resolve()
    total = 0
    with zipfile.ZipFile(zip_path) as zf:
        infos = zf.infolist()
        if len(infos) > config.MAX_FILES:
            raise DeployError(f"Zip has too many entries (>{config.MAX_FILES})")
        for info in infos:
            name = info.filename
            if name.startswith("/") or ".." in Path(name).parts:
                raise DeployError(f"Unsafe path in zip: {name}")
            # Reject symlinks (stored in the high bits of external_attr).
            mode = info.external_attr >> 16
            if mode & 0o170000 == 0o120000:
                raise DeployError(f"Symlinks are not allowed: {name}")
            total += info.file_size
            if total > config.MAX_EXTRACTED_BYTES:
                raise DeployError("Extracted contents exceed the size limit")
            target = (dest / name).resolve()
            if not str(target).startswith(str(dest)):
                raise DeployError(f"Unsafe path in zip: {name}")
        zf.extractall(dest)


def _project_root(app_dir: Path) -> Path:
    """If the zip contains a single top-level folder, treat that as the root."""
    entries = [p for p in app_dir.iterdir() if p.name != "__MACOSX"]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return app_dir


def _detect(root: Path) -> tuple[str, str, str, str]:
    """Return (runtime, image, build_cmd, run_cmd) for the project."""
    pkg = root / "package.json"
    index_js = root / "index.js"
    if pkg.exists() or index_js.exists():
        build_cmd = ""
        run_cmd = "node index.js"
        if pkg.exists():
            try:
                data = json.loads(pkg.read_text())
            except json.JSONDecodeError as exc:
                raise DeployError(f"Invalid package.json: {exc}") from exc
            if data.get("dependencies") or data.get("devDependencies"):
                build_cmd = "npm install --no-audit --no-fund --loglevel=error"
            scripts = data.get("scripts") or {}
            if "start" in scripts:
                run_cmd = "npm start"
            elif data.get("main"):
                run_cmd = f"node {data['main']}"
        if run_cmd == "node index.js" and not index_js.exists():
            raise DeployError("Node project found but no start script / index.js")
        return "node", config.NODE_IMAGE, build_cmd, run_cmd

    py_entry = None
    for candidate in ("main.py", "app.py", "bot.py", "server.py", "run.py"):
        if (root / candidate).exists():
            py_entry = candidate
            break
    if py_entry or (root / "requirements.txt").exists():
        if py_entry is None:
            raise DeployError(
                "requirements.txt found but no entrypoint "
                "(expected one of: main.py, app.py, bot.py, server.py, run.py)"
            )
        build_cmd = ""
        if (root / "requirements.txt").exists():
            build_cmd = "pip install --no-cache-dir --target=/app/.pydeps -r requirements.txt"
        run_cmd = f"python -u {py_entry}"
        return "python", config.PYTHON_IMAGE, build_cmd, run_cmd

    raise DeployError(
        "Could not detect a Python or Node app. Include one of: "
        "index.js/package.json (Node) or main.py/app.py/requirements.txt (Python)."
    )


class DeploymentManager:
    def __init__(self) -> None:
        self._deployments: dict[str, Deployment] = {}
        self._lock = threading.Lock()
        config.APPS_DIR.mkdir(parents=True, exist_ok=True)
        self._load()

    # ----- persistence -----
    def _load(self) -> None:
        if config.META_FILE.exists():
            try:
                raw = json.loads(config.META_FILE.read_text())
                for d in raw:
                    dep = Deployment(**d)
                    self._deployments[dep.id] = dep
            except (json.JSONDecodeError, TypeError):
                pass

    def _save(self) -> None:
        config.META_FILE.parent.mkdir(parents=True, exist_ok=True)
        config.META_FILE.write_text(
            json.dumps([asdict(d) for d in self._deployments.values()], indent=2)
        )

    # ----- queries -----
    def list(self) -> list[Deployment]:
        for dep in self._deployments.values():
            self._refresh_status(dep)
        return sorted(self._deployments.values(), key=lambda d: d.created_at, reverse=True)

    def get(self, dep_id: str) -> Optional[Deployment]:
        dep = self._deployments.get(dep_id)
        if dep:
            self._refresh_status(dep)
        return dep

    def _refresh_status(self, dep: Deployment) -> None:
        if dep.status in ("failed", "stopped", "pending", "building"):
            return
        res = _run(
            ["docker", "inspect", "-f", "{{.State.Status}}", dep.container_name]
        )
        if res.returncode != 0:
            dep.status = "stopped"
            return
        state = res.stdout.strip()
        if state == "running":
            dep.status = "running"
        elif state in ("exited", "dead"):
            dep.status = "exited"

    def logs(self, dep_id: str, tail: int = 400) -> str:
        dep = self._deployments.get(dep_id)
        if not dep:
            return ""
        res = _run(["docker", "logs", "--tail", str(tail), dep.container_name])
        return (res.stdout or "") + (res.stderr or "")

    def running_count(self) -> int:
        return sum(1 for d in self.list() if d.status == "running")

    # ----- lifecycle -----
    def create(self, zip_bytes: bytes, name: str) -> Deployment:
        if len(zip_bytes) > config.MAX_UPLOAD_BYTES:
            raise DeployError("Upload exceeds the maximum allowed size")
        if self.running_count() >= config.MAX_RUNNING_DEPLOYMENTS:
            raise DeployError("Too many running deployments; try again later")

        dep_id = secrets.token_hex(6)
        app_dir = config.APPS_DIR / dep_id
        app_dir.mkdir(parents=True, exist_ok=True)
        zip_path = app_dir / "_upload.zip"
        zip_path.write_bytes(zip_bytes)

        clean_name = (name or "app").strip()[:40] or "app"
        dep = Deployment(id=dep_id, name=clean_name, runtime="?", run_cmd="")
        with self._lock:
            self._deployments[dep_id] = dep
            self._save()

        try:
            extract_dir = app_dir / "src"
            extract_dir.mkdir(exist_ok=True)
            _safe_extract(zip_path, extract_dir)
            zip_path.unlink(missing_ok=True)
            root = _project_root(extract_dir)
            runtime, image, build_cmd, run_cmd = _detect(root)
            dep.runtime = runtime
            dep.run_cmd = run_cmd
            self._save()

            if build_cmd:
                dep.status = "building"
                self._save()
                self._build(root, image, build_cmd)

            self._start(dep, root, image, run_cmd)
        except DeployError as exc:
            dep.status = "failed"
            dep.message = str(exc)
            self._save()
            raise
        except subprocess.TimeoutExpired:
            dep.status = "failed"
            dep.message = "Build timed out"
            self._save()
            raise DeployError("Build timed out") from None
        return dep

    def _build(self, root: Path, image: str, build_cmd: str) -> None:
        uid, gid = os.getuid(), os.getgid()
        cmd = [
            "docker", "run", "--rm",
            "--label", config.CONTAINER_LABEL,
            "-u", f"{uid}:{gid}",
            "--memory", config.MEMORY_LIMIT,
            "--pids-limit", str(config.PIDS_LIMIT),
            "--security-opt", "no-new-privileges",
            "-e", "HOME=/tmp",
            "-e", "npm_config_cache=/tmp/.npm",
            "-v", f"{root}:/app",
            "-w", "/app",
            image, "sh", "-c", build_cmd,
        ]
        res = _run(cmd, timeout=config.BUILD_TIMEOUT_SECONDS)
        if res.returncode != 0:
            raise DeployError(
                "Dependency install failed:\n" + (res.stderr or res.stdout)[-2000:]
            )

    def _start(self, dep: Deployment, root: Path, image: str, run_cmd: str) -> None:
        sandbox.ensure_network()
        port = _free_port()
        uid, gid = os.getuid(), os.getgid()
        cmd = [
            "docker", "run", "-d",
            "--name", dep.container_name,
            "--label", config.CONTAINER_LABEL,
            "--network", config.SANDBOX_NETWORK,
            "-p", f"127.0.0.1:{port}:{config.CONTAINER_PORT}",
            "-u", f"{uid}:{gid}",
            "--memory", config.MEMORY_LIMIT,
            "--memory-swap", config.MEMORY_LIMIT,
            "--cpus", config.CPU_LIMIT,
            "--pids-limit", str(config.PIDS_LIMIT),
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--read-only",
            "--tmpfs", f"/tmp:rw,size={config.TMPFS_SIZE},mode=1777",
            "-v", f"{root}:/app",
            "-w", "/app",
            "-e", f"PORT={config.CONTAINER_PORT}",
            "-e", "HOME=/tmp",
            "-e", "PYTHONPATH=/app/.pydeps",
            "-e", "NODE_ENV=production",
            image, "sh", "-c", run_cmd,
        ]
        res = _run(cmd)
        if res.returncode != 0:
            raise DeployError("Failed to start container:\n" + (res.stderr or res.stdout))
        dep.host_port = port
        dep.status = "running"
        dep.message = ""
        self._save()

    def stop(self, dep_id: str) -> bool:
        dep = self._deployments.get(dep_id)
        if not dep:
            return False
        _run(["docker", "rm", "-f", dep.container_name])
        dep.status = "stopped"
        self._save()
        return True

    def delete(self, dep_id: str) -> bool:
        dep = self._deployments.get(dep_id)
        if not dep:
            return False
        _run(["docker", "rm", "-f", dep.container_name])
        shutil.rmtree(config.APPS_DIR / dep_id, ignore_errors=True)
        with self._lock:
            self._deployments.pop(dep_id, None)
            self._save()
        return True

    def reap_expired(self) -> None:
        """Stop containers that have exceeded the TTL."""
        now = time.time()
        for dep in list(self._deployments.values()):
            if dep.status == "running" and now - dep.created_at > config.DEPLOY_TTL_SECONDS:
                _run(["docker", "rm", "-f", dep.container_name])
                dep.status = "stopped"
                dep.message = "Stopped automatically after reaching the time limit"
        self._save()
