---
status: accepted
date: 2026-12-09
---

# 013 Dependencies are permissive or LGPL; modules are enabled by an offline licence

## Context and problem statement

Repody is Apache-2.0 and installed by banks, some air-gapped. A copyleft or non-commercial
dependency would block a sale. Clients buy modules separately, and a licence check must work
without calling home.

## Considered options

1. Any open-source licence; licence checks against an online server.
2. Permissive or LGPL dependencies only; an offline signed licence.

## Decision outcome

Chosen option: 2.

- Allowed: MIT, BSD, Apache-2.0, MPL-2.0, ISC, LGPL (used as a library, e.g. `pycountry`,
  `python-stdnum`), and model weights under permissive licences with attribution. Not allowed:
  GPL, AGPL and non-commercial licences (so `PyMuPDF`, TruFor and DocTamper are out).
- A module runs only where it is deployed (Compose profiles, Helm toggles) and enabled
  (`REPODY_ENABLED_MODULES`).
- An offline Ed25519-signed licence (`repody_common.entitlements`) states the client's modules and
  term. After expiry, a 30-day grace period warns without stopping regulated work.

### Consequences

- Good: a client's legal review is simple; licensing works offline.
- Bad: some strong detectors (non-commercial) cannot be used.

### Confirmation

`packages/repody-common/tests/test_entitlements.py` covers the licence states. Dependency
licences are checked in review; **not yet** by an automated licence scan in CI.
