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

Laptop Compose: [LOCAL.md](./LOCAL.md). Commands: [COMMANDS.md](./COMMANDS.md). Env keys: [deploy/ENV.md](../deploy/ENV.md). Architecture: [ADR 002](./adr/002-core-owns-api-and-data.md), module licences: [ADR 013](./adr/013-licences-and-module-entitlements.md).

## Modular deployment profiles

Repody deploys Core Spine (always required) plus the licensed product worker pools (`modules.*` in
`values.yaml`). Unselected modules emit zero Deployments, HPAs, or PDBs.

| Profile                     | Helm flags / values                                       | Workloads rendered                                                            | `REPODY_ENABLED_MODULES` |
| --------------------------- | --------------------------------------------------------- | ----------------------------------------------------------------------------- | ------------------------ |
| **Full platform (default)** | `modules.idp.enabled=true`, `modules.fraud.enabled=true`  | `core`, `core-worker`, `idp-worker`, `fraud-worker`, `core-migrations`, `web` | `idp,fraud`              |
| **IDP-only**                | `modules.idp.enabled=true`, `modules.fraud.enabled=false` | `core`, `core-worker`, `idp-worker`, `core-migrations`, `web`                 | `idp`                    |
| **Fraud-only**              | `modules.idp.enabled=false`, `modules.fraud.enabled=true` | `core`, `core-worker`, `fraud-worker`, `core-migrations`, `web`               | `fraud`                  |

The chart refuses an installation with both `modules.idp.enabled=false` and
`modules.fraud.enabled=false`.

### Examples

```bash
# Fraud-only installation (zero IDP workloads):
helm upgrade --install repody deploy/helm/repody -n repody -f values-production.yaml \
  --set modules.idp.enabled=false \
  --set modules.fraud.enabled=true

# Full platform (Core Spine + IDP extraction + Fraud Shield):
helm upgrade --install repody deploy/helm/repody -n repody -f values-production.yaml \
  --set modules.idp.enabled=true \
  --set modules.fraud.enabled=true
```

### PostgreSQL isolation (Core Spine only)

Core Spine (`repody-core`) is the sole owner of the application database (`repody_core`), connected
via `REPODY_CORE_DATABASE_URL` (`repody_core_app`, `NOBYPASSRLS`, data only). The migrations Job
needs `REPODY_CORE_MIGRATOR_DATABASE_URL` (`repody_core_migrator`, the schema owner): the app role
cannot change the schema. Both
`services/idp` and `services/fraud` keep zero database tables or credentials
([ADR 002](./adr/002-core-owns-api-and-data.md)).

To bind Core Spine to a dedicated Secret (for example a CloudNativePG `Cluster` secret):

