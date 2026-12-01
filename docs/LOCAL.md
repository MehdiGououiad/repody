# Run Repody on a laptop

`bun run platform` builds the images from your checkout and starts the whole product with
Docker Compose. The model (NuExtract3) runs on the host with llama-server. It works on Windows
and Linux. Every command: [COMMANDS.md](./COMMANDS.md).

## What runs where

| Part                                             | Where                                                                    |
| ------------------------------------------------ | ------------------------------------------------------------------------ |
| API, web app, worker                             | Containers built from this checkout (`repody-*:dev`, cached)             |
| Postgres, Hatchet Lite, SeaweedFS (S3), Keycloak | Containers ([`compose.yaml`](../compose.yaml))                           |
| Logs and errors: Grafana, Loki, Tempo, Bugsink   | Containers, on by default (`--no-obs` skips them)                        |
| NuExtract3 on `:8081`                            | The host: llama-server ([deploy/llamacpp](../deploy/llamacpp/README.md)) |

## Prerequisites (once)

1. **Docker Desktop**, running.
2. **Node 26** and **Bun 1.4.4**: `npm install --global bun@1.4.4`.
3. **llama-server** on `PATH`: `winget install ggml.llamacpp` on Windows, or
   [llama.cpp's build](https://github.com/ggml-org/llama.cpp) on Linux.
4. **The NuExtract3 GGUF files**: `bun run llamacpp:download` (needs the Hugging Face CLI), or
   download them from [numind/NuExtract3-GGUF](https://huggingface.co/numind/NuExtract3-GGUF).
   Then set `LLAMACPP_MODEL` and `LLAMACPP_MMPROJ` in `deploy/llamacpp/paths.local.env`.

`bun run platform` always sends extraction to `:8081` on the host: it rewrites
`AUDIT_INFERENCE_BASE_URL` in `backend/.env` at each start, and the containers reach the host at
`host.docker.internal:8081`. No GPU here? Run llama-server on another machine and forward its
port to the host's `:8081` (for example `ssh -L 8081:localhost:8081 gpu-box`), then start with
`--no-nuextract`. Without a model, everything but extraction works.

## Start

```bash
bun install
bun run platform setup    # once: writes the env files, builds the images
bun run platform          # checks everything (doctor), then starts the stack and the model
bun run platform status
```

`setup` writes these files from templates, with local-only passwords:

| File                              | From                             | Holds                               |
| --------------------------------- | -------------------------------- | ----------------------------------- |
| `backend/.env`                    | `deploy/env/compose.env.example` | API, Compose and model settings     |
| `.env.local`                      | `deploy/env.auth.example`        | The web app's sign-in (Better Auth) |
| `deploy/llamacpp/paths.local.env` | its `.example`                   | Where the GGUF files are            |

These defaults are for a trusted laptop only: do not expose the Compose ports to a network.

## Modular Compose profiles (Core + IDP + Fraud Shield)

To run isolated product module combinations locally or on a single on-premises host with separate
PostgreSQL databases (`repody_core`, `repody_idp`, `repody_fraud` + `pgvector`), use
[`deploy/compose.modules.yaml`](../deploy/compose.modules.yaml) with Compose profiles:

```bash
# 1. Build the module images you need with Buildx Bake:
docker buildx bake -f docker-bake.hcl platform --load      # core, backend, fraud, web, keycloak
docker buildx bake -f docker-bake.hcl fraud-only --load    # core, fraud, web, keycloak
docker buildx bake -f docker-bake.hcl idp --load           # core, backend, web, keycloak

# 2. Pick the local module set (Core and the web run in all three modes):
DEPLOYMENT_ENVIRONMENT=development COMPOSE_PROFILES=fraud \
  docker compose -f deploy/compose.modules.yaml up -d

DEPLOYMENT_ENVIRONMENT=development COMPOSE_PROFILES=idp \
  docker compose -f deploy/compose.modules.yaml up -d

DEPLOYMENT_ENVIRONMENT=development COMPOSE_PROFILES=idp,fraud \
  docker compose -f deploy/compose.modules.yaml up -d
```

Compose uses `COMPOSE_PROFILES` to start containers and tell Core which product modules are
installed. Core intersects that selection with the signed license. An explicit
`REPODY_ENABLED_MODULES` overrides the list passed to the application, for example when starting
profiles through command-line flags. Keep the two selections aligned. When changing an already
running project, stop the module containers you are disabling. [Docker Compose profiles](https://docs.docker.com/compose/how-tos/profiles/)

With built images and NuExtract3 reachable from Docker, run the three isolated mode checks:

```bash
uv run --locked python e2e/helpers/compose_mode_check.py
```

The test creates a temporary dual-module license and an isolated Compose project per mode.
It exercises both standalone modules and IDP-first orchestration through the actual web and
service containers, then removes the fixture projects and volumes.

Standalone Fraud scans use the CPU Fraud worker and Hatchet. Submit documents or structured fields
to `POST /api/fraud/v1/analyses` and expect `202 Accepted` with a job ID. Keep the same
`Idempotency-Key` when retrying a submission with the same inputs. Poll
`GET /api/fraud/v1/analyses/jobs/{id}` until the job is terminal. Completed jobs return an
`analysis_id` for the existing report endpoint. Use `POST /api/fraud/v1/analyses/jobs/{id}/cancel`
to cancel a queued or running scan. Run the queue checks with
`uv run --locked python e2e/helpers/compose_mode_check.py --mode fraud`. They cover acceptance
with the worker stopped, replay and conflict handling, cancellation, and recovery after a worker crash
between writing evidence and publishing the report. The Fraud worker sweeps abandoned attempt
evidence after the settling window and preserves evidence attached to completed reports.

Optional profiles add the Tier-3 GPU Fraud worker (`--profile fraud-gpu`) or bundled Keycloak OIDC
(`--profile oidc`). For Kubernetes/OpenShift modular installs, see [CLUSTER.md](./CLUSTER.md#modular-deployment-profiles).

## Sign in

| What       | Where                                                         |
| ---------- | ------------------------------------------------------------- |
| Web app    | http://localhost:3000, `operator@repody.local` / `repody-dev` |
| API health | http://localhost:8000/v1/healthz/live                         |
| Keycloak   | http://localhost:8080 (`admin` / `admin`)                     |
| Hatchet    | http://localhost:8888 (`admin@example.com` / `Admin123!!`)    |
| Grafana    | http://localhost:3030                                         |
| Bugsink    | http://localhost:8090, `admin@repody.local` / `repody-dev`    |

Use **`localhost`, not `127.0.0.1`**, in the browser: the sign-in cookies are tied to the host
name.

The web app reaches the API through its own `/api/v1/*` proxy (`INTERNAL_API_URL`), and the
API checks tokens against Keycloak on the Compose network, so the same images run in Compose
and on a cluster.

To report errors to the local Bugsink, create a project there, set its DSN as `BUGSINK_DSN` in
`backend/.env`, and run `bun run platform` again.

## Work on the code

```bash
bun run platform dev
```

Compose runs the data services and the worker. The API (uvicorn) and the web app (`next dev`)
run on the host and reload when you edit them. Ctrl+C stops those two;
`bun run platform stop` stops everything. Tests, layout and conventions:
[DEVELOPMENT.md](./DEVELOPMENT.md).

## Options

| Option            | Effect                                              |
| ----------------- | --------------------------------------------------- |
| `--no-nuextract`  | Do not start the host model (use a remote endpoint) |
| `--platform-only` | Containers only, no host model                      |
| `--no-obs`        | Skip Grafana, Loki, Tempo and Bugsink               |
| `--no-build`      | Start the images already built                      |

Pass them after `--`: `bun run platform -- --no-obs`.

To run a published release instead of your checkout, set `REPODY_BACKEND_IMAGE` and
`REPODY_WEB_IMAGE` to its images (GHCR, after `docker login ghcr.io`:
[deploy/registry/README.md](../deploy/registry/README.md)).

## Troubleshooting

| Symptom                         | Fix                                                                      |
| ------------------------------- | ------------------------------------------------------------------------ |
| `bun run platform doctor` fails | It says what is missing; start Docker Desktop and wait until it is ready |
| `llama-server` not found        | Install llama.cpp, then open a new terminal                              |
| The model is not ready          | Check the GGUF paths, then `bun run llamacpp:verify`                     |
| Sign-in loops or redirects      | Open http://localhost:3000, not 127.0.0.1                                |
| After recreating Keycloak       | Sign out and in again, or clear the `localhost` cookies                  |
| A port is in use                | `bun run platform stop`                                                  |
