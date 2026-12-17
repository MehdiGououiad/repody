# Document extraction

Repody extracts every workflow document with **NuExtract3** on an OpenAI-compatible server: vLLM with
the full model in production ([deploy/modal/README.md](../deploy/modal/README.md)), or llama-server
with a GGUF locally. Workers call it over HTTP, and the backend image ships no model weights.

| Documents      | Mode            | Code                                   | Official docs                                                                                                                                |
| -------------- | --------------- | -------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| With fields    | Structured JSON | `extraction/nuextract.py`, `render.py` | [numind/NuExtract3](https://huggingface.co/numind/NuExtract3) (vLLM); [GGUF](https://huggingface.co/numind/NuExtract3-GGUF) for llama-server |
| Without fields | Markdown        | `extraction/nuextract.py`              | same                                                                                                                                         |

The stateless IDP worker writes each document's extraction report JSON (raw structured JSON, derived
fields, or Markdown) to S3; Core Spine's `core.finalize_idp_stage` reads those reports, evaluates
`repody-rules`, settles credits, and stores the stage result in PostgreSQL.

### What you configure

Only wiring and limits; requests follow the model card (`extraction/nuextract.py`). Full env
reference: [deploy/ENV.md](../deploy/ENV.md).

```env
IDP_INFERENCE_BASE_URL=http://127.0.0.1:8081/v1
IDP_INFERENCE_MODEL=nuextract3-q8_0
IDP_INFERENCE_API_KEY=

IDP_INFERENCE_TIMEOUT_SECONDS=600
IDP_MAX_PAGES_PER_DOCUMENT=99            # default: 99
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
  IDP_INFERENCE_BASE_URL: https://your-inference-host/v1
  IDP_INFERENCE_MODEL: nuextract3-q8_0
```

Put `IDP_INFERENCE_API_KEY` in the runtime secret when the endpoint requires auth.

### NuExtract3 requests ([model card](https://huggingface.co/numind/NuExtract3), vLLM examples)

