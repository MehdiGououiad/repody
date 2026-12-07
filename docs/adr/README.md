# Architecture decision records

| ADR                                                | Topic                                                                       |
| -------------------------------------------------- | --------------------------------------------------------------------------- |
| [004](./004-cloud-kubernetes-packaging.md)         | Cloud / Kubernetes (Helm, microservice images)                              |
| [005](./005-kubernetes-only-external-inference.md) | Kubernetes deployment with external inference                               |
| [009](./009-simple-backend.md)                     | One workflow definition, typed rules, one queue, multipart uploads          |
| [010](./010-explicit-lifecycles.md)                | Explicit lifecycles: one owner per status, DB constraints, UI unions        |
| [011](./011-hatchet.md)                            | Hatchet runs the queue, its limits and the maintenance cron                 |
| [012](./012-hosted-demo-on-a-vps.md)               | The hosted demo runs on one VPS with Compose; client installations use Helm |
| [013](./013-modular-three-agent-platform.md)       | Core spine + modular product workers (IDP, Fraud Shield)                    |
| [014](./014-core-orchestrates-agents.md)           | Core orchestrates; IDP and Fraud are stateless Hatchet worker agents        |
| [015](./015-agents-keep-no-tables.md)              | Agents keep no tables; Core owns workflows, runs, credits, users & audits   |
| [016](./016-golden-architecture-principles.md)     | **Golden Architecture Principles (A1–A13)** — non-negotiable target spec    |

Current platform shape: [ADR 014](./014-core-orchestrates-agents.md),
[ADR 015](./015-agents-keep-no-tables.md), and
[ADR 016](./016-golden-architecture-principles.md).

Start with [CONTEXT.md](../../CONTEXT.md) and the [documentation map](../README.md).