```yaml
core:
  database:
    existingSecret: pg-core-app
    secretKey: uri
migrations:
  database:
    existingSecret: pg-core-migrator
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

`repody-core` (`REPODY_CORE_LICENSE_TOKEN`, `REPODY_CORE_LICENSE_PUBLIC_KEY_PEM`) mounts these keys as optional
`secretKeyRef` environment variables and serves verified module entitlements to `repody-web`.

## What the cluster provides

| Service           | Typical choice                                                                                                           | Chart setting                                                                                                                |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------- |
| PostgreSQL        | Managed Postgres, or [CloudNativePG](https://cloudnative-pg.io/) ([examples](../deploy/managed/cloudnativepg/))          | `REPODY_CORE_DATABASE_URL` and `REPODY_CORE_MIGRATOR_DATABASE_URL` in Secret(s)                                              |
| Hatchet           | [Hatchet's Helm chart](https://docs.hatchet.run/self-hosting/kubernetes-quickstart) (on your Postgres), or Hatchet Cloud | `HATCHET_CLIENT_TOKEN` in the Secret; `config.HATCHET_CLIENT_HOST_PORT` when the token's address is not reachable in-cluster |
| S3 object storage | AWS S3, SeaweedFS, Ceph RGW / ODF                                                                                        | `config.IDP_S3_ENDPOINT_URL`, `fraud.s3.*`, keys in the Secret                                                               |
| OIDC provider     | Keycloak (operator or managed), configured as in [Keycloak in production](#keycloak-in-production)                       | `config.REPODY_OIDC_ISSUER`, `config.REPODY_OIDC_AUDIENCE`, `web.keycloakClientId`                                           |
| Document model    | llama-server / vLLM serving NuExtract3 ([EXTRACTION.md](./EXTRACTION.md))                                                | `config.IDP_INFERENCE_BASE_URL` (IDP module only)                                                                            |
| Secrets           | External Secrets Operator + Vault                                                                                        | `existingSecret`, optional `database.existingSecret`, `core.database.existingSecret`, `license.existingSecret`               |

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
  --from-literal=REPODY_CORE_DATABASE_URL=postgresql+asyncpg://<app_user>:<password>@host.docker.internal:5432/repody_core \
  --from-literal=REPODY_CORE_MIGRATOR_DATABASE_URL=postgresql+asyncpg://<migrator_user>:<password>@host.docker.internal:5432/repody_core \
  --from-literal=HATCHET_CLIENT_TOKEN=<token> \
  --from-literal=IDP_S3_ACCESS_KEY=<key> --from-literal=IDP_S3_SECRET_KEY=<secret> \
  --from-literal=AUTH_SECRET=<32-byte-secret> \
  --from-literal=AUTH_KEYCLOAK_CLIENT_SECRET=<client-secret>
helm install repody deploy/helm/repody -n repody --set existingSecret=repody-runtime \
  --set config.IDP_DEPLOYMENT_ENVIRONMENT=development --set ingress.enabled=false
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
| Realm roles           | `viewer`, `operator`, `checker`, `admin` (and `platform_admin` if used); assign them to users or groups                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| Client `repody-web`   | Confidential; standard flow only (no direct access grants); PKCE `S256`; a generated secret (into the runtime Secret as `AUTH_KEYCLOAK_CLIENT_SECRET`)                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| Redirect URI          | Exactly `https://<app host>/api/auth/callback/keycloak` (no wildcards); web origin `+`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| Scopes                | Full scope off; map the realm roles above to the client (Client scopes -> Dedicated scope -> Scope) so access tokens carry them                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| Audience              | An audience mapper adding `repody-api` to access tokens, and `config.REPODY_OIDC_AUDIENCE: repody-api` (required in production: the API refuses tokens meant for other clients)                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| Hostname              | Keycloak hostname v2 with `KC_HOSTNAME` set to its public URL; when the web pods reach it in-cluster (`web.internalIssuer`), also `KC_HOSTNAME_BACKCHANNEL_DYNAMIC=true`                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| Client groups         | One group `client-<name>` per client company when several share the installation (their users see only its work); a single-client installation needs none                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| Groups in tokens      | A Group Membership mapper on `repody-web`: token claim `groups`, full group path off, in the access token                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| Admin area (optional) | Client `repody-admin`: confidential, service accounts only (no standard flow, no direct grants), full scope off. Its service account gets realm-management's `manage-users`, `view-users`, `query-users`, `query-groups`; map those four to the client's scope (Client scopes -> Dedicated scope -> Scope), and add the client scope `kc-admin-api` as a default scope (Keycloak 26.8.2+ refuses Admin API tokens without it). Its secret goes into the runtime Secret as `KEYCLOAK_ADMIN_CLIENT_SECRET` (pre-configured in [`deploy/keycloak/realm-repody.production.json`](../deploy/keycloak/realm-repody.production.json)). |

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

| Key                                                 | Used by                                                                      |
| --------------------------------------------------- | ---------------------------------------------------------------------------- |
| `REPODY_CORE_DATABASE_URL`                          | Core Spine API & worker (`postgresql+asyncpg://...`, `NOBYPASSRLS` app role) |
| `REPODY_CORE_MIGRATOR_DATABASE_URL`                 | Schema owner (`repody_core_migrator`) for the pre-upgrade migrations Job     |
| `HATCHET_CLIENT_TOKEN`                              | Core API & workers (`core`, `idp`, `fraud`)                                  |
| `IDP_S3_ACCESS_KEY`, `IDP_S3_SECRET_KEY`            | Core Spine, IDP worker, and Fraud worker                                     |
| `AUTH_SECRET`                                       | web (Better Auth session encryption, as `BETTER_AUTH_SECRET`)                |
| `AUTH_KEYCLOAK_CLIENT_SECRET`                       | web (Keycloak confidential client)                                           |
| `IDP_INFERENCE_API_KEY`                             | IDP workers, optional bearer token for the inference endpoint                |
| `REPODY_LICENSE_TOKEN`, `REPODY_LICENSE_PUBLIC_KEY` | Core Spine and web, optional offline Ed25519 license JWT and public key PEM  |
| `BUGSINK_DSN`                                       | optional error tracking                                                      |
| `KEYCLOAK_ADMIN_CLIENT_SECRET`                      | Core Spine API, optional: the admin area's Keycloak account (`repody-admin`) |

