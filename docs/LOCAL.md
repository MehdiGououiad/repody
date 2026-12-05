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

Use [`deploy/compose.modules.yaml`](../deploy/compose.modules.yaml) to run IDP, Fraud or both
on one host. Core owns the application database. IDP and Fraud run as separate Hatchet workers
with access to object storage. They require no application database credentials.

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

Build the platform images and run the same isolated mode checks as CI.

```bash
docker buildx bake -f docker-bake.hcl platform --load
bun run test:compose:modular
```

The test creates a temporary dual-module license and an isolated Compose project per mode.
It exercises both standalone modules and IDP-first orchestration through the actual web and
service containers, then removes the fixture projects and volumes. It starts a deterministic
inference fixture inside Docker for the IDP modes. Pass `--model-url` to exercise a specific
inference endpoint instead. The checks start each edition from an empty volume and confirm
that no legacy IDP API, migration container, database or role is created. IDP starts as
`python -m repody.extraction_worker`. Core runs a published workflow, supplies document and
rule reports, and rejects stage requests that would require the legacy IDP worker. The combined
mode also verifies the IDP-to-Fraud pipeline and the extracted values in its Four-Eyes approval.

The workflow builder saves and publishes new workflows in Core when the IDP module is
enabled there. It can test a draft by running a Core case with one uploaded sample per
template, and links to the resulting case. The case drawer launches a published version
with explicit template assignments. An IDP-only install opens Workflows, with Pipelines &
Approvals in the sidebar. Integrations
[submit documents directly to Core](./EXTRACTION.md#run-a-published-workflow-from-an-integration).

The original developer Compose stack and hosted VPS stack still serve the legacy workflow
API and API-key clients. Use a separate Compose project for a fresh modular install alongside
an existing installation. An existing modular volume keeps any old IDP database it contains.

To exercise browser authoring and case launch, run `bunx playwright install chromium` once
and then `bun run test:compose:modular --mode both --browser` after building the images.

On a modular installation with Keycloak configured, the **Admin** page uses
Core for tenant provisioning, member management, credits, access requests, and
the administrative audit log. Its sidebar link is available to platform
administrators in every workspace.

`AUDIT_INFERENCE_CONCURRENCY` sets how many documents each IDP worker can load and
process at a time, as well as that worker's model request concurrency. It defaults to
one in modular Compose. Tune the combined concurrency across worker replicas to fit
the inference endpoint's capacity.

Core's workflow API lives at `/api/core/v1/workflows`. The collection supports
`?published_only=true` for run selection, and
`POST /{id}/duplicate` copies the current draft into a new unpublished workflow.
Administrators can archive a workflow with `DELETE /{id}`. Existing pipeline snapshots
and `GET /{id}/versions/{version}` still support review of past runs.

Standalone Fraud scans are orchestrated by Core Spine and executed on the CPU Fraud worker pool
(`pool=fraud`) via Hatchet ([ADR 014](./adr/014-core-orchestrates-agents.md)). Upload documents or
provide the ID of a case with source documents to `POST /api/core/v1/fraud/scans`. The response is
`202 Accepted` with a scan ID. Keep the same `Idempotency-Key` when retrying the same submission.
Poll `GET /api/core/v1/fraud/scans/{id}` for the `analysis_id` and use it to read the report at
`GET /api/core/v1/fraud/analyses/{id}`. The report is available during Four-Eyes review. Use
`POST /api/core/v1/pipelines/{id}/cancel` to cancel a queued or running scan. Run the end-to-end
mode checks with `bun run test:compose:modular --mode fraud`. They cover
acceptance with the worker stopped, idempotent replay, cancellation, recovery, and evidence download.

The optional `oidc` profile adds a bundled Keycloak. For Kubernetes/OpenShift modular installs, see [CLUSTER.md](./CLUSTER.md#modular-deployment-profiles).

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
