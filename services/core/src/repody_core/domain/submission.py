"""A retry must identify both the original key and the same request."""

from dataclasses import dataclass

from repody_core.domain.errors import ConflictError, InvalidInputError


@dataclass(frozen=True)
class SubmissionIdentity:
    key: str
    request_sha256: str

    def verify_retry(self, original_sha256: str | None) -> None:
        if original_sha256 is None:
            raise ConflictError(
                "This Idempotency-Key predates request verification. Check the original run before resubmitting."
            )
        if self.request_sha256 != original_sha256:
            raise InvalidInputError(
                "Idempotency-Key was used with different inputs. Use a new key for a new submission."
            )
