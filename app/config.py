"""Central configuration for the sandbox hosting platform.

All security-relevant limits live here so they are easy to audit and tune.
Values can be overridden with environment variables.
"""
from __future__ import annotations

import os
from pathlib import Path


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


# Where uploaded apps are extracted and metadata is stored. Kept OUTSIDE the
# repo so user code is never committed.
DATA_DIR = Path(os.environ.get("SANDBOX_DATA_DIR", str(Path.home() / ".sandbox_deploy_data")))

# --- Upload limits (defence against zip bombs / abuse) ---
MAX_UPLOAD_BYTES = _env_int("SANDBOX_MAX_UPLOAD_BYTES", 50 * 1024 * 1024)  # 50 MB zip
MAX_EXTRACTED_BYTES = _env_int("SANDBOX_MAX_EXTRACTED_BYTES", 300 * 1024 * 1024)  # 300 MB
MAX_FILES = _env_int("SANDBOX_MAX_FILES", 5000)

# --- Runtime sandbox limits (per deployment container) ---
MEMORY_LIMIT = os.environ.get("SANDBOX_MEMORY_LIMIT", "256m")
CPU_LIMIT = os.environ.get("SANDBOX_CPU_LIMIT", "0.5")
PIDS_LIMIT = _env_int("SANDBOX_PIDS_LIMIT", 128)
TMPFS_SIZE = os.environ.get("SANDBOX_TMPFS_SIZE", "64m")

# How long a build (dependency install) may run.
BUILD_TIMEOUT_SECONDS = _env_int("SANDBOX_BUILD_TIMEOUT", 300)
# How long a running deployment lives before it is automatically reaped.
DEPLOY_TTL_SECONDS = _env_int("SANDBOX_DEPLOY_TTL", 30 * 60)
# Maximum number of deployments that may run at the same time.
MAX_RUNNING_DEPLOYMENTS = _env_int("SANDBOX_MAX_RUNNING", 20)

# --- Docker images used to build/run user code ---
PYTHON_IMAGE = os.environ.get("SANDBOX_PYTHON_IMAGE", "python:3.12-slim")
NODE_IMAGE = os.environ.get("SANDBOX_NODE_IMAGE", "node:22-slim")

# Isolated docker network whose egress is blocked at the firewall (see sandbox.py).
# Run-phase containers attach here so they CANNOT initiate outbound connections.
SANDBOX_NETWORK = os.environ.get("SANDBOX_NETWORK", "sandboxnet")
SANDBOX_SUBNET = os.environ.get("SANDBOX_SUBNET", "172.31.231.0/24")

# The container always listens on this port; we publish it to a random host port.
CONTAINER_PORT = _env_int("SANDBOX_CONTAINER_PORT", 8080)
# Host port range used for published deployment ports (bound to 127.0.0.1 only).
HOST_PORT_MIN = _env_int("SANDBOX_HOST_PORT_MIN", 21000)
HOST_PORT_MAX = _env_int("SANDBOX_HOST_PORT_MAX", 21999)

# Label applied to all containers we create, for discovery / cleanup.
CONTAINER_LABEL = "sandbox-hosting=1"

APPS_DIR = DATA_DIR / "apps"
META_FILE = DATA_DIR / "deployments.json"
