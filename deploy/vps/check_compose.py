# ruff: noqa: T201 - a script: it reports on stdout
"""Refuse a stack that reaches outside itself, before it is started (deploy.yml).

Reads ``docker compose config --format json`` on stdin. Two stacks share the server
(production and staging), and a staging deploy runs whatever master holds without a person
looking at it at deploy time: its compose.yaml must not mount host paths (the other stack's
.env, the Docker socket), use another project's volumes or networks, or ask for privileges or
the host's namespaces. Exits 1 with the reasons. The only host paths allowed are the journal,
read only, for the log collector (JOURNAL below).
"""

import json
import sys

ESCALATIONS = ("privileged", "cap_add", "devices", "userns_mode")
HOST_NAMESPACES = ("pid", "ipc", "network_mode", "uts")
LOOPBACK_HOSTS = {"127.0.0.1", "::1"}
# The one exception: the log collector reads the server's journal, read only, and keeps only
# its own stack's lines (its `matches` in compose.yaml).
JOURNAL_READER = "alloy"
JOURNAL = {("/var/log/journal", "/var/log/journal"), ("/etc/machine-id", "/etc/machine-id")}


def _allowed_bind(name: str, volume: dict) -> bool:
    return (
        name == JOURNAL_READER
        and volume.get("read_only") is True
        and (volume.get("source"), volume.get("target")) in JOURNAL
    )


def _service_problems(name: str, service: dict) -> list[str]:
    found = [
        f"{name}: mounts the host path {volume.get('source')}"
        for volume in service.get("volumes", [])
        if volume.get("type") == "bind" and not _allowed_bind(name, volume)
    ]
    found += [f"{name}: sets {key}" for key in ESCALATIONS if service.get(key)]
    security_opt = service.get("security_opt") or []
    if "no-new-privileges:true" not in security_opt:
        found.append(f"{name}: missing security_opt no-new-privileges:true")
    for port in service.get("ports", []):
        if isinstance(port, dict):
            host_ip = str(port.get("host_ip") or "")
            if host_ip not in LOOPBACK_HOSTS:
                found.append(
                    f"{name}: publishes port {port.get('published')} on non-loopback host {host_ip or '*'}"
                )
        else:
            found.append(f"{name}: publishes port {port} without loopback host_ip")
    for key in HOST_NAMESPACES:
        value = str(service.get(key) or "")
        if value == "host" or value.startswith(("container:", "service:")):
            found.append(f"{name}: {key} {value}")
    return found


def _inline_configs_in_read_only(name: str, service: dict, configs: dict) -> list[str]:
    """Compose refuses to start a read-only service with an inline config (only `file` works)."""
    if not service.get("read_only"):
        return []
    return [
        f"{name}: read_only with inline config {ref.get('source')} (Compose won't start it)"
        for ref in service.get("configs", [])
        if "file" not in (configs.get(ref.get("source")) or {})
    ]


def problems(config: dict) -> list[str]:
    found = []
    configs = config.get("configs") or {}
    for name, service in config.get("services", {}).items():
        found += _service_problems(name, service)
        found += _inline_configs_in_read_only(name, service, configs)
    for kind in ("volumes", "networks"):
        found += [
            f"{kind[:-1]} {name} is external"
            for name, spec in (config.get(kind) or {}).items()
            if (spec or {}).get("external")
        ]
    return found


if __name__ == "__main__":
    reasons = problems(json.load(sys.stdin))
    if reasons:
        sys.exit("compose.yaml reaches outside its stack:\n  " + "\n  ".join(reasons))
    print("compose.yaml stays inside its stack")
