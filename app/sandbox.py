"""Low-level sandbox primitives: the isolated docker network and the firewall
rule that blocks egress from run-phase containers.

Security model
--------------
* Dependencies are installed in a short-lived *build* container that runs on the
  default bridge network (it needs the internet for ``npm install`` / ``pip
  install``) but publishes no ports.
* The long-lived *run* container is attached to :data:`config.SANDBOX_NETWORK`.
  A rule in the iptables ``DOCKER-USER`` chain DROPs every NEW connection whose
  source is the sandbox subnet, so user code cannot initiate outbound traffic
  (no scanning, no DDoS, no data exfiltration, no crypto-mining pools).
  Inbound traffic to a published port still works because the reply packets are
  part of an ESTABLISHED connection, not NEW.
"""
from __future__ import annotations

import shutil
import subprocess

from . import config


def _run(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=check, capture_output=True, text=True)


def docker_available() -> bool:
    if shutil.which("docker") is None:
        return False
    return _run(["docker", "info"], check=False).returncode == 0


def ensure_network() -> None:
    """Create the isolated docker network if it does not already exist."""
    exists = _run(
        ["docker", "network", "inspect", config.SANDBOX_NETWORK], check=False
    ).returncode == 0
    if not exists:
        _run(
            [
                "docker",
                "network",
                "create",
                "--driver",
                "bridge",
                "--subnet",
                config.SANDBOX_SUBNET,
                config.SANDBOX_NETWORK,
            ]
        )


def _egress_rule(action: str) -> list[str]:
    # action is "-C" (check), "-I" (insert) or "-D" (delete)
    return [
        "iptables",
        action,
        "DOCKER-USER",
        "-s",
        config.SANDBOX_SUBNET,
        "-m",
        "conntrack",
        "--ctstate",
        "NEW",
        "-j",
        "DROP",
    ]


def ensure_egress_blocked() -> bool:
    """Install the DOCKER-USER DROP rule that blocks outbound traffic from the
    sandbox subnet. Returns True if the rule is in place, False otherwise.

    Uses ``sudo`` because iptables requires root. If it cannot be applied the
    caller decides whether to proceed (the platform still applies many other
    isolation layers).
    """
    check = subprocess.run(
        ["sudo", "-n", *_egress_rule("-C")], capture_output=True, text=True
    )
    if check.returncode == 0:
        return True  # already present
    inserted = subprocess.run(
        ["sudo", "-n", *_egress_rule("-I")], capture_output=True, text=True
    )
    return inserted.returncode == 0


def egress_blocked() -> bool:
    check = subprocess.run(
        ["sudo", "-n", *_egress_rule("-C")], capture_output=True, text=True
    )
    return check.returncode == 0
