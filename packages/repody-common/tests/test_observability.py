"""Error reporting: an ERROR log becomes one Sentry/Bugsink event, and nothing from the stack
frames or the request leaves the service."""

import json
import logging
from collections.abc import Iterator
from typing import Any, ClassVar

import pytest
import sentry_sdk
import structlog
from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import Transport

from repody_common import observability


class _Captured(Transport):
    envelopes: ClassVar[list[Envelope]] = []

    def capture_envelope(self, envelope: Envelope) -> None:
        self.envelopes.append(envelope)


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Envelope]]:
    _Captured.envelopes = []
    real_init = sentry_sdk.init

    def init(**options: Any) -> None:
        real_init(dsn="http://key@127.0.0.1:9/1", transport=_Captured, **options)

    monkeypatch.setattr(observability.sentry_sdk, "init", init)
    yield _Captured.envelopes
    sentry_sdk.get_client().close()


def _payload(envelopes: list[Envelope]) -> bytes:
    return b"".join(item.get_bytes() for envelope in envelopes for item in envelope.items)


def test_an_error_log_is_one_event_without_local_variables(captured: list[Envelope]) -> None:
    observability.setup_observability("test", trace_hatchet=False)
    logging.getLogger("repody.test").warning("only a warning")
    try:
        # Built at run time: a literal would also appear in the frame's source context line.
        document_text = "-".join(("IBAN", "FR76", "3000"))  # noqa: F841 - must not leave
        raise ZeroDivisionError("division by zero")
    except ZeroDivisionError:
        logging.getLogger("repody.test").exception("extraction failed")
    sentry_sdk.flush()

    assert [item.type for envelope in captured for item in envelope.items] == ["event"]
    payload = _payload(captured)
    assert b"ZeroDivisionError" in payload
    assert b"IBAN-FR76" not in payload


def test_bind_log_context_scopes_correlation_ids(
    captured: list[Envelope], capsys: pytest.CaptureFixture[str]
) -> None:
    observability.setup_observability("test", log_json=True, trace_hatchet=False)
    log = structlog.get_logger("repody.test")

    with observability.bind_log_context(
        pipeline_id="pipe-1",
        account_id="acct-1",
        case_id=None,
        artifact_id="",
    ):
        log.info("inside_scope")
    log.info("outside_scope")

    lines = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.strip()]
    inside = next(item for item in lines if item["event"] == "inside_scope")
    outside = next(item for item in lines if item["event"] == "outside_scope")

    assert inside["pipeline_id"] == "pipe-1"
    assert inside["account_id"] == "acct-1"
    assert "case_id" not in inside
    assert "artifact_id" not in inside
    assert "pipeline_id" not in outside
    assert "account_id" not in outside
    assert captured == []


def test_the_urls_of_outgoing_requests_are_not_logged(
    captured: list[Envelope], capsys: pytest.CaptureFixture[str]
) -> None:
    observability.setup_observability("test", log_json=True, trace_hatchet=False)
    for name in ("httpx", "httpx2"):
        logging.getLogger(name).info("HTTP Request: GET https://model.test/?attempt_token=abc")
    assert "attempt_token" not in capsys.readouterr().err
    assert captured == []
