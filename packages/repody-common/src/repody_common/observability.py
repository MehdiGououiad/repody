"""Shared structured logging (structlog), Sentry/Bugsink error reporting, and trace context.

Used by Core API/worker, Fraud worker, and IDP worker so every service emits identical JSON
logs to Loki, suppresses healthy `/healthz` access noise, attaches `X-Request-ID`, and reports
errors without leaking document local variables.
"""

import logging
import os
import re
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from typing import TYPE_CHECKING
from uuid import uuid4

import sentry_sdk
import structlog
from sentry_sdk.integrations.logging import LoggingIntegration

if TYPE_CHECKING:
    from sentry_sdk._types import KeyValueCollectionBehaviour
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def setup_observability(
    deployment_environment: str,
    *,
    log_json: bool = True,
    debug: bool = False,
    quiet_health_paths: Sequence[str] = ("/v1/healthz", "/v1/healthz/live"),
    trace_hatchet: bool = True,
) -> None:
    """Configure stdlib + structlog JSON/console logging, Sentry SDK, and optional OTel context."""
    level = logging.DEBUG if debug else logging.INFO
    shared: list[structlog.types.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso"),
    ]
    tracing = os.environ.get("OTEL_SDK_DISABLED", "true") == "false"
    if tracing:
        shared.append(_trace_context)
    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.make_filtering_bound_logger(level),
        cache_logger_on_first_use=True,
    )
    # structlog's dict_tracebacks includes each frame's local variables: those can hold document
    # text, so JSON logs (shipped to Loki) keep the frames and drop the locals.
    no_locals = structlog.tracebacks.ExceptionDictTransformer(show_locals=False)
    renderers: list[structlog.types.Processor] = (
        [structlog.processors.ExceptionRenderer(no_locals), structlog.processors.JSONRenderer()]
        if log_json
        else [structlog.dev.ConsoleRenderer()]
    )
    handler = logging.StreamHandler()
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=shared,
            processors=[structlog.stdlib.ProcessorFormatter.remove_processors_meta, *renderers],
        )
    )
    logging.basicConfig(handlers=[handler], level=level, force=True)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "hatchet"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True
    # Their INFO lines hold full URLs, and a server can put a token in one (Modal's 303 redirects).
    for name in ("httpx", "httpx2"):
        logging.getLogger(name).setLevel(logging.WARNING)
    access = logging.getLogger("uvicorn.access")
    if quiet_health_paths and not any(isinstance(f, _QuietHealthChecks) for f in access.filters):
        access.addFilter(_QuietHealthChecks(tuple(quiet_health_paths)))

    # Errors only: tracing is handled by OpenTelemetry when OTEL_SDK_DISABLED=false, and logs go
    # to Loki. ERROR log records still become events (SDK 3 no longer enables this by default).
    # Nothing from a request or a stack frame is sent: document bytes and extracted PII must never
    # leave the service. https://docs.sentry.io/platforms/python/migration/2.x-to-3.x/
    off: KeyValueCollectionBehaviour = {"mode": "off"}
    sentry_sdk.init(
        environment=deployment_environment,
        integrations=[
            LoggingIntegration(breadcrumb_level=logging.INFO, level=None, event_level=logging.ERROR)
        ],
        data_collection={
            "user_info": False,
            "cookies": off,
            "http_headers": {"request": off},
            "http_bodies": [],
            "url_query_params": off,
            "graphql": {"document": False, "variables": False},
            "gen_ai": {"inputs": False, "outputs": False},
            "mcp": {"inputs": False, "outputs": False},
            "database_query_data": False,
            "queues": False,
            "stack_frame_variables": False,
        },
    )
    if tracing and trace_hatchet:
        _trace_hatchet()


def _trace_context(
    _logger: object, _method: str, event: structlog.types.EventDict
) -> structlog.types.EventDict:
    from opentelemetry import trace

    span = trace.get_current_span().get_span_context()
    if span.is_valid:
        event["trace_id"] = format(span.trace_id, "032x")
        event["span_id"] = format(span.span_id, "016x")
    return event


class _QuietHealthChecks(logging.Filter):
    """Drop successful healthcheck access log lines while keeping 4xx/5xx failures."""

    def __init__(self, prefixes: tuple[str, ...]) -> None:
        super().__init__()
        self._prefixes = prefixes

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5:
            path, status = str(args[2]), args[4]
            if (
                any(path.startswith(prefix) for prefix in self._prefixes)
                and isinstance(status, int)
                and status < 400
            ):
                return False
        return True


def _trace_hatchet() -> None:
    from hatchet_sdk.opentelemetry.instrumentor import HatchetInstrumentor

    HatchetInstrumentor(enable_hatchet_otel_collector=False).instrument()


@contextmanager
def bind_log_context(**fields: str | int | None) -> Generator[None]:
    """Bind non-empty correlation IDs to structlog contextvars for the scope of a task."""
    bound = {key: value for key, value in fields.items() if value is not None and value != ""}
    if not bound:
        yield
        return
    with structlog.contextvars.bound_contextvars(**bound):
        yield


class RequestIdMiddleware:
    """Bind a sanitized ``X-Request-ID`` into structlog contextvars and echo it on the response."""

    def __init__(self, app: "ASGIApp") -> None:
        self.app = app

    async def __call__(self, scope: "Scope", receive: "Receive", send: "Send") -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        incoming = ""
        for raw_key, raw_value in scope.get("headers", ()):
            if raw_key.lower() == b"x-request-id":
                incoming = raw_value.decode("latin-1").strip()
                break
        request_id = incoming if _SAFE_REQUEST_ID.match(incoming) else uuid4().hex
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)

        async def send_with_request_id(message: "Message") -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", ()))
                headers.append((b"x-request-id", request_id.encode("ascii")))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            structlog.contextvars.clear_contextvars()