The image pull secret comes from [`registry-pull.externalsecret.example.yaml`](../deploy/client/secrets/registry-pull.externalsecret.example.yaml).

### 3. Values

Copy [`values-production.yaml.example`](../deploy/helm/repody/values-production.yaml.example)
to a private GitOps repo and fill in `modules.*`, images, hosts, and `config.*`. `config` is
rendered into the ConfigMap as-is, so its keys are the `IDP_*` names from
[deploy/ENV.md](../deploy/ENV.md).

### 4. Helm install

```bash
helm upgrade --install repody deploy/helm/repody -n repody -f values-production.yaml --wait --timeout 15m
```

Core's migrations Job (the only service with a database) runs `alembic upgrade head` as a pre-install/pre-upgrade hook.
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

- **Web to Core Spine:** the web pod receives `REPODY_ENABLED_MODULES` and
  `INTERNAL_CORE_API_URL=http://<release>-core:8000` (single HTTP control plane; `idp-worker` and
  `fraud-worker` expose no HTTP APIs per [ADR 002](./adr/002-core-owns-api-and-data.md)). Next.js
  proxies browser requests internally via `/api/core/v1/*`, so the same image works on Compose and
  Kubernetes.
- **OIDC:** browsers use `REPODY_OIDC_ISSUER` (public URL). If pods cannot reach that URL, set `web.internalIssuer` and `config.REPODY_OIDC_JWKS_URL` to the in-cluster Keycloak Service.
- **Uploads:** files go to the Core Spine API in the request (multipart, 25 MiB total), which stores them in S3; only Core and stateless workers reach the buckets.
- **Inference:** `IDP_INFERENCE_BASE_URL` must be reachable from the IDP workers - never `host.docker.internal`.
- **NetworkPolicy:** off by default (platform teams usually own it). `networkPolicy.enabled: true` gives least-privilege policies: intra-release traffic (`web` -> `core`), DNS, ingress to `web` (and to `core` only when `ingress.apiHost` is set), Postgres `:5432` egress strictly restricted to Core pods (`core`, `core-worker`, `core-migrations`), and non-DB egress to `networkPolicy.egressCidrs`. In-cluster services in other namespaces are
  listed by namespace, since an `ipBlock` does not reliably match pod IPs:
  `networkPolicy.egressNamespaces` (for example `{ namespace: keycloak, ports: [8080] }`: without
  it, sign-in fails) and `networkPolicy.databaseNamespaces` for an in-cluster Postgres (Core pods
  only).

## Images and releases

```bash
REPODY_IMAGE_REGISTRY=ghcr.io/yourorg REPODY_IMAGE_TAG=2.0.0 bun run images:release
```

To build specific modular image groups locally with Buildx Bake:

```bash
docker buildx bake -f docker-bake.hcl platform --load    # core, idp, fraud, web, keycloak
docker buildx bake -f docker-bake.hcl fraud-only --load  # core, fraud, web, keycloak
docker buildx bake -f docker-bake.hcl idp-only --load    # core, idp, web, keycloak
```

Tags must be immutable (`docker-bake.hcl` rejects empty and `latest`). In CI, each master
commit's images are built by [`images-ghcr.yml`](../.github/workflows/images-ghcr.yml) with
BuildKit SBOM and provenance attestations, and their digests are signed with cosign (keyless). A
release tag `v1.2.3` promotes that build, by digest, as `1.2.3`
([`release.yml`](../.github/workflows/release.yml)), and uploads `helm-images.yaml` with the
digests to pin in values. Before a client handoff, verify with `cosign` that master's build
signed them:

```bash
cosign verify ghcr.io/yourorg/repody-core:2.0.0 --certificate-oidc-issuer https://token.actions.githubusercontent.com --certificate-identity 'https://github.com/yourorg/repody/.github/workflows/images-ghcr.yml@refs/heads/master'
```

Registry notes (GHCR, Harbor, other OCI registries): [deploy/registry/README.md](../deploy/registry/README.md).

## Observability

The chart ships no logging stack: Repody speaks the open standards, and the cluster's own tools
collect them (OpenShift logging, Elastic, Splunk, Datadog, Grafana Loki, ...).

