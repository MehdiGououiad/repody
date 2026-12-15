---
status: accepted
date: 2026-12-15
---

# 018 Each step of an extraction is its own Hatchet task

## Context and problem statement

`idp.extract_document.v1` did everything in one task: inspect the file, read it with the model in
several requests, read it with OCR, check, store the report. Hatchet retries a whole task. So when one
request of a long statement failed or the worker restarted, every page was read, and paid for, again.
A document also had to fit in one time limit (12 minutes), however many parts it had.

## Considered options

1. Keep one task and save each answer in object storage, to find it again on a retry.
2. One child task per step, started by a durable task.
3. A Hatchet DAG.

Option 1 rebuilds by hand what Hatchet does. A DAG declares its tasks before it starts, and here the
number of requests depends on the file and on which answers are cut off. Hatchet gives option 2 for
this case: "document processing and batch processing are the canonical examples"
([child spawning](https://docs.hatchet.run/v1/child-spawning)).

## Decision outcome

Chosen: option 2.

| Task                       | Does                                                      | How many         |
| -------------------------- | --------------------------------------------------------- | ---------------- |
| `idp.extract_document.v1`  | Durable: starts the others, decides the next requests     | One per document |
| `idp.plan_document.v1`     | Checks the file, routes and turns pages, lists requests   | One              |
| `idp.read_part.v1`         | One model request                                         | One per request  |
| `idp.read_printed_text.v1` | The PDF's own text and OCR, at the same time as the model | One              |
| `idp.finish_document.v1`   | Merges, checks, stores the report                         | One              |
| `idp.clear_work.v1`        | Hourly: deletes what the steps left more than a day ago   | Cron             |

- The contract with Core does not change: same name, input, output and failure names.
- What a step leaves for the next (answers, printed text) is personal data. It goes to
  `idp-work/<run>/` in the report bucket, never into a task's payload, which Hatchet keeps. One hourly
  clean-up covers finished, failed and cancelled runs alike.
- `IDP_RUN_TIMEOUT_MINUTES` limits one step, not the document.
- `IDP_INFERENCE_CONCURRENCY` is the number of model requests at once for all workers together, held
  by a Hatchet [concurrency limit](https://docs.hatchet.run/v1/concurrency) on `idp.read_part.v1`. A
  request waits in Hatchet's queue, not in a worker. A second limit serves the accounts in turn.
- The document's task and its requests must not share a concurrency group: the document would wait for
  requests that wait for it.
- A failed OCR step leaves the values `not_checked`; it never fails a paid extraction.

### Consequences

- Good: a failure or a restart costs one request, not the document.
- Good: a document of any length has no time limit of its own below Hatchet's six hours.
- Bad: each step reads the file from storage again, and starting steps adds about a second.
- Bad: cancelling a pipeline does not cancel the extractions it started: Hatchet cancels the run it is
  given, not its children (seen on a real engine). This was so before; Core should cancel them too.

### Confirmation

`services/idp/tests/test_hatchet_embedded.py` runs the real worker on a real Hatchet engine in CI:

- One of four requests fails once: it is sent twice, the others and each OCR page once.
- The worker is killed during a request, in the first round and in the one after a cut-off answer:
  after a restart, the same holds.
- A refused document fails under the name Core does not charge for.
