# Cluster and production

> **Status: a reference, tested by hand.** Repody's own hosted demo runs on one VPS with Docker
> Compose ([deploy/vps/README.md](../deploy/vps/README.md)), not on this chart. CI lints the chart
> and validates its manifests (`bun run deploy:check`) but does not install it: before a client
> installation, install it on a local cluster ([Test it locally](#test-it-locally)) and check
> the settings against [deploy/ENV.md](../deploy/ENV.md).

Install Repody on a **Kubernetes or OpenShift** cluster with one Helm chart,
[`deploy/helm/repody`](../deploy/helm/repody). The chart runs the stateless app workloads for the
enabled product modules (IDP Agent, Core Spine, Fraud Shield), the web shell, Hatchet workers,
pre-upgrade migrations Jobs, and an Ingress. Everything stateful is an external service the chart
points at.

Laptop Compose: [LOCAL.md](./LOCAL.md). Commands: [COMMANDS.md](./COMMANDS.md). Env keys: [deploy/ENV.md](../deploy/ENV.md). Architecture: [ADR 013](./adr/013-modular-three-agent-platform.md).

## Modular deployment profiles

Repody deploys only the licensed product modules (`modules.*` in `values.yaml`). Unselected modules
emit zero Deployments, Services, Jobs, HPAs, PDBs, or Ingress rules.

| Profile                | Helm flags / values                                                                     | Workloads rendered                                                                                  | `REPODY_ENABLED_MODULES` |
| ---------------------- | --------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------- | ------------------------ |
| **IDP-only (default)** | `modules.idp.enabled=true`, `modules.core.enabled=false`, `modules.fraud.enabled=false` | `api`, `worker`, `migrations`, `web`                                                                | `idp`                    |
| **IDP + Governance**   | `modules.idp.enabled=true`, `modules.core.enabled=true`, `modules.fraud.enabled=false`  | `api`, `worker`, `core`, optional `core-worker`, `web`                                              | `idp`                    |
| **Fraud-only**         | `modules.idp.enabled=false`, `modules.fraud.enabled=true` (`core` auto-enables)         | `core`, `fraud`, `fraud-worker`, optional `fraud-gpu-worker`, `web` (zero IDP workloads)            | `fraud`                  |
| **Full platform**      | `modules.idp.enabled=true`, `modules.core.enabled=true`, `modules.fraud.enabled=true`   | `api`, `worker`, `core`, `core-worker`, `fraud`, `fraud-worker`, optional `fraud-gpu-worker`, `web` | `idp,fraud`              |

The chart refuses an installation with both `modules.idp.enabled=false` and
`modules.fraud.enabled=false`.

### Examples

```bash
# Fraud-only installation (zero IDP Deployments, Services, or Jobs):
helm upgrade --install repody deploy/helm/repody -n repody -f values-production.yaml \
  --set modules.idp.enabled=false \
  --set modules.fraud.enabled=true \
  --set modules.core.enabled=true

# Full platform (IDP Agent + Fraud Shield + Core Spine durable orchestrator):
helm upgrade --install repody deploy/helm/repody -n repody -f values-production.yaml \
  --set modules.idp.enabled=true \
  --set modules.core.enabled=true \
  --set modules.fraud.enabled=true \
  --set core.worker.enabled=true
```

To enable the dedicated Tier-3 visual forensics GPU worker pool (`pool=fraud-gpu`), set
`fraud.gpuWorkers.enabled=true`, override `fraud.gpuWorkers.image.tag` (e.g. `"1.2.3-gpu"`), and
request `nvidia.com/gpu: 1` under `fraud.gpuWorkers.resources`.

### Per-service PostgreSQL isolation (Tier-1 banks)

By default each service connects to its own logical database (`repody_idp`, `repody_core`,
`repody_fraud` with `pgvector`) using keys inside `existingSecret` (`AUDIT_DATABASE_URL`,
`REPODY_CORE_DATABASE_URL`, `FRAUD_DATABASE_URL`).

For Tier-1 bank installations requiring physically separate PostgreSQL clusters per module, point
each service at its own Secret (for example separate CloudNativePG `Cluster` secrets):

```yaml
database:
  existingSecret: pg-idp-app
  secretKey: uri
core:
  database:
    existingSecret: pg-core-app
    secretKey: uri
fraud:
  database:
    existingSecret: pg-fraud-app
    secretKey: uri
```

### Offline Ed25519 licensing

Air-gapped deployments verify an offline Ed25519-signed license JWT with a 30-day soft grace period
(zero outbound calls). Store `REPODY_LICENSE_TOKEN` and `REPODY_LICENSE_PUBLIC_KEY` in
`existingSecret` (or in a dedicated Secret via `license.existingSecret`):

```bash
kubectl -n repody create secret generic repody-license \
  --from-file=REPODY_LICENSE_TOKEN=./license.jwt \
  --from-file=REPODY_LICENSE_PUBLIC_KEY=./repody-license-pub.pem
```

```yaml
license:
  existingSecret: repody-license
```

Both `repody-core` (`REPODY_CORE_LICENSE_TOKEN`, `REPODY_CORE_LICENSE_PUBLIC_KEY_PEM`) and
`repody-web` (`REPODY_LICENSE_TOKEN`, `REPODY_LICENSE_PUBLIC_KEY`) mount these keys as optional
`secretKeyRef` environment variables.

## What the cluster provides

| Service           | Typical choice                                                                                                                                   | Chart setting                                                                                                                                   |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| PostgreSQL        | Managed Postgres, or [CloudNativePG](https://cloudnative-pg.io/) ([examples](../deploy/managed/cloudnativepg/)) with `pgvector` for Fraud Shield | `AUDIT_DATABASE_URL`, `REPODY_CORE_DATABASE_URL`, `FRAUD_DATABASE_URL` in Secret(s)                                                             |
| Hatchet           | [Hatchet's Helm chart](https://docs.hatchet.run/self-hosting/kubernetes-quickstart) (on your Postgres), or Hatchet Cloud                         | `HATCHET_CLIENT_TOKEN` in the Secret; `config.HATCHET_CLIENT_HOST_PORT` when the token's address is not reachable in-cluster                    |
| S3 object storage | AWS S3, SeaweedFS, Ceph RGW / ODF                                                                                                                | `config.AUDIT_S3_ENDPOINT_URL`, `fraud.s3.*`, keys in the Secret                                                                                |
| OIDC provider     | Keycloak (operator or managed), configured as in [Keycloak in production](#keycloak-in-production)                                               | `config.AUDIT_OIDC_ISSUER`, `config.AUDIT_OIDC_AUDIENCE`, `web.keycloakClientId`                                                                |
| Document model    | llama-server / vLLM serving NuExtract3 ([EXTRACTION.md](./EXTRACTION.md))                                                                        | `config.AUDIT_INFERENCE_BASE_URL` (IDP module only)                                                                                             |
| Secrets           | External Secrets Operator + Vault                                                                                                                | `existingSecret`, optional `database.existingSecret`, `core.database.existingSecret`, `fraud.database.existingSecret`, `license.existingSecret` |

The pods run with the restricted security context (`runAsNonRoot`, `RuntimeDefault` seccomp,
no capabilities, no pinned UID, read-only root filesystem with `emptyDir` volumes for `/tmp` and
the Next.js cache), which fits Kubernetes PSA **restricted** and OpenShift **restricted-v2**
without a custom SCC.

### Test it locally

With [kind](https://kind.sigs.k8s.io/) and Helm. The services the chart points at can be the
local Compose stack's (`bun run platform dev`), reached from the cluster at `host.docker.internal`:

```bash
kind create cluster --name repody
kubectl create namespace repody
kubectl -n repody create secret generic repody-runtime \
  --from-literal=AUDIT_DATABASE_URL=postgresql+asyncpg://<user>:<password>@host.docker.internal:5432/repody \
  --from-literal=HATCHET_CLIENT_TOKEN=<token> \
  --from-literal=AUDIT_S3_ACCESS_KEY=<key> --from-literal=AUDIT_S3_SECRET_KEY=<secret>
helm install repody deploy/helm/repody -n repody --set existingSecret=repody-runtime \
  --set config.AUDIT_DEPLOYMENT_ENVIRONMENT=development --set ingress.enabled=false
kubectl -n repody get pods -w
```

The migrations Jobs run first; then the enabled APIs, web, and workers turn ready. Images come from
`images.*` (a release's `helm-images.yaml` pins their digests). Delete it all with
`kind delete cluster --name repody`.

### Keycloak in production

`deploy/keycloak/realm-repody.json` is the **development** realm: demo users with a shared
password, fixed client secrets and the `repody-e2e` service account. Never import it into a
production Keycloak. Create the realm with:

| Setting               | Value                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| --------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Realm roles           | `viewer`, `operator`, `admin` (and `platform_admin` if used); assign them to users or groups                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| Client `repody-web`   | Confidential; standard flow only (no direct access grants); PKCE `S256`; a generated secret (into the runtime Secret as `AUTH_KEYCLOAK_CLIENT_SECRET`)                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| Redirect URI          | Exactly `https://<app host>/api/auth/callback/keycloak` (no wildcards); web origin `+`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| Scopes                | Full scope off; map the realm roles above to the client (Client scopes -> Dedicated scope -> Scope) so access tokens carry them                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| Audience              | An audience mapper adding `repody-api` to access tokens, and `config.AUDIT_OIDC_AUDIENCE: repody-api` (required in production: the API refuses tokens meant for other clients)                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| Hostname              | Keycloak hostname v2 with `KC_HOSTNAME` set to its public URL; when the web pods reach it in-cluster (`web.internalIssuer`), also `KC_HOSTNAME_BACKCHANNEL_DYNAMIC=true`                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| Client groups         | One group `client-<name>` per client company when several share the installation (their users see only its work); a single-client installation needs none                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| Groups in tokens      | A Group Membership mapper on `repody-web`: token claim `groups`, full group path off, in the access token                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| Admin area (optional) | Client `repody-admin`: confidential, service accounts only (no standard flow, no direct grants), full scope off. Its service account gets realm-management's `manage-users`, `view-users`, `query-users`, `query-groups`; map those four to the client's scope (Client scopes -> Dedicated scope -> Scope), and add the client scope `kc-admin-api` as a default scope (Keycloak 26.8.2+ refuses Admin API tokens without it). Its secret goes into the runtime Secret as `KEYCLOAK_ADMIN_CLIENT_SECRET`. The steps as `kcadm.sh` commands: [`deploy/keycloak/setup-admin-client.sh`](../deploy/keycloak/setup-admin-client.sh) |

The APIs accept only access tokens (`typ: Bearer`) signed by the realm, for that audience.
The e2e tests' service account (`repody-e2e`, client credentials, operator role) belongs only in
a test realm.

## Install

### 1. Namespace

```bash
kubectl apply -f deploy/client/namespace.example.yaml
```

### 2. Runtime Secret

Create `repody-runtime-secrets` (the chart's `existingSecret`) from your secret manager - the
ExternalSecret example is [`deploy/client/secrets/runtime.externalsecret.example.yaml`](../deploy/client/secrets/runtime.externalsecret.example.yaml).

| Key                                                 | Used by                                                                                     |
| --------------------------------------------------- | ------------------------------------------------------------------------------------------- |
| `AUDIT_DATABASE_URL`                                | IDP API, workers, migrations (`postgresql+asyncpg://...`, when `modules.idp.enabled`)       |
| `REPODY_CORE_DATABASE_URL`                          | Core Spine API, worker, migrations (when `modules.core.enabled` or `modules.fraud.enabled`) |
| `FRAUD_DATABASE_URL`                                | Fraud Shield API, workers, migrations (when `modules.fraud.enabled`, Postgres + `pgvector`) |
| `HATCHET_CLIENT_TOKEN`                              | APIs, workers (a Hatchet API token: dashboard -> Settings -> API Tokens)                    |
| `AUDIT_S3_ACCESS_KEY`, `AUDIT_S3_SECRET_KEY`        | IDP and Fraud APIs/workers                                                                  |
| `AUTH_SECRET`                                       | web (Better Auth session encryption, as `BETTER_AUTH_SECRET`)                               |
| `AUTH_KEYCLOAK_CLIENT_SECRET`                       | web (Keycloak confidential client)                                                          |
| `AUDIT_INFERENCE_API_KEY`                           | IDP workers, optional bearer token for the inference endpoint                               |
| `REPODY_LICENSE_TOKEN`, `REPODY_LICENSE_PUBLIC_KEY` | Core Spine and web, optional offline Ed25519 license JWT and public key PEM                 |
| `FRAUD_EXPLAINER_API_KEY`                           | Fraud workers, optional bearer token when `fraud.explainer.baseUrl` is set                  |
| `BUGSINK_DSN`                                       | optional error tracking                                                                     |
| `KEYCLOAK_ADMIN_CLIENT_SECRET`                      | IDP API, optional: the admin area's Keycloak account (`repody-admin`)                       |

The image pull secret comes from [`registry-pull.externalsecret.example.yaml`](../deploy/client/secrets/registry-pull.externalsecret.example.yaml).

### 3. Values

Copy [`values-production.yaml.example`](../deploy/helm/repody/values-production.yaml.example)
to a private GitOps repo and fill in `modules.*`, images, hosts, and `config.*`. `config` is
rendered into the ConfigMap as-is, so its keys are the `AUDIT_*` names from
[deploy/ENV.md](../deploy/ENV.md).

### 4. Helm install

```bash
helm upgrade --install repody deploy/helm/repody -n repody -f values-production.yaml --wait --timeout 15m
```

Each enabled service's migrations Job runs `alembic upgrade head` as a pre-install/pre-upgrade hook.
GitOps: [`deploy/client/argocd.application.yaml`](../deploy/client/argocd.application.yaml) (chart from the vendor tag, values from the client repo).

### 5. Verify

```bash
kubectl -n repody get pods
```

```bash
curl -fsS https://api.example.com/v1/healthz
```

Then sign in on the app host and verify the active module workspaces (IDP, Fraud Shield, and/or
Hub + Four-Eyes Cases).

## How the pieces connect

- **Web to APIs:** the web pod receives `REPODY_ENABLED_MODULES` plus only the enabled internal
  service URLs: `INTERNAL_API_URL=http://<release>-api:8000` (IDP),
  `INTERNAL_CORE_API_URL=http://<release>-core:8000` (Core Spine), and
  `INTERNAL_FRAUD_API_URL=http://<release>-fraud:8000` (Fraud Shield). Next.js proxies browser
  requests internally, so the same image works on Compose and Kubernetes.
- **OIDC:** browsers use `AUDIT_OIDC_ISSUER` (public URL). If pods cannot reach that URL, set `web.internalIssuer` and `config.AUDIT_OIDC_JWKS_URL` to the in-cluster Keycloak Service.
- **Uploads:** files go to the IDP or Fraud API in the request (multipart), and those services store them in S3; only the APIs and workers reach the buckets.
- **Inference:** `AUDIT_INFERENCE_BASE_URL` must be reachable from the IDP workers - never `host.docker.internal`.
- **NetworkPolicy:** off by default (platform teams usually own it). `networkPolicy.enabled: true` gives a default-deny policy that allows in-release traffic (`web` -> enabled `idp`/`core`/`fraud` services), DNS, ingress to web and exposed APIs, and egress to `networkPolicy.egressCidrs` (Postgres, S3, Hatchet, OIDC, inference).

## Images and releases

```bash
REPODY_IMAGE_REGISTRY=ghcr.io/yourorg REPODY_IMAGE_TAG=1.2.3 bun run images:release
```

To build specific modular image groups locally with Buildx Bake:

```bash
docker buildx bake -f docker-bake.hcl platform --load    # core, backend, fraud, web, keycloak
docker buildx bake -f docker-bake.hcl fraud-only --load  # core, fraud, web, keycloak
docker buildx bake -f docker-bake.hcl idp --load         # core, backend, web, keycloak
```

Tags must be immutable (`docker-bake.hcl` rejects empty and `latest`). In CI, each master
commit's images are built by [`images-ghcr.yml`](../.github/workflows/images-ghcr.yml) with
BuildKit SBOM and provenance attestations, and their digests are signed with cosign (keyless). A
release tag `v1.2.3` promotes that build, by digest, as `1.2.3`
([`release.yml`](../.github/workflows/release.yml)), and uploads `helm-images.yaml` with the
digests to pin in values. Before a client handoff,
[`release-promote.yml`](../.github/workflows/release-promote.yml) verifies that master's build
signed them:

```bash
cosign verify ghcr.io/yourorg/repody-backend:1.2.3 --certificate-oidc-issuer https://token.actions.githubusercontent.com --certificate-identity 'https://github.com/yourorg/repody/.github/workflows/images-ghcr.yml@refs/heads/master'
```

Registry notes (GHCR, Harbor, other OCI registries): [deploy/registry/README.md](../deploy/registry/README.md).

## Observability

The chart ships no logging stack: Repody speaks the open standards, and the cluster's own tools
collect them (OpenShift logging, Elastic, Splunk, Datadog, Grafana Loki, ...).

| Signal | What Repody emits                                                                                                                                                                                                                  | How the cluster collects it                                                                                                                                                                                 |
| ------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Logs   | One JSON object per line on stdout (`AUDIT_LOG_JSON=true`): `level`, `event`, `timestamp`, the ids it concerns (`run_id`, `workflow_id`, `account`) and the request's `trace_id`. Never a document's content or an extracted value | The cluster's node agent (Fluent Bit, the OpenTelemetry Collector, Grafana Alloy) reads container stdout like any pod's                                                                                     |
| Errors | Exceptions with their stack trace, through the Sentry SDK, when `BUGSINK_DSN` is in the Secret (APIs, workers, and web)                                                                                                            | Any Sentry-compatible server: [Bugsink](https://www.bugsink.com/) (Repody's own, PolyForm Shield license), [GlitchTip](https://glitchtip.com/) (MIT) or Sentry. Events carry the image tag as their release |
| Traces | OTLP, when `OTEL_SDK_DISABLED=false` and `OTEL_EXPORTER_OTLP_ENDPOINT` is set                                                                                                                                                      | An OpenTelemetry Collector (for example its [Helm chart](https://github.com/open-telemetry/opentelemetry-helm-charts/tree/main/charts/opentelemetry-collector)) and any trace backend                       |

The Compose profiles of `deploy/vps` (Loki, Alloy, Grafana, Bugsink) are for a single server whose
containers log to journald; they have no role on Kubernetes.

### Timeouts (extract pool)

| Env var                                | Default | Rule                                                              |
| -------------------------------------- | ------- | ----------------------------------------------------------------- |
| `AUDIT_RUN_TIMEOUT_MINUTES`            | 5       | Hatchet's execution timeout: a longer run is cancelled and failed |
| `AUDIT_INFERENCE_TIMEOUT_SECONDS`      | 180     | Per model call, <= run timeout (checked at start)                 |
| `worker.terminationGracePeriodSeconds` | 240     | >= worker timeout in seconds                                      |

### Connection budget

Defaults: `AUDIT_DB_POOL_SIZE=10`, `core.database.poolSize=10`, `fraud.database.poolSize=10`, `AUDIT_WORKER_CONCURRENCY=1` (runs per IDP worker pod).

```
Postgres connections per DB ~ (api + worker replicas) x (pool size + overflow)
```

Lower the pool settings when Postgres `max_connections` is tight (or put PgBouncer / the CNPG Pooler in front).

### Health and alerts

- `GET /v1/healthz/live` - liveness; `GET /v1/healthz` - readiness (Postgres) on IDP, Core, and Fraud APIs.
- Workers: a liveness probe on the Hatchet SDK's `/health` (port 8001). When a worker stops, Hatchet fails its runs through the workflow's failure task. Hatchet's dashboard shows workers, runs and the cron.

| Alert               | Log event / signal                                                       | Threshold                   |
| ------------------- | ------------------------------------------------------------------------ | --------------------------- |
| Run failures        | `run_failed`                                                             | >5% of runs / 15m           |
| Hatchet unreachable | `run_dispatch_failed` (the run fails; the API answers 503)               | any                         |
| Queue pressure      | dashboard `queue.queuedRuns` vs `AUDIT_MAX_QUEUED_RUNS`                  | >80% for 10m                |
| Slow model          | run metadata `extractionMs`                                              | p99 > 80% of worker timeout |
| Worker crash loop   | `repody-worker`, `repody-core-worker`, or `repody-fraud-worker` restarts | >3 / 15m                    |

## Troubleshooting

| Symptom                           | Check                                                                                                                                                                                     |
| --------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Pods `CreateContainerConfigError` | `repody-runtime-secrets` (and any per-service DB Secret) exists and has the keys above                                                                                                    |
| Migrations Job fails              | `AUDIT_DATABASE_URL`, `REPODY_CORE_DATABASE_URL`, or `FRAUD_DATABASE_URL` reachable from the namespace                                                                                    |
| Workers cannot extract            | `AUDIT_INFERENCE_BASE_URL` reachable; 401 means `AUDIT_INFERENCE_API_KEY`                                                                                                                 |
| Upload fails                      | `AUDIT_MAX_UPLOAD_BYTES` and the Ingress body size limit                                                                                                                                  |
| Sign-in loops / 401               | Issuer and JWKS reachable from API and web pods (`web.internalIssuer`)                                                                                                                    |
| `ImagePullBackOff`                | Pull secret; repository includes the registry host                                                                                                                                        |
| Run waits `queued`                | Hatchet's dashboard: workers connected, the client's rate limit and round robin (`AUDIT_RUNS_PER_MINUTE_PER_CLIENT`, `AUDIT_RUNS_IN_PROGRESS_PER_CLIENT`); after an hour Hatchet fails it |
| Run long `running`                | Worker logs; model endpoint; Hatchet fails it after `AUDIT_RUN_TIMEOUT_MINUTES`                                                                                                           |
| Progress not updating             | The worker is running and reaches Postgres; `GET /api/v1/runs/{id}` answers                                                                                                               |
