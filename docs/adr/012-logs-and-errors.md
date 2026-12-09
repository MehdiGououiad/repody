---
status: accepted
date: 2026-12-09
---

# 012 Logs go to Loki, errors to Bugsink; tracing waits for a collector

## Context and problem statement

On the hosted stacks we must see every service's logs and every error, including the browser's,
on a server with limited memory. Clients bring their own observability.

## Considered options

1. A hosted service (Sentry, Grafana Cloud).
2. Self-hosted, small: Grafana Alloy and Loki for logs, Bugsink (Sentry-compatible) for errors,
   OpenTelemetry tracing when a collector is added.

## Decision outcome

Chosen option: 2.

- Every service logs structured JSON to journald; Alloy ships it to Loki (30 days), read in Grafana.
- The Python services and the web server report errors with the Sentry SDK to Bugsink. The browser
  reports through the web app's same-origin tunnel (`/api/errors`), because Bugsink sits behind
  Cloudflare Access. A one-shot service creates Bugsink's project on each deploy if it is missing.
- One rule in every service: a line logged at error level is also a Bugsink event (structlog in
  Python, pino in the web server); a warning stays in the logs. So an unexpected permanent task
  failure is logged at error level, and an expected one (a client error, a deadline) is a warning.
- OpenTelemetry instrumentation is in the code but disabled (`OTEL_SDK_DISABLED`) until a collector
  is deployed; a collector costs memory on the shared server.
- On Kubernetes, the client's collectors read the same JSON logs; Bugsink is set by DSN.

### Consequences

- Good: logs and errors stay on our server; no per-event cost.
- Bad: no traces yet.
- Bad: no alert reaches anyone yet (no contact point in Grafana or Bugsink); deferred by the owner,
  2026-12-09.
- Bad: the model's logs stay in Modal ([010](./010-external-extraction-model.md)).

### Confirmation

The deploy's smoke test sends a report to Bugsink directly and through `/api/errors` and requires
both to be accepted ([A7](../ARCHITECTURE-PRINCIPLES.md)).
