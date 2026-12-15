"""Repody IDP — stateless document rendering and VLM extraction Hatchet worker."""

import os

# ONNX Runtime's official builds send usage events to Microsoft unless this is set before it loads,
# and a library can load it on import: so here, before any module of this package. Documents'
# processing must not report anywhere.
# https://github.com/microsoft/onnxruntime/blob/main/docs/Privacy.md#disabling-telemetry
os.environ["ORT_DISABLE_TELEMETRY"] = "1"
