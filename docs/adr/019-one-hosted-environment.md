---
status: accepted
date: 2026-12-17
---

# 019 One hosted environment; every merge deploys to it

## Context and problem statement

[ADR 011](./011-vps-demo-and-helm-for-clients.md) kept a staging stack beside production on the
same server, and a release tag promoted to production what staging had run. The platform has no
clients yet. The second stack took memory, GPU credits and a second set of secrets, and production
fell behind `master` between tags, so a problem seen on one stack was not always present on the
other.

## Considered options

1. Keep staging and production.
2. Keep one environment, and deploy each merge to it.

## Decision outcome

Chosen option: 2. It replaces what ADR 011 says about staging, tags and approval; the rest of 011
(one server with Compose, Helm for clients, expand/contract migrations) stands.

- A merge to `master` whose tests pass is built once, signed, and deployed to app.repody.com, with
  the same guards as before: a database backup, migrations before any service changes, a health
  wait that puts the previous release back, and the smoke test.
- A build is named by its commit's first 12 characters. There are no release tags. A rollback is
  **Actions → Deploy** from `master` with an earlier commit.
- The GitHub environment `production` accepts only the branch `master`, and no longer asks for an
  approval: the pull request's checks are the gate.

### Consequences

- Good: one stack to run, secure and read; what is deployed is `master`.
- Good: the freed memory can run the tests on our own server.
- Bad: a fault that the tests miss reaches app.repody.com before the smoke test finds it. The smoke
  test runs after the switch, and its failure does not roll back by itself.
- Bad: tests that load or break the stack have no separate place to run.
- Revisit when the first client's data arrives: bring a staging stack and an approval back.

### Confirmation

`deploy/scripts/release.test.ts` runs the deploy workflow's own steps in CI; each deploy waits for
every service to be healthy and runs `deploy/vps/smoke_test.py`.
