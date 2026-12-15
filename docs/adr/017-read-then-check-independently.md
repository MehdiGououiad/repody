---
status: accepted
date: 2026-12-15
---

# 017 The model reads images and the PDF's own text; OCR checks it independently

## Context and problem statement

The IDP worker sent every page as an image in one request. Three things went wrong. Bank statements
lost digits and rows although the PDF held the exact characters. An answer holds about 380 table
rows, so a longer document came back cut off. And when a PDF had its own text, values were checked
against that text only, which can differ from what the page shows.

## Considered options

For reading, measured on five generated digital statements (813 rows), as rows with every value
right:

| Option                                       | Rows right |
| -------------------------------------------- | ---------- |
| 1. Page images, whole document (before)      | 96.1 %     |
| 2. Page images, one page per request         | 72.6 %     |
| 3. Images and the PDF's text, one page each  | 94.8 %     |
| 4. Images and the PDF's text, whole document | 99.4 %     |

One page per request hurts: a page alone has lost its column headers and its year. Four pages with
their text keep enough of it, and beat a longer answer. On four digital statements of 15 to 21 pages
(560 to 789 rows), one request per document got almost nothing right: the answer was cut off. Parts
of 8 pages repeated 80 rows in one document; parts of 4 repeated none and took half the time.

Scans gain from parts of 4 as well, without any text: on ten scanned or photographed statements of 7
or 8 pages, wrong values fell from 813 to 410, and one document got slightly worse (41 to 45).

For scans, sending OCR text next to the image was tried as well: 83.8 % with it and 84.7 % without
(three scans, 334 rows, one page per request). A [study by SAP](https://aclanthology.org/2026.eacl-industry.28.pdf)
also finds that OCR text barely changes a strong model.

For tables: parsing them with code ([Camelot](https://camelot-py.readthedocs.io/)) got 1,620 of 1,623
rows right on digital PDFs, but needs straight pages and no model of the fields. Option 4 comes
close without a second path.

## Decision outcome

Chosen: option 4, with parts only where one answer cannot hold the rows, and OCR as a separate check.

- The model gets each page's image and, after the images, the text of the PDF pages whose text is
  visible. [Anthropic](https://platform.claude.com/docs/en/build-with-claude/pdf-support) and
  [OpenAI](https://developers.openai.com/api/docs/guides/file-inputs) also give their models both. A
  page that hides text is sent as an image only, and so are pages whose text might not fit the
  model's context.
- Up to `IDP_PAGES_PER_CALL` pages go in one request. A longer document with tables is read in page
  ranges; an answer that is cut off is read again in halves.
- OCR text is never sent to the model. OCR reads the pages as a person sees them, and a value that
  only the PDF's own text has is a `mismatch` on a page OCR can read: the two
  [can differ](https://arxiv.org/abs/2606.15020).
- The worker's contract stays `idp.extract_document.v1`, with the same report.

### Consequences

- Good: exact digits on digital PDFs, tables longer than one answer, and no shared source between
  reader and check.
- Bad: OCR now also reads digital pages (up to `IDP_OCR_MAX_PAGES`), which costs CPU time. Beyond
  that limit, and on pages with Eastern Arabic digits, the PDF's own text is still believed alone.
- Bad: the fields outside the tables still need every page in one request, so the model's context
  (131,072 tokens) ends at about 30 pages.
- Bad: the check does not help where OCR and the model misread the same handwriting. Rules on sums do.
- A Hatchet retry read every part again, until [ADR 018](./018-one-task-per-step-of-an-extraction.md).

### Confirmation

- `services/idp/tests/test_extraction.py` and `test_checks.py`: text sent, hidden text not sent,
  parts, cut-off answers, a value the page does not show.
- Four generated invoices whose printed total covers another one in the PDF's text: the hidden total is
  found only in that text, on pages OCR reads. No number of the four genuine ones is.
- Replaying the answer with 80 repeated rows flags those 80 and no other.
- `benchmarks/idp/local.py` scores a checkout before a merge.
