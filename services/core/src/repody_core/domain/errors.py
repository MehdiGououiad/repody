"""Pure domain errors mapped to HTTP Problem Details at the API boundary."""

from typing import Any, Literal

# What an app can explain to its user in their own language. Each code has a text in the web
# app's messages (``errors``); a failure only a developer can act on has no code.
ErrorCode = Literal[
    "approval_changed",
    "approval_not_ready",
    "case_decided",
    "commit_unconfirmed",
    "draft_changed",
    "file_empty",
    "file_locked",
    "file_type",
    "files_too_large",
    "fraud_limit",
    "newer_run",
    "not_enough_credits",
    "run_finished",
    "run_in_progress",
    "self_review",
    "template_without_file",
    "workflow_incomplete",
    "workflow_not_published",
]


class CoreError(Exception):
    """Base error with HTTP status code and safe user-facing detail.

    ``code`` names the failure for the apps, with the values of its sentence in ``params``.
    """

    def __init__(
        self,
        status_code: int,
        detail: str,
        *,
        code: ErrorCode | None = None,
        params: dict[str, str | int] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.code: ErrorCode | None = code
        self.params = params or {}


class CommitUnconfirmedError(CoreError):
    """The transaction may have committed. Its source files must be retained."""

    def __init__(self) -> None:
        super().__init__(
            503,
            "Could not confirm the commit. Check the case or retry with the same Idempotency-Key.",
            code="commit_unconfirmed",
        )


class FraudRateLimitError(CoreError):
    def __init__(self, retry_after: int) -> None:
        super().__init__(
            429,
            f"Hourly fraud scan limit reached for this account. Retry in {retry_after} seconds.",
            code="fraud_limit",
            params={"minutes": -(-retry_after // 60)},
        )
        self.retry_after = retry_after


class NotFoundError(CoreError):
    """Requested resource does not exist or is outside the caller's account."""

    def __init__(self, detail: str = "Resource not found.") -> None:
        super().__init__(404, detail)


class ConflictError(CoreError):
    """Operation is not valid for the resource's current lifecycle state."""

    def __init__(self, detail: str, *, code: ErrorCode | None = None) -> None:
        super().__init__(409, detail, code=code)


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
        super().__init__(403, detail, code="self_review")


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
