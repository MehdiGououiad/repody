# Run Repody on a laptop

`bun run platform` starts Core, the web app, and the selected document workers with Docker
Compose. Core owns the application database and runs workflows in Hatchet. IDP and Fraud run
as separate workers and exchange artifacts through object storage.

## Start

Install Docker with the Compose plugin, Node 26, Bun 1.4.4, and uv. Then run:

```bash
bun install
bun run platform setup
bun run platform
bun run platform status
```

Setup builds the images and creates `.env.platform.local` with local credentials and a
development license. Keep the file with the Compose volumes because it contains the
database and service credentials. The default project is `repody-local`. Each checkout can set
its own `COMPOSE_PROJECT_NAME` and host ports.
If an earlier local installation is still running, stop it from its checkout before reusing
its host ports.

IDP runs NuExtract3 with llama-server on the host. Install llama.cpp, download the weights
with `bun run llamacpp:download`, and set `LLAMACPP_MODEL` and `LLAMACPP_MMPROJ` in
`deploy/llamacpp/paths.local.env`. Set `AUDIT_INFERENCE_BASE_URL` to use an existing
endpoint reachable from Docker. Fraud-only mode starts without a model.
[llama-server configuration](../deploy/llamacpp/README.md)

## Choose modules

Set `COMPOSE_PROFILES` to `idp`, `fraud`, or `idp,fraud`. The default is both. For example:

```bash
COMPOSE_PROFILES=fraud bun run platform
COMPOSE_PROFILES=idp bun run platform
```

In PowerShell, set `$env:COMPOSE_PROFILES = "fraud"` before running the command. Switching
profiles in the same project stops the worker you disabled. Core and shared infrastructure keep
their volumes. The CLI uses [the modular Compose manifest](../deploy/compose.modules.yaml)
and adds [local ports and Keycloak realm settings](../deploy/compose.local.yaml).
[Docker Compose profiles](https://docs.docker.com/compose/how-tos/profiles/)

Build the platform images and run the same isolated mode checks as CI.

```bash
docker buildx bake -f docker-bake.hcl platform --load
bun run test:compose:modular
```

The test creates a temporary dual-module license and an isolated Compose project per mode.
It exercises Core with neither worker, each standalone module, and IDP-first orchestration
through the actual web and service containers, then removes the fixture projects and volumes.
The IDP modes use a deterministic inference fixture inside Docker. Pass `--model-url` to use
a specific inference endpoint. The checks start each edition from an empty volume and confirm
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

The original hosted VPS still serves direct IDP workflow and API-key clients until its Core cutover.
For a fresh local install alongside another stack, use a separate Compose project and host ports.

To exercise workflow authoring, file assignment, Fraud findings, and Four-Eyes review in
Chromium, run `bunx playwright install chromium` once, then `bun run test:platform` after
building the images. The review uses distinct local actor identities. To run only the
combined profile with browser coverage, pass `--mode both`.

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

| Service     | Address                               |
| ----------- | ------------------------------------- |
| Web app     | http://localhost:3000                 |
| Core health | http://localhost:8000/v1/healthz/live |
| Keycloak    | http://localhost:8080                 |
| Hatchet     | http://localhost:8888                 |

Open the web app on `localhost` and sign in with a demo account from the
[development realm](../deploy/keycloak/realm-repody.json). Hatchet uses
`admin@repody.local` and the generated `HATCHET_ADMIN_PASSWORD`. The container ports are
bound to loopback.

## Work on the code

```bash
bun run platform dev
```

Compose runs Core with source reload and starts the selected workers. Next.js runs on the host
with hot reload. Ctrl+C stops Next.js. Run `bun run platform stop` to stop the Compose project
and the managed host model. Your local volumes are kept. Use `bun run platform logs` for
container logs and `bun run test:platform` for the isolated Compose and Chromium suite.

## Options

| Option                                | Effect                                          |
| ------------------------------------- | ----------------------------------------------- |
| `--no-nuextract` or `--platform-only` | Skip starting llama-server                      |
| `--no-build`                          | Start the loaded images                         |
| `--no-pull`                           | Use the published images already loaded locally |
| `platform logs --no-follow`           | Show a snapshot of container logs               |

For published images, set `REPODY_IMAGE_REGISTRY` and `REPODY_IMAGE_TAG`. See
[the image registry guide](../deploy/registry/README.md).

To run another instance, set `COMPOSE_PROJECT_NAME`, `WEB_PORT`, `CORE_PORT`, `KEYCLOAK_PORT`,
`HATCHET_DASHBOARD_PORT`, and `POSTGRES_PORT` to distinct values. Use
`REPODY_LOCAL_ENV_FILE` for a separate credentials file.

## Troubleshooting

| Symptom                                  | Fix                                                                  |
| ---------------------------------------- | -------------------------------------------------------------------- |
| Docker is unreachable                    | Start Docker and run `bun run platform doctor`                       |
| The model is unavailable                 | Check the GGUF paths and run `bun run llamacpp:verify`               |
| The browser keeps redirecting to sign-in | Use `localhost` and clear the site cookies after recreating Keycloak |
| A port is in use                         | Stop the other project or choose another host port                   |
