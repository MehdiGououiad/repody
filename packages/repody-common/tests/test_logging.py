"""JSON logs keep a failure's frames but never its local variables (they can hold document text)."""

import json
import logging

import pytest

from repody_common.observability import setup_observability


def test_a_logged_exception_has_frames_and_no_locals(capsys: pytest.CaptureFixture[str]) -> None:
    setup_observability("test", log_json=True, trace_hatchet=False)
    try:
        document_text = "-".join(("IBAN", "FR76", "3000"))  # noqa: F841 - must not be logged
        raise ZeroDivisionError("division by zero")
    except ZeroDivisionError:
        logging.getLogger("repody.test").exception("extraction failed")

    line = capsys.readouterr().err.strip().splitlines()[-1]
    record = json.loads(line)
    assert record["event"] == "extraction failed"
    frames = record["exception"][0]["frames"]
    assert frames
    assert all("locals" not in frame for frame in frames)
    assert "IBAN-FR76" not in line
