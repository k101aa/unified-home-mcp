from __future__ import annotations

import re
from typing import Any, AsyncIterator

from unified_home_core.config import ServiceSettings
from unified_home_core.errors import ServiceHTTPError
from unified_home_core.http import ServiceHTTP
from unified_home_core.urls import normalize_wardrowbe_base_url

API = "/api/v1"


class WardrowbeSettings(ServiceSettings):
    wardrowbe_base_url: str = ""
    wardrowbe_token: str = ""
    wardrowbe_email: str = ""
    wardrowbe_display_name: str = ""
    wardrowbe_currency: str = "INR"
    wardrowbe_verify_ssl: bool = True
    wardrowbe_ca_bundle: str = ""

    @property
    def verify(self) -> bool | str:
        return self.httpx_verify(self.wardrowbe_verify_ssl, self.wardrowbe_ca_bundle)


class WardrowbeClient:
    """Client for the wardrowbe (FastAPI) API.

    wardrowbe has no API-key or client-credentials flow: every route needs a
    Bearer JWT from an OIDC login or from dev credentials. Set
    ``WARDROWBE_TOKEN`` to reuse a token, or ``WARDROWBE_EMAIL`` to have the
    client mint one through ``POST /api/v1/auth/sync`` in dev mode and refresh
    it after a 401.
    """

    def __init__(self, settings: WardrowbeSettings | None = None) -> None:
        self.settings = settings or WardrowbeSettings()
        self.http = ServiceHTTP(
            service="wardrowbe",
            base_url=normalize_wardrowbe_base_url(
                self.settings.wardrowbe_base_url
            ),
            verify=self.settings.verify,
        )
        self._token = self.settings.wardrowbe_token.strip() or None
        self._static_token = self._token is not None
        self._backend_user_id: str | None = None

    # -- auth ---------------------------------------------------------------

    @staticmethod
    def _dev_external_id(email: str) -> str:
        """Match the id the wardrowbe frontend dev provider uses."""
        return re.sub(r"[^a-z0-9]", "-", email.lower())

    async def _mint_token(self) -> str:
        email = self.settings.wardrowbe_email.strip()
        if not email:
            raise ServiceHTTPError(
                "wardrowbe",
                None,
                "not authenticated: set WARDROWBE_TOKEN, or WARDROWBE_EMAIL "
                "for a dev-mode instance",
            )
        data = await self.http.request(
            "POST",
            f"{API}/auth/sync",
            json={
                "external_id": self._dev_external_id(email),
                "email": email,
                "display_name": (
                    self.settings.wardrowbe_display_name.strip()
                    or email.split("@")[0]
                    or "MCP"
                ),
            },
        )
        token = data.get("access_token") if isinstance(data, dict) else None
        if not token:
            raise ServiceHTTPError(
                "wardrowbe",
                None,
                "dev login returned no access_token; check WARDROWBE_EMAIL "
                "and that the server runs with DEBUG=true",
            )
        self._token = str(token)
        self._backend_user_id = (
            str(data.get("id")) if data.get("id") is not None else None
        )
        return self._token

    async def _request(
        self,
        method: str,
        path: str,
        *,
        auth: bool = True,
        retry: bool = True,
        **kwargs: Any,
    ) -> Any:
        if not auth:
            return await self.http.request(method, path, **kwargs)

        token = self._token or await self._mint_token()
        try:
            return await self.http.request(
                method,
                path,
                headers={"Authorization": f"Bearer {token}"},
                **kwargs,
            )
        except ServiceHTTPError as exc:
            if (
                exc.status_code == 401
                and retry
                and not self._static_token
            ):
                self._token = None
                return await self._request(
                    method, path, auth=auth, retry=False, **kwargs
                )
            raise

    # -- system -------------------------------------------------------------

    async def get_health(self) -> dict[str, Any]:
        return await self._request("GET", f"{API}/health", auth=False)

    async def get_auth_config(self) -> dict[str, Any]:
        return await self._request("GET", f"{API}/auth/config", auth=False)

    async def get_me(self) -> dict[str, Any]:
        return await self._request("GET", f"{API}/users/me")

    @property
    def backend_user_id(self) -> str | None:
        return self._backend_user_id

    # -- items --------------------------------------------------------------

    @staticmethod
    def _params(**values: Any) -> dict[str, Any]:
        params: dict[str, Any] = {}
        for key, value in values.items():
            if value is None:
                continue
            if isinstance(value, bool):
                params[key] = "true" if value else "false"
            else:
                params[key] = value
        return params

    async def list_items(
        self,
        *,
        item_type: str | None = None,
        subtype: str | None = None,
        status: str | None = None,
        tagging_status: str | None = None,
        favorite: bool | None = None,
        needs_wash: bool | None = None,
        is_archived: bool | None = None,
        search: str | None = None,
        sort_by: str | None = None,
        sort_order: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        params = self._params(
            type=item_type,
            subtype=subtype,
            status=status,
            tagging_status=tagging_status,
            favorite=favorite,
            needs_wash=needs_wash,
            is_archived=is_archived,
            search=search,
            sort_by=sort_by,
            sort_order=sort_order,
            page=page,
            page_size=page_size,
        )
        return await self._request("GET", f"{API}/items", params=params)

    async def iter_items(
        self,
        *,
        page_size: int = 100,
        max_pages: int = 100,
        **filters: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        page = 1
        while page <= max_pages:
            data = await self.list_items(
                page=page, page_size=page_size, **filters
            )
            items = data.get("items", []) if isinstance(data, dict) else []
            for item in items:
                yield item
            if not data.get("has_more") or not items:
                return
            page += 1
        raise ValueError("Wardrobe scan exceeded max_pages; results are incomplete")

    async def create_item(
        self, filename: str, image: bytes, content_type: str, **fields: Any
    ) -> dict[str, Any]:
        """Upload image bytes (replayable if dev authentication is refreshed)."""
        return await self._request(
            "POST", f"{API}/items",
            files={"image": (filename, image, content_type)},
            data=self._params(**fields),
        )

    async def update_item(self, item_id: str, **fields: Any) -> dict[str, Any]:
        return await self._request("PATCH", f"{API}/items/{item_id}", json=fields)

    async def get_item(self, item_id: str) -> dict[str, Any]:
        return await self._request("GET", f"{API}/items/{item_id}")

    async def get_wear_stats(self, item_id: str) -> Any:
        return await self._request("GET", f"{API}/items/{item_id}/wear-stats")

    async def get_item_types(self) -> Any:
        return await self._request("GET", f"{API}/items/types")

    # -- analytics ----------------------------------------------------------

    async def get_analytics(self, days: int = 365) -> dict[str, Any]:
        return await self._request("GET", f"{API}/analytics", params={"days": days})

    async def aclose(self) -> None:
        await self.http.aclose()
