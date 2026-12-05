# Document extraction

Repody extracts every workflow document with **NuExtract3** on an OpenAI-compatible server: vLLM with
the full model in production ([deploy/modal/README.md](../deploy/modal/README.md)), or llama-server
with a GGUF locally. Workers call it over HTTP, and the backend image ships no model weights.

| Documents      | Mode            | Code                                   | Official docs                                                                                                                                |
| -------------- | --------------- | -------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| With fields    | Structured JSON | `extraction/nuextract.py`, `render.py` | [numind/NuExtract3](https://huggingface.co/numind/NuExtract3) (vLLM); [GGUF](https://huggingface.co/numind/NuExtract3-GGUF) for llama-server |
| Without fields | Markdown        | `extraction/nuextract.py`              | same                                                                                                                                         |

The standalone IDP workflow stores the model answer as `extraction.rawText` or
`extraction.markdownText`, and stores the leaf values in `extracted_fields`.

## Extract documents from a Core case

For reusable workflows, create a draft with `POST /api/core/v1/workflows`. The definition holds
`documents`, `rules`, and optional `locale` and `timezone`. Save a draft with
`PUT /api/core/v1/workflows/{workflow_id}/draft`. Include the latest `revision` as
`expected_revision` when saving or publishing. Publish with
`POST /api/core/v1/workflows/{workflow_id}/publish` to create an immutable version. An edit to the
draft leaves the published version available to run. Read any published version at
`GET /api/core/v1/workflows/{workflow_id}/versions/{version}`.

After uploading the sources to a Core case, create its pipeline with an `idp_workflow` stage.
Pass `workflow_id` and an explicit `artifact_id` and `template_id` assignment for every template.
When `workflow_version` is omitted, Core selects the latest published version. Core resolves and
saves that version before dispatch, so later edits and publishes cannot change a queued run.

### Inline extraction

Upload sources to `POST /api/core/v1/cases/with-files`. Send `POST /api/core/v1/cases/{case_id}/pipelines`
with an `idp_documents` stage and an explicit source and template for each document.

```json
{
  "stages": [
    {
      "kind": "idp_documents",
      "documents": [
        {
          "artifact_id": "art-example",
          "template": {
            "id": "invoice",
            "documentType": "Invoice",
            "schema": [{ "id": "total", "name": "Total Amount", "templateType": "number" }]
          }
        }
      ]
    }
  ]
}
```

Core saves the supplied templates with the pipeline and starts one `idp.extract_document.v1`
Hatchet child per assigned source. IDP reads the source from object storage and writes a JSON
report to the same storage service. Core registers the reports on the case and records each
source ID, template ID, and page count on the stage result. Read the report through
`GET /api/core/v1/cases/{case_id}/artifacts/{artifact_id}` using the report artifact ID.

An `idp_documents` stage can also carry `rules`, `locale`, and `timezone`. Core validates the
rules before dispatch and runs them against the stored reports after extraction. Core records
the rule counts with the stage and attaches a versioned JSON rule report to the case. A failed
reject rule ends the pipeline. An incomplete extraction or a rule that needs review opens a
Four-Eyes task unless a later stage already supplies a gate.

The full pipeline task input has a 256 KiB limit. Core reads verified extraction reports once
when a rule, a following stage or an approval needs the fields. The fields and document context
also have a 256 KiB limit when handed to another task. If that handoff is too large,
the pipeline reports a size error and the original reports remain available on the case.
Legacy API-key clients submit to IDP. Core runs its own published workflows through the
standalone extraction worker. See
[ADR 015](./adr/015-agents-keep-no-tables.md) and [Hatchet child spawning](https://docs.hatchet.run/v1/child-spawning).

### What you configure

Only wiring and limits; requests follow the model card (`extraction/nuextract.py`).

```env
AUDIT_INFERENCE_BASE_URL=http://127.0.0.1:8081/v1
AUDIT_INFERENCE_MODEL=nuextract3-q8_0
AUDIT_INFERENCE_API_KEY=

AUDIT_INFERENCE_TIMEOUT_SECONDS=180
AUDIT_MAX_PAGES_PER_DOCUMENT=              # default: every page
```

### Local development

```powershell
winget install ggml.llamacpp
bun run llamacpp:download
copy deploy\llamacpp\paths.local.env.example deploy\llamacpp\paths.local.env
bun run llamacpp:serve
bun run llamacpp:verify
```

Guide: [deploy/llamacpp/README.md](../deploy/llamacpp/README.md).

### Kubernetes

Set the endpoints in the chart's `config` (`deploy/helm/repody/values.yaml`):

```yaml
config:
  AUDIT_INFERENCE_BASE_URL: https://your-inference-host/v1
  AUDIT_INFERENCE_MODEL: nuextract3-q8_0
```

Put `AUDIT_INFERENCE_API_KEY` in the runtime secret when the endpoint requires auth.

### NuExtract3 requests ([model card](https://huggingface.co/numind/NuExtract3), vLLM examples)

| Input               | Behaviour                                                                                                                                                                                                                                                           |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| PDF                 | Every page as PNG at **170 DPI** (the card's PDF example), or larger for a page under 3 MP (A5, receipts): drawn at the size that gives 3 MP, so small text stays sharp. All pages in one request                                                                   |
| Image               | The uploaded PNG/JPEG/WebP, turned upright by its EXIF orientation, enlarged (bicubic) to at least 3 MP when smaller, and sent as PNG. At the model server's own 1 MP floor, six small staging documents read 89.5 % of values right; at 3 MP, 99.0 % (24 November) |
| Structured          | `chat_template_kwargs`: `template` (`json.dumps(..., indent=4)`), `instructions`, `enable_thinking: false`; temperature **0.2** (the card's non-thinking mode), with or without in-context examples                                                                 |
| `instructions`      | The document's notes, then a `Field guidance:` list built from the field descriptions                                                                                                                                                                               |
| In-context examples | `developer` messages, input then expected output                                                                                                                                                                                                                    |
| Markdown            | `chat_template_kwargs.mode: "markdown"`, `enable_thinking: false`, temperature **0.2** (the card's non-thinking mode; its Markdown code example uses 1, which on staging scored 96.1 against 98.4 on 11 hard pages, and 73.9 against 93.8 on a handwritten invoice) |

### Second read (`AUDIT_SECOND_READ`)

The model's misreads depend on the size of the page it sees, and repeat at that size. So each
document with fields is read twice, at once: as above, and at half those pixels
(`extraction/pipeline.py`). A field the two reads disagree on is reported as unconfirmed: it is
flagged with the second value ("Read differently a second time"), and the run needs review
instead of passing. A second read that fails also sends the run to review.

| Value           | Reads twice                             | Cost                                    |
| --------------- | --------------------------------------- | --------------------------------------- |
| `all` (default) | Every document with fields              | About twice the model time per document |
| `images`        | Photos and scans only (PNG, JPEG, WebP) | About half that extra time              |
| `off`           | Nothing                                 | A misread can pass                      |

Credits count the first read only. On six small staging documents (24 November), the second
read caught 45 of 45 wrong values and sent 2.4 % of right values to review.

### Endpoint check

```bash
curl -s "$AUDIT_INFERENCE_BASE_URL/models"
bun run llamacpp:verify
```

### Extraction accuracy (NuExtract contract)

Follow the [NuExtract3 guide](https://github.com/numindai/nuextract) - do not hardcode document-specific rules:

| Practice                                                            | Why                                                                                                                                      |
| ------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| Use `verbatim-string` for exact copy                                | Official type for no reformulation                                                                                                       |
| Format/location hints in field **description**                      | Maps to `instructions`                                                                                                                   |
| Prefer native image uploads                                         | Avoids extra PDF -> PNG                                                                                                                  |
| Import NuExtract JSON templates in the builder                      | Same constructors as the docs                                                                                                            |
| Prefer one **full name** field on ID photos                         | Split nom/prenom often swaps on holograms                                                                                                |
| Missing fields are `null`                                           | Official empty result                                                                                                                    |
| Read ambiguous numeric dates (US `10/01/2014`) as `verbatim-string` | A `date` field reads them day first, even with an instruction or a field description saying otherwise (measured on staging, 18 November) |

### Troubleshooting (NuExtract)

| Symptom                     | Check                                                                                                                              |
| --------------------------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| `Repody VLM is unavailable` | Workers reach `$AUDIT_INFERENCE_BASE_URL/models`                                                                                   |
| 401/403                     | `AUDIT_INFERENCE_API_KEY`                                                                                                          |
| Timeout                     | Raise `AUDIT_RUN_TIMEOUT_MINUTES` and `AUDIT_INFERENCE_TIMEOUT_SECONDS` (≤ run timeout). Compose extract defaults to 10 min / 600s |
| Wrong JSON                  | llama-server started with `--jinja`                                                                                                |
| Truncated output            | Reduce schema size or set page cap                                                                                                 |
| Digits wrong / extra zeros  | Prefer the Q8_0 GGUF; `verbatim-string` + length/location in description                                                           |

## Run a published workflow from an integration

Send `POST /api/core/v1/workflows/{workflow_id}/runs` with a Keycloak bearer
access token. The caller needs Core's `case:write` permission and access to
the workflow's tenant. For unattended integrations, use the client credentials
grant with an account-scoped service account that has the `operator` role.
The token audience must match Core's configured audience. In shared mode the
token also needs the account's `client-*` group. See the
[Keycloak service account configuration](https://www.keycloak.org/docs/latest/server_admin/index.html#_service_accounts).

The request is multipart. Send one `documents` field per `files` field, in the
same order. A document field contains the template ID from the published
definition. Every template needs at least one file. The total file limit is
25 MiB across up to 20 files. Core accepts PDF, PNG, JPEG, and WebP images.

```bash
curl --fail-with-body "$REPODY_URL/api/core/v1/workflows/$WORKFLOW_ID/runs" \
  -H "Authorization: Bearer $REPODY_ACCESS_TOKEN" \
  -H "Idempotency-Key: invoice-batch-1042" \
  -F "workflow_version=1" \
  -F "external_ref=invoice-batch-1042" \
  -F "files=@invoice.pdf" -F "documents=invoice"
```

Pin `workflow_version` for reproducible runs. Omitting it selects the latest
published version. With an idempotency key, retry the same submission using the
same identity, workflow, and key. Core returns the original case and pipeline
IDs. Use a fresh key for a new submission.

Core returns `202 Accepted` and a `Location` header for pipeline status. Poll
`GET /api/core/v1/pipelines/{pipeline_id}` with the same access token. The
completed stage links to document and rule reports. Download them from
`GET /api/core/v1/cases/{case_id}/artifacts/{artifact_id}`. These reads require
Core's `case:read` permission on the case's tenant.

Existing workflow API keys continue to use the legacy IDP run endpoints.

## Core extraction credits

Core debits one credit per page reported by a committed native IDP stage. A stage
that flags a case for review or rejects it under a rule can already have done
extraction work. Its debit is recorded with the stage. Retrying the same stage
does not charge it again. Queued cancellations and Fraud stages have no Core
debit.

- `GET /api/core/v1/credits/usage` lists balances, grants, pages and extraction
  stage counts. Operators and tenant admins see their own account. Platform
  admins can list all accounts or filter by `account_id`. The row with a null
  account tracks deployment-level usage.
- `POST /api/core/v1/credits/grants` allows a platform admin to grant credits. Send
  `account_id`, a positive integer `amount`, a `note`, and an
  `Idempotency-Key` header. A matching retry returns the original receipt. A
  different request with the same account and key returns `409`.

The ledger starts with new results. To enforce balances for tenant IDP runs, set
`REPODY_CORE_CREDITS_ENFORCED=true` after upgrading both Core and IDP workers
and draining unreserved runs. Core reserves one credit per image and
`REPODY_CORE_CREDIT_PAGE_LIMIT` per PDF (default 20). A request that cannot cover
the full reserve receives `402` before scheduling, even for a shorter PDF.
The worker enforces the page budget with `idp.extract_document.v2`.
Deployment-level runs without a tenant and Fraud stages do not require a
reservation.

A completed IDP stage settles its reported pages and releases unused credits.
A terminal pipeline releases holds for stages it never started. A started stage
that terminates without reporting pages settles its estimate. `held` shows
pending reservations and `available` is the balance a new run can use.

Existing legacy runs still use the legacy ledger. Core does not import older
balances or entries.
