---
status: accepted
date: 2026-12-09
---

# 004 Agent tasks have versioned contracts; files travel as references

## Context and problem statement

Core and the agents restart at different moments, and queued tasks keep old payloads. A change to
a task's input or output must not break a task already queued or a worker not yet updated.
Hatchet payloads are stored in Postgres, so large ones are costly.

## Considered options

1. Change the contract and redeploy everything together.
2. Versioned Pydantic contracts in one shared package, additive changes only, a new task name for
   a breaking change, and files passed by reference.

## Decision outcome

Chosen option: 2.

- Contracts are Pydantic models in `packages/repody-common` (`repody_common.contracts`), each with
  a `contract_version`.
- A change is additive for at least one release: a new field is optional, an old one stays until
  every installation runs the new workers.
- A breaking change gets a new task name (`idp.extract_document.v1` → `.v2`); both run until the
  old queue drains.
- Files and large results travel as `ArtifactRef` (an S3 key and its SHA-256), never as bytes. A
  task payload stays under 256 KiB, checked when the payload is built.

### Consequences

- Good: rolling restarts and mixed versions are safe.
- Bad: old fields linger for a release.

### Confirmation

- `packages/repody-common/tests/test_contracts.py` covers the models and the payload cap.
- **Not yet:** a snapshot of the contracts' JSON Schema that fails CI on a non-additive change.
  Until it exists, review enforces the rule.
