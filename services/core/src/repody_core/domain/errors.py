"""Pure domain errors mapped to HTTP Problem Details at the API boundary."""

from typing import Any


class CoreError(Exception):
    """Base error with HTTP status code and safe user-facing detail."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class CommitUnconfirmedError(CoreError):
    """The transaction may have committed. Its source files must be retained."""

    def __init__(self) -> None:
        super().__init__(
            503,
            "Could not confirm the commit. Check the case or retry with the same Idempotency-Key.",
        )


class FraudRateLimitError(CoreError):
    def __init__(self, retry_after: int) -> None:
        super().__init__(
            429,
            f"Hourly fraud scan limit reached for this account. Retry in {retry_after} seconds.",
        )
        self.retry_after = retry_after


class NotFoundError(CoreError):
    """Requested resource does not exist or is outside the caller's account."""

    def __init__(self, detail: str = "Resource not found.") -> None:
        super().__init__(404, detail)


class ConflictError(CoreError):
    """Operation is not valid for the resource's current lifecycle state."""

    def __init__(self, detail: str) -> None:
        super().__init__(409, detail)


class InvalidInputError(CoreError):
    """The request is well formed but refers to something that doesn't exist in the resource."""

    def __init__(self, detail: str) -> None:
        super().__init__(422, detail)


class ForbiddenError(CoreError):
    """Caller or installation lacks license entitlement or permission."""

    def __init__(self, detail: str) -> None:
        super().__init__(403, detail)


class FourEyesViolationError(CoreError):
    """Raised when Maker and Checker are the same actor."""

    def __init__(
        self,
        detail: str = "Four-eyes violation: the Checker must be a different user than the Maker.",
    ) -> None:
        super().__init__(403, detail)


class DuplicatePipelineSubmissionError(Exception):
    """Raised when a concurrent submission already won the unique idempotency key."""

    def __init__(self, existing: Any) -> None:
        super().__init__(f"Duplicate pipeline submission: {getattr(existing, 'id', existing)}")
        self.existing = existing


class IncompleteExtractionError(CoreError):
    """At least one child failed with unknown usage. Only validated pages are billable."""

    def __init__(self, pages_processed: int) -> None:
        super().__init__(502, "One or more document extractions failed.")
        self.pages_processed = pages_processed


class DocumentsRefusedError(CoreError):
    """Every failed extraction was refused before reading. Other documents may have been read."""

    def __init__(self, detail: str, *, pages_processed: int = 0) -> None:
        super().__init__(422, detail)
        self.pages_processed = pages_processed
