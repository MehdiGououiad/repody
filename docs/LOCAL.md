# Run Repody on a laptop

`bun run platform` builds the images from your checkout and starts the whole product with
Docker Compose. The model (NuExtract3) runs on the host with llama-server. It works on Windows
and Linux. Every command: [COMMANDS.md](./COMMANDS.md).

## What runs where

| Part                                           | Where                                                                        |
| ---------------------------------------------- | ---------------------------------------------------------------------------- |
| Core API/worker, IDP & Fraud workers, web app  | Containers built from this checkout (`repody-*:dev`, cached)                 |
| Postgres 19, Hatchet Lite, SeaweedFS, Keycloak | Containers ([`deploy/compose.modules.yaml`](../deploy/compose.modules.yaml)) |
| NuExtract3 on `:8081`                          | The host: llama-server ([deploy/llamacpp](../deploy/llamacpp/README.md))     |

## Prerequisites (once)

1. **Docker Desktop**, running.
2. **Node 26** and **Bun 1.4.4**: `npm install --global bun@1.4.4`.
3. **llama-server** on `PATH`: `winget install ggml.llamacpp` on Windows, or
   [llama.cpp's build](https://github.com/ggml-org/llama.cpp) on Linux.
4. **The NuExtract3 GGUF files**: `bun run llamacpp:download` (needs the Hugging Face CLI), or
   download them from [numind/NuExtract3-GGUF](https://huggingface.co/numind/NuExtract3-GGUF).
   Then set `LLAMACPP_MODEL` and `LLAMACPP_MMPROJ` in `deploy/llamacpp/paths.local.env`.

`bun run platform` sends local IDP extraction to `:8081` on the host
(`host.docker.internal:8081/v1`) unless `IDP_INFERENCE_BASE_URL` is set in `.env.platform.local`.
No GPU here? Run llama-server on another machine and forward its port to the host's `:8081` (for
example `ssh -L 8081:localhost:8081 gpu-box`), then start with `--no-nuextract`. Without a model,
everything but extraction works.

## Start

```bash
bun install
bun run platform setup    # once: generates .env.platform.local and builds the 5 images
bun run platform          # starts Core, IDP & Fraud workers, Web, Keycloak, Hatchet + model
bun run platform status
```

`setup` generates private local credentials and an ephemeral Ed25519 dev license automatically:

| File                              | Source                                 | Holds                                             |
| --------------------------------- | -------------------------------------- | ------------------------------------------------- |
| `.env.platform.local`             | `deploy/scripts/local-platform-env.py` | Local DB, S3, Hatchet, OIDC & dev license secrets |
| `deploy/llamacpp/paths.local.env` | its `.example`                         | Where the GGUF files are                          |

These defaults are for a trusted laptop only: do not expose the Compose ports to a network.

## Modular Compose profiles (Core + IDP + Fraud Shield)

To run isolated product module combinations locally or on a single on-premises host on one
PostgreSQL 19 cluster (`repody_core` only; IDP and Fraud workers are stateless), use
[`deploy/compose.modules.yaml`](../deploy/compose.modules.yaml) with Compose profiles:

```bash
# 1. Build the module images you need with Buildx Bake:
docker buildx bake -f docker-bake.hcl platform --load      # core, idp, fraud, web, keycloak
docker buildx bake -f docker-bake.hcl fraud-only --load    # core, fraud, web, keycloak
docker buildx bake -f docker-bake.hcl idp-only --load      # core, idp, web, keycloak

# 2. Pick the local module set (Core and the web run in all three modes). Compose needs the
#    generated passwords from `bun run platform setup`: pass `--env-file .env.platform.local`.
DEPLOYMENT_ENVIRONMENT=development REPODY_ENABLED_MODULES=fraud COMPOSE_PROFILES=fraud \
  docker compose --env-file .env.platform.local -f deploy/compose.modules.yaml up -d

DEPLOYMENT_ENVIRONMENT=development REPODY_ENABLED_MODULES=idp COMPOSE_PROFILES=idp \
  docker compose --env-file .env.platform.local -f deploy/compose.modules.yaml up -d

DEPLOYMENT_ENVIRONMENT=development REPODY_ENABLED_MODULES=idp,fraud COMPOSE_PROFILES=idp,fraud \
  docker compose --env-file .env.platform.local -f deploy/compose.modules.yaml up -d
```

Compose uses `COMPOSE_PROFILES` to choose which module and helper containers start, and
`REPODY_ENABLED_MODULES` tells Core and the web app which product modules (`idp`, `fraud`, or
`idp,fraud`) are installed. Keep the two aligned (especially when adding the optional `oidc`
profile, which is a container profile rather than a product module). Core intersects
`REPODY_ENABLED_MODULES` with the signed license. When changing an already running project, stop
the module containers you are disabling. [Docker Compose profiles](https://docs.docker.com/compose/how-tos/profiles/)

Standalone Fraud scans are orchestrated by Core Spine and executed on the CPU Fraud worker pool
(`pool=fraud`) via Hatchet ([ADR 002](./adr/002-core-owns-api-and-data.md)). Submit documents or
structured fields to `POST /api/core/v1/fraud/scans` and expect `202 Accepted` with a scan/pipeline
ID. Keep the same `Idempotency-Key` when retrying a submission with the same inputs. Poll
`GET /api/core/v1/fraud/scans/{id}` until the scan is terminal (`done`, `failed`, or `cancelled`).
Completed scans return an `analysis_id` for `GET /api/core/v1/fraud/analyses/{id}`. Use
`POST /api/core/v1/pipelines/{id}/cancel` to cancel a queued or running scan.

The optional `oidc` profile adds a bundled Keycloak. For Kubernetes/OpenShift modular installs, see [CLUSTER.md](./CLUSTER.md#modular-deployment-profiles).

## Sign in

| What       | Where                                                                                            |
| ---------- | ------------------------------------------------------------------------------------------------ |
| Web app    | http://localhost:3000, `operator@repody.local` / `repody-dev`                                    |
|            | `manager@repody.local` publishes workflows, `admin@repody.local` is platform admin               |
| API health | http://localhost:8000/v1/healthz/live                                                            |
| Keycloak   | http://localhost:8080 (`admin` / `KEYCLOAK_BOOTSTRAP_PASSWORD` in `.env.platform.local`)         |
| Hatchet    | http://localhost:8888 (`admin@repody.local` / `HATCHET_ADMIN_PASSWORD` in `.env.platform.local`) |

Use **`localhost`, not `127.0.0.1`**, in the browser: the sign-in cookies are tied to the host
name.

The web app reaches Core Spine through its `/api/core/v1/*` BFF (`INTERNAL_CORE_API_URL`), and Core
checks tokens against Keycloak on the Compose network, so the same images run in Compose and on a
cluster.

## Work on the code

```bash
bun run platform dev
```

Compose runs the data services and workers; Core API runs in its container with `uvicorn --reload`
on the mounted source, and the web app (`next dev`) runs on the host. Both reload when you edit
them. Ctrl+C stops the web app;
`bun run platform stop` stops everything. Tests, layout and conventions:
[DEVELOPMENT.md](./DEVELOPMENT.md).

## Options

| Option            | Effect                                              |
| ----------------- | --------------------------------------------------- |
| `--no-nuextract`  | Do not start the host model (use a remote endpoint) |
| `--platform-only` | Containers only, no host model                      |
| `--no-build`      | Start the images already built                      |

Pass them after `--`: `bun run platform -- --platform-only`.

To run a published release instead of your checkout via `bun run platform`, set
`REPODY_IMAGE_REGISTRY` (for example `ghcr.io/mehdigououiad`) and `REPODY_IMAGE_TAG` (for example
`v2.0.0`) after `docker login ghcr.io` ([deploy/registry/README.md](../deploy/registry/README.md)).

## Troubleshooting

| Symptom                         | Fix                                                                      |
| ------------------------------- | ------------------------------------------------------------------------ |
| `bun run platform doctor` fails | It says what is missing; start Docker Desktop and wait until it is ready |
| `llama-server` not found        | Install llama.cpp, then open a new terminal                              |
| The model is not ready          | Check the GGUF paths, then `bun run llamacpp:verify`                     |
| Sign-in loops or redirects      | Open http://localhost:3000, not 127.0.0.1                                |
| After recreating Keycloak       | Sign out and in again, or clear the `localhost` cookies                  |
| A port is in use                | `bun run platform stop`                                                  |
