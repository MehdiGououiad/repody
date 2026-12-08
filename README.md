# Repody

Open-source document audit, fraud forensics, and four-eyes governance platform. Repody ingests
invoices, contracts, and regulated documents, runs deterministic PDF/image tampering checks
(**Fraud Shield**), extracts structured fields with a vision-language model (**NuExtract3**),
evaluates typed cross-document business rules (**`repody-rules`**), enforces maker-checker
approvals, and records every decision in a tamper-evident SHA-256 audit ledger.

[![CI](https://github.com/MehdiGououiad/repody/actions/workflows/ci.yml/badge.svg)](https://github.com/MehdiGououiad/repody/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)

## Architecture

```mermaid
flowchart LR
  Web["Next.js 16 Web Shell<br/>Stateless BFF (/api/core/*)"] --> CoreAPI["Core Spine API<br/>(FastAPI · services/core)"]
  CoreAPI --> PG[("Postgres 19<br/>repody_core (RLS)<br/>keycloak · hatchet")]
  CoreAPI --> HT["Hatchet v1<br/>Durable Orchestrator"]
  CoreAPI --> S3[("S3 / SeaweedFS")]
  HT -->|"pool=core"| CoreW["Core Worker<br/>Pipelines · Rules · Crons"]
  HT -->|"pool=idp"| IdpW["Stateless IDP Worker<br/>(services/idp)"]
  HT -->|"pool=fraud"| FraudW["Stateless Fraud Worker<br/>(services/fraud)"]
  IdpW --> VLM["NuExtract3<br/>(Modal vLLM / llama-server)"]
  CoreW & IdpW & FraudW --> S3
  CoreW --> PG
```

Core Spine (`services/core`) is the **only** HTTP API and **only** application database owner.
`services/idp` and `services/fraud` are 100% stateless Hatchet workers with zero database access
([ADR 014](./docs/adr/014-core-orchestrates-agents.md),
[ADR 015](./docs/adr/015-agents-keep-no-tables.md),
[ADR 016](./docs/adr/016-golden-architecture-principles.md)). Architecture map:
[CONTEXT.md](./CONTEXT.md).

## Run it on a laptop

You need Docker Desktop, Node 26, Bun 1.4.4, `uv`, and (for local IDP extraction) `llama-server`
with the NuExtract3 GGUF files (or a remote OpenAI-compatible endpoint). Full guide:
[docs/LOCAL.md](./docs/LOCAL.md).

```bash
git clone https://github.com/MehdiGououiad/repody.git
cd repody
npm install --global bun@1.4.4
bun install
bun run platform setup    # once: generate local credentials + build images
bun run platform          # start Core, IDP & Fraud workers, Web, Keycloak, Hatchet + model
```

Open `http://localhost:3000` (use `localhost`, not `127.0.0.1`) and sign in as
`operator@repody.local` / `repody-dev` (or `admin@repody.local` / `repody-dev` for platform
admin). Stop with `bun run platform stop`.

## Documentation

| Need                                       | Read                                                        |
| ------------------------------------------ | ----------------------------------------------------------- |
| Every guide, by goal                       | [docs/README.md](./docs/README.md)                          |
| Architecture, services, packages & layers  | [CONTEXT.md](./CONTEXT.md)                                  |
| Engineering standards (A1–A13)             | [ADR 016](./docs/adr/016-golden-architecture-principles.md) |
| Every command                              | [docs/COMMANDS.md](./docs/COMMANDS.md)                      |
| The hosted VPS stack (staging & releasing) | [deploy/vps/README.md](./deploy/vps/README.md)              |
| Kubernetes / Helm deployment               | [docs/CLUSTER.md](./docs/CLUSTER.md)                        |
| Environment variables                      | [deploy/ENV.md](./deploy/ENV.md)                            |
| Security & reporting                       | [SECURITY.md](./SECURITY.md)                                |

## Stack

- **Frontend:** Next.js 16 (stateless BFF), React 19, `@ui-sdk/react`, Tailwind CSS, TanStack Query, `openapi-fetch`, Better Auth, Bun 1.4.4
- **Control plane & workers:** Python 3.14, FastAPI, SQLAlchemy 2, asyncpg, Alembic, Pydantic v2, `repody-common`, `repody-rules`
- **Orchestration:** [Hatchet v1](https://hatchet.run) (durable workflows, per-account round-robin concurrency, retries, crons)
- **Data & auth:** Single Postgres 19 cluster (`FORCE ROW LEVEL SECURITY` + `NOBYPASSRLS`), S3-compatible storage (SeaweedFS / R2), Keycloak 26 OIDC

## License

[Apache License 2.0](LICENSE)
