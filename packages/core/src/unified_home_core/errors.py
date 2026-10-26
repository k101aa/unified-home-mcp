from __future__ import annotations

_STATUS_HINTS = {
    401: "Check your API key or token.",
    403: "The key or token lacks the required permission.",
    404: "The resource or endpoint does not exist.",
    429: "Rate limited; retry later.",
}


class ServiceHTTPError(Exception):
    """A normalized error raised by a backing service."""

    def __init__(self, service: str, status_code: int | None, detail: str) -> None:
        self.service = service
        self.status_code = status_code
        self.detail = detail
        super().__init__(self._message())

    def _message(self) -> str:
        if self.status_code is None:
            return f"{self.service} connection error: {self.detail}"
        hint = _STATUS_HINTS.get(self.status_code, "")
        suffix = f" {hint}" if hint else ""
        return f"{self.service} API error {self.status_code}: {self.detail}{suffix}"