| Input               | Behaviour                                                                                                                                                                                                                                                           |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| PDF                 | Every page as PNG at **170 DPI** (the card's PDF example), or larger for a page under 3 MP (A5, receipts): drawn at the size that gives 3 MP, so small text stays sharp. All pages in one request                                                                   |
| Image               | The uploaded PNG/JPEG/WebP, turned upright by its EXIF orientation, enlarged (bicubic) to at least 3 MP when smaller, and sent as PNG. At the model server's own 1 MP floor, six small staging documents read 89.5 % of values right; at 3 MP, 99.0 % (24 November) |
| Structured          | `chat_template_kwargs`: `template` (`json.dumps(..., indent=4)`), `instructions`, `enable_thinking: false`; temperature **0.2** (the card's non-thinking mode), with or without in-context examples                                                                 |
| `instructions`      | The document's notes, then a `Field guidance:` list built from the field descriptions                                                                                                                                                                               |
| In-context examples | `developer` messages, input then expected output                                                                                                                                                                                                                    |
| Markdown            | `chat_template_kwargs.mode: "markdown"`, `enable_thinking: false`, temperature **0.2** (the card's non-thinking mode; its Markdown code example uses 1, which on staging scored 96.1 against 98.4 on 11 hard pages, and 73.9 against 93.8 on a handwritten invoice) |

### How a document is read and checked

```text
inspect ─► text ─► read ────────────────────────► fields ─┐
              │    page images + the PDF's own text        ├─► checks ─► report JSON
              └──► OCR of the pages, as a person sees them ┘
```

The model extracts; a second, independent reader verifies ([ADR 017](./adr/017-read-then-check-independently.md)).
Reading again with the same model catches little, because it repeats its own mistakes. OCR text is
never sent to the model, so the two cannot copy each other.

**What the model gets** (`extraction/reader.py`)

| Document                                                | Sent to NuExtract3                                                                                       |
| ------------------------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| PDF page with visible text                              | Its image and its own text                                                                               |
| Scanned page, photo, PNG, JPEG, WebP                    | Its image                                                                                                |
| PDF pages whose text might not fit the model's context  | Their images (`page_text_left_out` in the logs)                                                          |
| PDF page that also hides text (invisible, clipped away) | Its image: hidden text can say something else than the page shows                                        |
| Up to `IDP_PAGES_PER_CALL` pages (4), or without tables | Everything in one request                                                                                |
| Longer, with tables                                     | The tables in ranges of 4 pages, in parallel; the other fields in one request over every page            |
| An answer cut off at its token limit                    | Its tables again, in two halves; a single page that does not fit keeps its rows and reports `meta.error` |

Rows keep the order of their pages, and equal rows stay: a statement can print the same one twice.
But in a long answer the model can write the same rows again, so a row that comes back more often
than its rarest value is printed is a `mismatch`. A table part does not see the first page, so a value printed only there (a year, a currency) can be
missing from its rows.

Each step is its own Hatchet task ([ADR 018](./adr/018-one-task-per-step-of-an-extraction.md)): when a
request fails or the worker restarts, only that request is sent again.

**Page routing** (`extraction/routing.py`).
[pdf-inspector](https://github.com/firecrawl/pdf-inspector/blob/main/docs/python.md) tells which
pages of a PDF carry visible text and which are a picture of it. It decides which pages are sent
with their text, and which pages OCR reads first.

| Page                                                  | Printed text for the check                                   |
| ----------------------------------------------------- | ------------------------------------------------------------ |
| PDF page with visible text                            | pdf-inspector (the PDF's own characters), and PP-OCRv6 small |
| Scanned page, hidden text layer, blank page           | PP-OCRv6 small, on the CPU                                   |
| PNG, JPEG, WebP (`image_file`)                        | PP-OCRv6 small                                               |
| A PDF pdf-inspector refuses but PDFium opens (damage) | PP-OCRv6 small (`inspection_failed`)                         |

A PDF's own text can differ from what its page shows
([25 ways](https://arxiv.org/abs/2606.15020)), and the model reads that text. So a value found only
there is a `mismatch` when OCR can read the page. OCR is taken to read a page when it finds at least
half as many figures as the PDF's own text.

Two gaps remain, where the PDF's own text is still believed alone: documents with more than
`IDP_OCR_MAX_PAGES` pages, and pages OCR cannot read (Eastern Arabic digits). Names are not covered
either.

**Turned pages** (`extraction/upright.py`). Scans and photos taken sideways or upside down are turned
before the model and OCR read them. PaddleOCR's page-direction model,
[PP-LCNet_x1_0_doc_ori](https://huggingface.co/PaddlePaddle/PP-LCNet_x1_0_doc_ori_onnx), proposes a
quarter turn, and OCR decides between the page as it is, that turn and its opposite: the one where it
reads the most level text. On 240 upright pages (receipts, invoices, payslips and statements in French,
English and Arabic) none was turned, though the model alone turned 7. Of 360 turned ones, 357 were put
upright and 3 upside-down ones were left as they were. A smaller tilt is left alone: on twelve real photos, straightening it did not raise the score.
The `box` of a value stays in the frame of the uploaded file.

**OCR** (`extraction/ocr.py`). [RapidOCR](https://github.com/RapidAI/RapidOCR) runs PP-OCRv6 small on
ONNX Runtime with the model files inside the image. One page is read at a time per worker, while the
model works; the document with the fewest pages left goes first, so a one-page scan does not wait for
a long one to end. Pages read before time runs out still count. It does not read Arabic script or
Eastern Arabic digits. The worker turns ONNX Runtime's telemetry off.

**Checks** (`extraction/checks.py`). Each value that can be looked up gets one entry in the report,
by its key. Rows have one per value:

```json
{
  "fields": { "total": 1418.9, "line_items": [{ "unit_price": 494.15 }] },
  "checks": {
    "total": {
      "status": "confirmed",
      "source": "pdf_text",
      "page": 1,
      "box": [0.71, 0.82, 0.79, 0.84]
    },
    "line_items[0].unit_price": {
      "status": "mismatch",
      "source": null,
      "page": null,
      "box": null
    }
  }
}
```

| Status        | Meaning                                                                                                                       | The run      |
| ------------- | ----------------------------------------------------------------------------------------------------------------------------- | ------------ |
| `confirmed`   | Printed on the page, whole: `418,90` is not found in `1 418,90`                                                               | Passes       |
| `mismatch`    | Nothing printed fits the value, or only the PDF's own text has it and the page does not                                       | Needs review |
| `not_checked` | The text could not be read in time, most values were not found in it (Arabic digits), or a name or small number was not found | Needs review |

`box` is left, top, right, bottom as shares of the page, from its top left corner. It is empty when
the value is printed more than once, and `page` too when that is on several pages.

Checked: numbers, dates, IBANs, and codes (`verbatim-string` values that are at least half digits).
A number must have the sign the page prints, and an IBAN valid check digits (a 24-digit Moroccan RIB counts too).
On a credit note the minus comes from the page, however it is printed: `-170,21`, `(170,21)`,
`170,21-` or `170,21 CR`. One printed without any keeps its positive amounts. When every line is of one
unit, its price and its amount are the same number, so nothing tells which has the minus: both are
`not_checked`, reason `sign`.
Other `verbatim-string` values, such as names, and whole numbers under 100 are `not_checked` when
they are not printed: their spelling varies and OCR slips, so they are not called wrong, but a person
looks. A number that is only part of a date does not count as printed.
OCR slips that leave every digit right do not count against a value: `1 418, 90`, a label run into a
code (`SIRET42074353689602`), a lost first letter (`R67695587568` for `FR67695587568`).
A currency is a `mismatch` when it is no currency at all, or when every currency the page names beside
its amounts is another one (`N$` is the Namibian dollar, not New Zealand's). A bare `$` or `R` fits
several and proves nothing, so a currency the page does not contradict has no entry.
`05/11/2026` is two dates. The document's other dates tell which (`25/11/2026`). Else the day comes
first, except on a document in US dollars: both orders are in use there. A date read the other way, or one
in dollars that nothing settles, is `not_checked`, reason `day_month`.
An IBAN field left empty is a `mismatch`, reason `missing`, when the page prints a valid IBAN or RIB that
no other field holds. Other empty fields are not flagged: a missing VAT number would be a false alarm
each time only the customer's is printed, so ask for it with an "exists" rule.
No check: enums and free text. A whole number under 100 that is printed has no entry
either: small numbers are all over a page. A `confirmed` value is printed on the document, not proven to be the right field: catch that
with rules, such as subtotal + tax = total.

A check never fails or repeats a paid extraction: when it breaks, times out
(`IDP_OCR_TIMEOUT_SECONDS`) or has too many pages to OCR (`IDP_OCR_MAX_PAGES`), its values are
`not_checked`.

**Required fields.** A field marked `required` that comes back empty gets the check `not_checked` with the
reason `required`, so the case waits for a person and its reasons say how many required fields are empty.
Nothing is required unless the template says so.

**Kind of document.** A template can say which kind it expects (`expectedKind`). The same request then
asks the model which of eleven kinds the file is, without saying which is expected. When it is another
one, the report names it (`meta.otherKind`), the run needs review, and no rule can reject the case on
its values. Invoices, credit notes and receipts count as one kind. On 27 files (16 December 2026: invoices,
receipts, payslips and bank statements, digital, scanned and photographed), each read once with the right
template and once with a wrong one, it flagged the 27 wrong readings and none of the right ones.

**Several invoices in one file.** When a template expects an invoice, a credit note or a receipt and the
file has several pages, each page also gets its own short request: which invoice it belongs to, and whether
it is a first page, a next page or no invoice. With more than one invoice, the report says so
(`meta.invoiceCount`), the run needs review, and no rule can reject the case on its values. The count is
an estimate, so people are told "several", not how many: two invoices on the same page are read as one.
Measured on staging on 17 December 2026, on 20 files of 2 to 20 pages with several invoices (digital,
scanned, faxed, photographed; some joined for the test) and 24 invoices of 2 to 8 pages: it noticed the 20,
and none of the 24. One question about all the pages, asked with the document's fields, had noticed 1 of
the 20.

When every page is clear about its invoice, Core cuts the PDF and starts one case per invoice, with the same
workflow version and the same checks, named after the first case (`scan-7 · 1/3`). The first case then ends,
with links to the others and no values of its own; its reading of the mixed file is not charged. A person is
asked instead, as before, when a page leaves a doubt, when the workflow has several documents, when the file
is not a PDF that can be cut, when there are more than 50 invoices, when the credits run out, or when a fraud
check comes only after the extraction: that check needs the file as it was sent. On the same 20 files, 19
were cut at the right pages and 1 was left to a person; none of the 24 invoices was cut.

**Measured** (14 December 2026, saved model answers replayed through this code). On 100 French invoice
images it caught 19 of 19 wrong amounts (the second read by the same model: 10) and flagged 0.3 % of
right values. On 58 Arabic and English documents with Western digits it caught 37 of 55 wrong values
it could check; the other 18 are printed on the page but belong to another field. Documents with
Eastern Arabic digits all go to review.

On 200 French invoice images it had never seen (15 December 2026), given the true values, it flagged
4 of 3,242, on 3 invoices. Given those values with one character changed or lost, or a misplaced
decimal mark, it caught all 9,240. On 80 photographed receipts it flagged 29 of 453 right values: OCR
misses faint or crumpled print, and those go to review. There, 5 of 451 wrong amounts got through: the
changed amount was printed elsewhere on the receipt.

For names and small numbers (15 December 2026, true values against our OCR): on 25 French invoices
and 25 payslips it flagged none of the right values, and caught 90 of 93 names given one wrong
letter. OCR does not read Arabic, so an Arabic name always goes to review.

A case is rejected by a rule only on `confirmed` values: when a rule set to reject fails on a value
that is not, the case goes to review. A rule that could not be checked, because a value is missing,
sends it to review too.

### Endpoint check

```bash
curl -s "$IDP_INFERENCE_BASE_URL/models"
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

| Symptom                     | Check                                                                                                  |
| --------------------------- | ------------------------------------------------------------------------------------------------------ |
| `Repody VLM is unavailable` | Workers reach `$IDP_INFERENCE_BASE_URL/models`                                                         |
| 401/403                     | `IDP_INFERENCE_API_KEY`                                                                                |
| Timeout                     | Raise `IDP_RUN_TIMEOUT_MINUTES` and `IDP_INFERENCE_TIMEOUT_SECONDS` together. Defaults: 12 min / 600 s |
| Wrong JSON                  | llama-server started with `--jinja`                                                                    |
| Truncated output            | Reduce schema size or set page cap                                                                     |
| Digits wrong / extra zeros  | Prefer the Q8_0 GGUF; `verbatim-string` + length/location in description                               |
