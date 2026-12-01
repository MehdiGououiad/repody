"""Swappable ``VisualExplainer`` implementations for cropped forensic VLM inspection.

Upgrades visual explanation to feed ``Qwen3-VL`` (Apache-2.0 via on-prem vLLM)
a 2.5x high-resolution hotspot and nearby comparison crop alongside structured findings.
"""

from __future__ import annotations

import base64

import httpx
import structlog

from repody_common.contracts import FraudFinding
from repody_fraud.settings import get_settings

log = structlog.get_logger(__name__)


def _format_structured_findings(findings: list[FraudFinding]) -> str:
    lines: list[str] = []
    for item in findings[:8]:
        parts = [
            f"Tier-{item.tier}",
            item.signal_class,
            item.signal_family,
            f"conf={item.confidence:.2f}",
        ]
        if item.page is not None:
            parts.append(f"p{item.page}")
        if item.field_path:
            parts.append(f"field={item.field_path}")
        lines.append(f"- [{' | '.join(parts)}] {item.code}: {item.detail}")
    return "\n".join(lines) if lines else "- No structured findings supplied."


class VllmVisualExplainer:
    """Optional Qwen3-VL Apache-2.0 explainer over an OpenAI-compatible on-prem vLLM server."""

    def __init__(self, *, base_url: str, api_key: str, model: str) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model

    async def explain_region(
        self,
        image_png: bytes,
        findings: list[FraudFinding],
        *,
        reference_crop_png: bytes | None = None,
    ) -> str | None:
        """Send a 2.5x hotspot crop + optional same-row reference crop to Qwen3-VL."""
        b64 = base64.b64encode(image_png).decode("ascii")
        structured_context = _format_structured_findings(findings)
        comparison_clause = (
            "Image 1 is a 2.5x magnified raw crop of the flagged hotspot; Image 2 is an adjacent "
            "comparison crop from the same document. Compare typography "
            "(serifs, stroke weight, baseline alignment, kerning), background noise texture, and "
            "compression halos between Image 1 and Image 2."
            if reference_crop_png is not None
            else "Image 1 is a 2.5x magnified raw crop of the flagged hotspot. Inspect typography "
            "(stroke weight, baseline alignment, kerning), ink halos, and background texture."
        )
        prompt = (
            "You are preparing a document-integrity note for an independent "
            "reviewer. Write a concise, objective explanation grounded strictly in the visual "
            f"crops and Tier 1-3 signals below.\n\n{comparison_clause}\n\n"
            f"Structured Tier 1-3 Signals:\n{structured_context}"
        )

        content: list[dict[str, object]] = [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
        ]
        if reference_crop_png is not None:
            ref_b64 = base64.b64encode(reference_crop_png).decode("ascii")
            content.append(
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{ref_b64}"}}
            )

        payload = {
            "model": self._model,
            "max_tokens": 300,
            "temperature": 0.1,
            "messages": [{"role": "user", "content": content}],
        }
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(
                    f"{self._base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    json=payload,
                )
                resp.raise_for_status()
                body = resp.json()
                return str(body["choices"][0]["message"]["content"]).strip()
        except Exception as exc:
            log.warning("visual_explainer_failed", error=repr(exc))
            return None


# Backward-compatible alias for existing imports.
OpenAIVisualExplainer = VllmVisualExplainer


def build_explainer() -> VllmVisualExplainer | None:
    """Instantiate configured Qwen3-VL explainer from settings, or None when disabled."""
    settings = get_settings()
    if not settings.explainer_base_url:
        return None
    key = settings.explainer_api_key.get_secret_value() if settings.explainer_api_key else "local"
    return VllmVisualExplainer(
        base_url=settings.explainer_base_url,
        api_key=key,
        model=settings.explainer_model,
    )
