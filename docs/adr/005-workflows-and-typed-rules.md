---
status: accepted
date: 2026-12-09
---

# 005 A workflow is a versioned definition; rules are typed conditions in a pure package

## Context and problem statement

A client designs a workflow: the documents it expects, the fields to extract from each, and the
rules the values must pass. A run must not change when the workflow is edited later. Rules must be
readable by business users and safe to evaluate. Earlier designs split a workflow over four tables,
compiled rules to Python text, and guessed amounts and dates from strings.

## Considered options

1. Tables per part, and an expression language for rules.
2. One JSON definition per published version, and rules as typed conditions evaluated by a pure
   library.

## Decision outcome

Chosen option: 2.

- A workflow's definition (documents, NuExtract field templates, rules) is one JSON document. A
  publish stores an immutable version (`workflow_versions`); a run uses the version it started with.
- Extracted values keep the type their field declares; rules compare by that type, with no
  guessing. Saving a definition rejects an operator that does not fit a field's type.
- A rule is a list of typed conditions that all must hold; its readable form is shown in the
  builder and stored on each result.
- Evaluation lives in `packages/repody-rules`: pure Python and Pydantic, no database, S3, HTTP or
  Hatchet. Core calls it directly on save, after extraction, and when a reviewer corrects a value.

### Consequences

- Good: no expression language to secure; results are reproducible from the stored version.
- Bad: "any of" needs separate rules; a total compared as a number must be declared `number`.

### Confirmation

`packages/repody-rules` has its own tests, and import-linter keeps it free of infrastructure imports.
