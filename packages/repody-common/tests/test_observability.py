"""Error reporting: an ERROR log becomes one Sentry/Bugsink event, and nothing from the stack
frames or the request leaves the service."""

import logging
from collections.abc import Iterator
from typing import Any, ClassVar

import pytest
import sentry_sdk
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
