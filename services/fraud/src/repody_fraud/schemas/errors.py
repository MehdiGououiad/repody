"""The one error a Fraud task raises on purpose."""


class ValidationError(Exception):
    """A source document can't be scanned as given (size, digest, format): retrying won't help."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail
