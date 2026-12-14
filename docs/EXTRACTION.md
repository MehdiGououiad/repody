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

IDP_INFERENCE_TIMEOUT_SECONDS=180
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

### Page routing

Before rendering, [pdf-inspector](https://github.com/firecrawl/pdf-inspector/blob/main/docs/python.md)
tells which pages of a PDF carry visible text and which are a picture of it
(`extraction/routing.py`). A scan with a hidden text layer counts as a picture.

| Page                                                  | Route                       |
| ----------------------------------------------------- | --------------------------- |
| PDF page with visible text                            | Text                        |
| Scanned page, hidden text layer, blank page           | Image                       |
| PNG, JPEG, WebP                                       | Image (`image_file`)        |
| A PDF pdf-inspector refuses but PDFium opens (damage) | Image (`inspection_failed`) |

The route is only logged today (`pages_with_text` and `page_reasons` in `document_extracted`): the
model still reads every page as an image. "Text" means the page has some, not that it decodes to the
right characters: the Arabic PDFs of the generated corpus are routed as text although part of their
text is scrambled.

### Second read (`IDP_SECOND_READ`)

The model's misreads depend on the size of the page it sees, and repeat at that size. So each
document with fields is read twice, at once: as above, and at half those pixels
(`extraction/pipeline.py`). A field the two reads disagree on is reported as unconfirmed: it is
flagged with the second value ("Read differently a second time"), and the run needs review
instead of passing. A second read that fails also sends the run to review.

| Value              | Reads twice                             | Cost                                    |
| ------------------ | --------------------------------------- | --------------------------------------- |
| `images` (default) | Photos and scans only (PNG, JPEG, WebP) | About half that extra time              |
| `all`              | Every document with fields              | About twice the model time per document |
| `off`              | Nothing                                 | A misread can pass                      |

Credits count the first read only. On six small staging documents (24 November), the second
read caught 45 of 45 wrong values and sent 2.4 % of right values to review.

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

| Symptom                     | Check                                                                                                                      |
| --------------------------- | -------------------------------------------------------------------------------------------------------------------------- |
| `Repody VLM is unavailable` | Workers reach `$IDP_INFERENCE_BASE_URL/models`                                                                             |
| 401/403                     | `IDP_INFERENCE_API_KEY`                                                                                                    |
| Timeout                     | Raise `IDP_RUN_TIMEOUT_MINUTES` and `IDP_INFERENCE_TIMEOUT_SECONDS` (≤ run timeout). VPS Compose defaults to 12 min / 600s |
| Wrong JSON                  | llama-server started with `--jinja`                                                                                        |
| Truncated output            | Reduce schema size or set page cap                                                                                         |
| Digits wrong / extra zeros  | Prefer the Q8_0 GGUF; `verbatim-string` + length/location in description                                                   |
