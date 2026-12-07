# ruff: noqa: T201, S603, S607 - a script: it prints progress and runs the Modal CLI
"""Pre-warm the deployed NuExtract app after a deploy, so the slow starts that build its memory
snapshots (2-3 per GPU type, one per worker type, https://modal.com/docs/guide/memory-snapshots) happen here and not
on a client's run.

It calls the *deployed* app (snapshots are only made for deployed apps, never for `modal run`),
then stops its container, so each call is a fresh start. Each line says how long a start took:
minutes while a snapshot is built, seconds once one is restored.

Then it sets the environment's idle time (IDLE_SECONDS), which a deploy resets to the app's own
10 minutes (Modal: `update_autoscaler`). Staging's model serves only tests (a smoke test after
each merge): it stops after 2 minutes idle instead of 10, the idle GPU time that was most of its
cost. Production keeps 10, so a person testing in the builder keeps a warm model.

    uv run --no-project --no-build --with-requirements deploy/modal/requirements.txt \
        python deploy/modal/prewarm.py --env staging
"""

import argparse
import json
import re
import subprocess
import time

import modal

APP = "repody-nuextract"
ENVIRONMENTS = ("main", "staging")
CONTAINER_ID = re.compile(r"ta-[A-Za-z0-9]+")
# Idle seconds before the model's container stops, per environment; None keeps the app's own.
IDLE_SECONDS: dict[str, int | None] = {"main": None, "staging": 2 * 60}


def modal_cli(*args: str) -> str:
    # Arguments are this file's constants, an environment from ENVIRONMENTS (argparse choices)
    # and container ids matching CONTAINER_ID: nothing free-form reaches the command line.
    return subprocess.run(  # NOSONAR
        ["modal", *args], capture_output=True, text=True, check=True
    ).stdout


def deployed_app_id(env: str) -> str:
    apps = json.loads(modal_cli("app", "list", "--env", env, "--json"))
    app_id = next(
        (a["app_id"] for a in apps if a["description"] == APP and a["state"] == "deployed"),
        None,
    )
    if app_id is None:
        raise RuntimeError(f"No deployed Modal app {APP!r} found in environment {env!r}.")
    return app_id


def stop_containers(env: str, app_id: str, *, timeout_seconds: float = 180.0) -> None:
    """Stop the app's containers and wait until none is left, so the next call starts cold."""
    deadline = time.monotonic() + timeout_seconds
    while True:
        containers = json.loads(modal_cli("container", "list", "--env", env, "--json"))
        ids = [
            c["container_id"]
            for c in containers
            if c["app_id"] == app_id and CONTAINER_ID.fullmatch(c["container_id"])
        ]
        if not ids:
            return
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"Containers {ids} for {APP!r} did not stop within {timeout_seconds:.0f}s."
            )
        for container_id in ids:
            subprocess.run(["modal", "container", "stop", container_id, "--yes"], check=False)
        time.sleep(5)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--env", choices=ENVIRONMENTS, default="main", help="Modal environment (main is production)"
    )
    parser.add_argument("--starts", type=int, choices=range(1, 11), default=8, metavar="1-10")
    args = parser.parse_args()

    app_id = deployed_app_id(args.env)
    vllm = modal.Cls.from_name(APP, "Vllm", environment_name=args.env)
    # Apply the environment's idle timeout BEFORE prewarming so a mid-loop failure never leaves
    # staging running on production's 10-minute scaledown window (ADR 016 A12).
    if (idle := IDLE_SECONDS[args.env]) is not None:
        settings = vllm().update_autoscaler(scaledown_window=idle)
        print(f"{args.env}: the model stops after {settings.scaledown_window} s idle", flush=True)
    stop_containers(args.env, app_id)
    for start in range(1, args.starts + 1):
        began = time.monotonic()
        vllm().ping.remote()
        print(f"start {start}: ready in {time.monotonic() - began:.0f} s", flush=True)
        stop_containers(args.env, app_id)


if __name__ == "__main__":
    main()
