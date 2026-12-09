---
status: accepted
date: 2026-12-09
---

# 003 Hatchet runs all background work

## Context and problem statement

A pipeline runs for minutes (extraction on a GPU, forensics) and may wait hours for a four-eyes
decision. It needs queuing, per-client fairness, timeouts, retries, cancellation, crons and a way
to survive a lost worker. We once built these ourselves around Taskiq and Redis (dispatch stamps,
sweeps for stuck runs, a rate limiter, a scheduler process), and that code kept breaking.

## Considered options

1. A plain queue (Taskiq, Celery) plus our own timeouts, sweeps, limits and scheduler.
2. [Hatchet](https://docs.hatchet.run) v1, which provides all of these on Postgres, which we
   already run.

## Decision outcome

Chosen option: 2.

- Core's pipeline is one **durable** task (`pipeline-execute`, `pool=core`). Its body only
  orchestrates: it spawns child tasks and waits on durable events, with no database, S3 or rules
  I/O of its own, so a replay after a lost worker is safe.
- Agents' work runs as child tasks routed by a required worker label (`pool=idp`, `pool=fraud`).
- A four-eyes approval waits with a durable event wait and one deadline.
- Every task declares its timeouts, retries and per-account round-robin concurrency. A permanent
  error raises `NonRetryableError`.
- Periodic work (recovery, audit checkpoints, pruning) runs as Hatchet crons.
- Hatchet Lite runs in Compose (its own `hatchet` database on our Postgres); on Kubernetes the
  client uses Hatchet's Helm chart or Hatchet Cloud.

### Consequences

- Good: no Redis, no scheduler process, no hand-written sweeps for lost tasks.
- Good: Hatchet's dashboard shows every run.
- Bad: delivery is at least once. Core records one result per stage and charges credits once per
  stage ([014](./014-credits-per-page.md)); an extraction redelivered after a lost worker can pay
  a second GPU pass (there is no extraction cache).
- Bad: a run saved but never handed to Hatchet has no Hatchet timeout; Core's recovery cron fails it.

### Confirmation

`services/core/tests/test_hatchet_embedded.py` runs the pipeline on embedded Hatchet in CI;
[A3](../ARCHITECTURE-PRINCIPLES.md) lists what each task must declare.
