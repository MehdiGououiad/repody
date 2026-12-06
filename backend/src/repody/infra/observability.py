"""Logging (structlog over stdlib logging) and error reporting (Sentry SDK, e.g. Bugsink).

Delegates to ``repody_common.observability.setup_observability`` so every Repody service
shares the exact same JSON log format, health-check filter, Sentry config, and OTel wiring.
"""

import os

from repody_common.observability import _trace_hatchet as _trace_hatchet
from repody_common.observability import setup_observability

from repody.settings import get_settings


def setup() -> None:
    settings = get_settings()
    setup_observability(
        settings.deployment_environment,
        log_json=settings.log_json,
        debug=settings.debug,
        quiet_health_paths=("/v1/healthz",),
        trace_hatchet=False,
    )
    if os.environ.get("OTEL_SDK_DISABLED", "true") == "false":
        _trace_hatchet()
