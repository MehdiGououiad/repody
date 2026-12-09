"""Explicit extraction error hierarchy separating permanent vs transient failures."""


class PermanentExtractionError(Exception):
    """Deterministic failure (bad file, locked PDF, digest mismatch, size/context cap, 4xx)."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class ModelRequestError(Exception):
    """The model request failed; ``non_retryable`` marks deterministic 4xx server refusals."""

    def __init__(self, detail: str, *, pages_sent: int, non_retryable: bool = False) -> None:
        super().__init__(detail)
        self.detail = detail
        self.pages_sent = pages_sent
        self.non_retryable = non_retryable


class UnreadableDocumentError(PermanentExtractionError):
    """Refused before any page reached the model (unreadable, locked, too large): not charged."""
