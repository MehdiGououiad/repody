---
status: accepted
date: 2026-12-09
---

# 010 The extraction model runs outside the platform, behind an OpenAI-compatible API

## Context and problem statement

Extraction uses a vision-language model (NuExtract3) that needs a GPU. Clients run their own GPU
infrastructure or none; the hosted demo cannot afford an always-on GPU. The platform's release
cycle should not include model serving.

## Considered options

1. Ship the model in the platform's images and Helm chart.
2. Call any OpenAI-compatible endpoint; serve the model separately.

## Decision outcome

Chosen option: 2.

- The IDP worker calls an OpenAI-compatible chat-completions endpoint set by
  `IDP_INFERENCE_BASE_URL` (key `IDP_INFERENCE_API_KEY`). Pages, tokens and concurrency are bounded
  before each request.
- The hosted demo uses NuExtract3 on vLLM on [Modal](../../deploy/modal/README.md), which scales to
  zero; deploying it needs the owner's approval, as GPU time costs credits.
- On a laptop, `llama-server` serves the GGUF build ([deploy/llamacpp](../../deploy/llamacpp/README.md)).
- Clients run vLLM or another compatible server; the Helm chart does not deploy one.

### Consequences

- Good: the model can be swapped or upgraded without a platform release; air-gapped clients mirror
  it separately.
- Bad: a cold start on Modal adds latency to the first document after idle time.
- Bad: model logs live with the model's host (Modal), not in the platform's Loki.

### Confirmation

The deploy's smoke test runs a pipeline against the configured model; [A12](../ARCHITECTURE-PRINCIPLES.md)
covers budgets before GPU calls.