| Signal | What Repody emits                                                                                                                                                                                                                | How the cluster collects it                                                                                                                                                                                 |
| ------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Logs   | One JSON object per line on stdout (`IDP_LOG_JSON=true`): `level`, `event`, `timestamp`, the ids it concerns (`run_id`, `workflow_id`, `account`) and the request's `trace_id`. Never a document's content or an extracted value | The cluster's node agent (Fluent Bit, the OpenTelemetry Collector, Grafana Alloy) reads container stdout like any pod's                                                                                     |
| Errors | Exceptions with their stack trace, through the Sentry SDK, when `BUGSINK_DSN` is in the Secret (APIs, workers, and web)                                                                                                          | Any Sentry-compatible server: [Bugsink](https://www.bugsink.com/) (Repody's own, PolyForm Shield license), [GlitchTip](https://glitchtip.com/) (MIT) or Sentry. Events carry the image tag as their release |
| Traces | OTLP, when `OTEL_SDK_DISABLED=false` and `OTEL_EXPORTER_OTLP_ENDPOINT` is set                                                                                                                                                    | An OpenTelemetry Collector (for example its [Helm chart](https://github.com/open-telemetry/opentelemetry-helm-charts/tree/main/charts/opentelemetry-collector)) and any trace backend                       |

The Compose profiles of `deploy/vps` (Loki, Alloy, Grafana, Bugsink) are for a single server whose
containers log to journald; they have no role on Kubernetes.

### Timeouts (extract pool)

| Env var                                | Default | Rule                                                                             |
| -------------------------------------- | ------- | -------------------------------------------------------------------------------- |
| `IDP_RUN_TIMEOUT_MINUTES`              | 12      | Hatchet's execution timeout of one step: a longer one is stopped and tried again |
| `IDP_INFERENCE_TIMEOUT_SECONDS`        | 600     | Per model call; below the step timeout (checked at start)                        |
| `worker.terminationGracePeriodSeconds` | 780     | >= worker timeout in seconds                                                     |

### Connection budget

Defaults: `core.database.poolSize=10`, `IDP_WORKER_CONCURRENCY=1` (steps per IDP worker pod, besides model requests; IDP
and Fraud workers hold zero database connections).

```
Postgres connections ~ (core + core-worker replicas) x (pool size + overflow)
```

Lower the pool settings when Postgres `max_connections` is tight (or put PgBouncer / the CNPG Pooler in front).

### Health and alerts

- `GET /v1/healthz/live` - liveness; `GET /v1/healthz` - readiness (Postgres) on Core Spine API.
- Workers (`core-worker`, `idp-worker`, `fraud-worker`): a liveness probe on the Hatchet SDK's `/health` (port 8001). Hatchet's dashboard shows workers, runs and crons.

| Alert               | Log event / signal                                                                      | Threshold                   |
| ------------------- | --------------------------------------------------------------------------------------- | --------------------------- |
| Pipeline failures   | failed runs in Hatchet (dashboard or API)                                               | >5% of pipelines / 15m      |
| Hatchet unreachable | `pipeline_dispatch_deferred`, `pipeline_dispatch_still_pending` (the run waits, queued) | any                         |
| Slow model          | extraction duration metrics                                                             | p99 > 80% of worker timeout |
| Worker crash loop   | `repody-core-worker`, `repody-idp-worker`, or `repody-fraud-worker` restarts            | >3 / 15m                    |

## Troubleshooting

| Symptom                           | Check                                                                                                                      |
| --------------------------------- | -------------------------------------------------------------------------------------------------------------------------- |
| Pods `CreateContainerConfigError` | `repody-runtime-secrets` (and any per-service DB Secret) exists and has the keys above                                     |
| Migrations Job fails              | `REPODY_CORE_DATABASE_URL` (or `migrations.database`) reachable from the namespace                                         |
| Workers cannot extract            | `IDP_INFERENCE_BASE_URL` reachable; 401 means `IDP_INFERENCE_API_KEY`                                                      |
| Upload fails                      | `IDP_MAX_UPLOAD_BYTES` and the Ingress body size limit                                                                     |
| Sign-in loops / 401               | Issuer and JWKS reachable from Core and web pods (`web.internalIssuer`)                                                    |
| `ImagePullBackOff`                | Pull secret; repository includes the registry host                                                                         |
| Pipeline waits `queued`           | Hatchet's dashboard: `core-worker`, `idp-worker`, and `fraud-worker` connected; per-account round-robin concurrency limits |
| Pipeline long `running`           | Worker logs; model endpoint; Hatchet enforces explicit per-task execution timeouts                                         |
| Progress not updating             | `core-worker` is running and reaches Postgres; `GET /api/core/v1/pipelines/{id}` answers                                   |
