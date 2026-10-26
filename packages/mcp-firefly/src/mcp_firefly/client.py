from __future__ import annotations

from datetime import datetime
from typing import Any

from unified_home_core.config import ServiceSettings
from unified_home_core.http import ServiceHTTP
from unified_home_core.urls import normalize_firefly_base_url


class FireflySettings(ServiceSettings):
    firefly_base_url: str = ""
    firefly_access_token: str = ""
    firefly_verify_ssl: bool = True
    firefly_ca_bundle: str = ""

    @property
    def verify(self) -> bool | str:
        return self.httpx_verify(self.firefly_verify_ssl, self.firefly_ca_bundle)


class FireflyClient:
    """Minimal client for the Firefly III API (v1)."""

    def __init__(self, settings: FireflySettings | None = None) -> None:
        self.settings = settings or FireflySettings()
        self.http = ServiceHTTP(
            service="Firefly III",
            base_url=normalize_firefly_base_url(self.settings.firefly_base_url),
            headers={
                "Authorization": f"Bearer {self.settings.firefly_access_token}",
                "Accept": "application/json",
            },
            verify=self.settings.verify,
        )

    # -- system -------------------------------------------------------------

    async def get_about(self) -> dict[str, Any]:
        """Return the Firefly III version information."""
        return await self.http.request("GET", "/v1/about")

    # -- accounts -----------------------------------------------------------

    async def list_accounts(self) -> list[dict[str, Any]]:
        data = await self.http.request("GET", "/v1/accounts")
        return data.get("data", [])

    async def get_account(self, account_id: str) -> dict[str, Any]:
        data = await self.http.request("GET", f"/v1/accounts/{account_id}")
        return data.get("data", data)

    # -- transactions -------------------------------------------------------

    async def create_transaction(self, transaction: dict[str, Any]) -> dict[str, Any]:
        """Create a transaction using the grouped shape for broad compatibility."""
        data = await self.http.request(
            "POST",
            "/v1/transactions",
            json={"transactions": [transaction]},
        )
        return data.get("data", data)

    async def create_withdrawal(
        self,
        source_account_id: str,
        amount: float,
        description: str,
        currency_code: str | None = None,
        category_name: str | None = None,
        date: str | None = None,
        destination_name: str | None = None,
    ) -> dict[str, Any]:
        transaction: dict[str, Any] = {
            "type": "withdrawal",
            "source_id": source_account_id,
            "amount": str(amount),
            "description": description,
            "date": date or datetime.now().strftime("%Y-%m-%d"),
        }
        if currency_code:
            transaction["currency_code"] = currency_code
        if category_name:
            transaction["category_name"] = category_name
        if destination_name:
            transaction["destination_name"] = destination_name
        return await self.create_transaction(transaction)

    async def list_transactions(self, page: int = 1, limit: int = 50) -> list[dict[str, Any]]:
        data = await self.http.request(
            "GET",
            "/v1/transactions",
            params={"page": page, "limit": limit},
        )
        return data.get("data", [])
