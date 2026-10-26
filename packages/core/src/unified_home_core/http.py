from __future__ import annotations

from typing import Any

import httpx

from .errors import ServiceHTTPError


class ServiceHTTP:
    """Thin async HTTP wrapper with shared auth headers, TLS options, and errors."""

    def __init__(
        self,
        *,
        service: str,
        base_url: str,
        headers: dict[str, str] | None = None,
        verify: bool | str = True,
        timeout: float = 30.0,
    ) -> None:
        self.service = service
        self.base_url = base_url.rstrip("/")
        self.headers = headers or {}
        self.verify = verify
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(verify=self.verify, timeout=self.timeout)
        return self._client

    async def request(self, method: str, path: str, **kwargs: Any) -> Any:
        if not self.base_url:
            raise ServiceHTTPError(
                self.service,
                None,
                f"{self.service} base URL is not configured",
            )
        client = self._get_client()
        headers = {**self.headers, **kwargs.pop("headers", {})}
        try:
            response = await client.request(
                method,
                f"{self.base_url}{path}",
                headers=headers,
                **kwargs,
            )
            response.raise_for_status()
            if response.status_code == 204 or not response.content:
                return None
            return response.json()
        except httpx.HTTPStatusError as exc:
            raise ServiceHTTPError(
                self.service,
                exc.response.status_code,
                exc.response.text,
            ) from exc
        except httpx.RequestError as exc:
            raise ServiceHTTPError(self.service, None, str(exc)) from exc

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
