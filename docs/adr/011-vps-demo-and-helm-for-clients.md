---
status: accepted
date: 2026-12-09
---

# 011 The hosted demo runs on one VPS with Compose; clients install with Helm

> [ADR 019](./019-one-hosted-environment.md) replaces the staging stack, the release tags and the
> approval described here. The rest stands.

## Context and problem statement

Clients run Repody on their own Kubernetes or OpenShift. Repody's own production (app.repody.com)
is a demo for invited clients; it must be cheap, safe, and deploy within minutes of a merge. A
Kubernetes cluster for one small demo would cost more to run than the demo itself.

## Considered options

1. Run the demo on Kubernetes with the clients' chart.
2. Run the demo on one VPS with Docker Compose; keep the Helm chart as the client installation.

## Decision outcome

Chosen option: 2.

- One server runs production and a separate staging stack with `deploy/vps/compose.yaml`:
  Postgres, Hatchet Lite, SeaweedFS, Keycloak, Core, the workers, the web app, Loki, Grafana and
  Bugsink. Ingress is a Cloudflare Tunnel (no open port), with Cloudflare Access in front of admin
  tools and staging. People and deploys reach the server over Tailscale SSH.
- A merge to `master` builds and signs five images (core, idp, fraud, web, keycloak), deploys them
  to staging, and runs a smoke test. A tag `vX.Y.Z` promotes the same images, by digest, to
  production after approval. A deploy that does not turn healthy puts the previous release back.
- Migrations are expand/contract: a release only adds what the next one needs and removes what
  the previous one no longer uses, so the previous release runs on the new schema and a rollback
  needs no down-migration.
- The Helm chart (`deploy/helm/repody`) is linted and validated in CI but not installed by it;
  clients bring Postgres, S3 and Hatchet as managed services or operators.

### Consequences

- Good: low cost, deploys in minutes, the same signed images in staging, production and the chart.
- Bad: the server is a single point of failure. Nightly encrypted off-site backups exist; the
  restore test runs by hand.
- Bad: staging shares the server's memory and Docker engine with production; deploys refuse a
  compose file that reaches outside its stack.
- Bad: a new setting must reach both the compose file and the chart's values.

### Confirmation

Each deploy waits for every service to be healthy and runs `deploy/vps/smoke_test.py`;
`check_compose.py` and Helm lint run in CI ([A9](../ARCHITECTURE-PRINCIPLES.md)).
