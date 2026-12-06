# ruff: noqa: T201 - a script: it reports on stdout
"""Refuse a stack that reaches outside itself, before it is started (deploy.yml).

Reads ``docker compose config --format json`` on stdin. Two stacks share the server
(production and staging), and a staging deploy runs whatever master holds without a person
looking at it at deploy time: its compose.yaml must not mount host paths (the other stack's
.env, the Docker socket), use another project's volumes or networks, or ask for privileges or
the host's namespaces. Exits 1 with the reasons. The only host paths allowed are the journal,
read only, for the log collector (JOURNAL below).
"""

import argparse
import json
import sys

ESCALATIONS = ("privileged", "cap_add", "devices", "userns_mode")
HOST_NAMESPACES = ("pid", "ipc", "network_mode", "uts")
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
    for key in HOST_NAMESPACES:
        value = str(service.get(key) or "")
        if value == "host" or value.startswith(("container:", "service:")):
            found.append(f"{name}: {key} {value}")
    return found


def problems(config: dict) -> list[str]:
    found = []
    for name, service in config.get("services", {}).items():
        found += _service_problems(name, service)
    for kind in ("volumes", "networks"):
        found += [
            f"{kind[:-1]} {name} is external"
            for name, spec in (config.get(kind) or {}).items()
            if (spec or {}).get("external")
        ]
    return found


def core_only_problems(config: dict) -> list[str]:
    services = config.get("services", {})
    required = {"core-api", "core-worker", "core-migrate", "idp-worker", "fraud-worker", "web"}
    found = [f"missing Core-only service: {name}" for name in sorted(required - services.keys())]
    found.extend(
        f"original IDP service is active: {name}"
        for name in sorted({"api", "worker", "migrate"} & services.keys())
    )
    for name, module in (
        ("idp-worker", "repody.extraction_worker"),
        ("fraud-worker", "repody_fraud.worker"),
    ):
        worker = services.get(name, {})
        if worker.get("command") != ["python", "-m", module]:
            found.append(f"{name} must run the {module} entry point")
        if any(key.endswith("DATABASE_URL") for key in worker.get("environment", {})):
            found.append(f"{name} has an application database credential")
        if {"postgres", "module-postgres"} & worker.get("depends_on", {}).keys():
            found.append(f"{name} depends directly on Postgres")
    web_env = services.get("web", {}).get("environment", {})
    if (
        web_env.get("INTERNAL_API_URL") != ""
        or web_env.get("INTERNAL_CORE_API_URL") != "http://core-api:8000"
    ):
        found.append("the web service must route application traffic through Core")
    return found


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--core-only", action="store_true")
    config = json.load(sys.stdin)
    reasons = problems(config)
    if parser.parse_args().core_only:
        reasons.extend(core_only_problems(config))
    if reasons:
        sys.exit("compose.yaml failed the deploy gate:\n  " + "\n  ".join(reasons))
    print("compose.yaml stays inside its stack")
