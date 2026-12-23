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

    async def list_accounts(self, account_type: str | None = None) -> list[dict[str, Any]]:
        params = {"type": account_type} if account_type else None
        data = await self.http.request("GET", "/v1/accounts", params=params)
        return data.get("data", [])

    async def get_account(self, account_id: str) -> dict[str, Any]:
        data = await self.http.request("GET", f"/v1/accounts/{account_id}")
        return data.get("data", data)

    # -- categories ---------------------------------------------------------

    async def list_categories(self) -> list[dict[str, Any]]:
        data = await self.http.request("GET", "/v1/categories")
        return data.get("data", [])

    async def create_category(self, name: str) -> dict[str, Any]:
        data = await self.http.request("POST", "/v1/categories", json={"name": name})
        return data.get("data", data)

    # -- transactions -------------------------------------------------------

    async def get_transaction(self, transaction_id: str) -> dict[str, Any]:
        """Get a transaction group, including its individual journal splits."""
        data = await self.http.request("GET", f"/v1/transactions/{transaction_id}")
        return data.get("data", data)

    async def create_transaction(
        self,
        transaction: dict[str, Any],
        *,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Create a transaction using the grouped shape for broad compatibility."""
        payload = {"transactions": [transaction]}
        if dry_run:
            return {"dry_run": True, "payload": payload}
        data = await self.http.request("POST", "/v1/transactions", json=payload)
        return data.get("data", data)

    @staticmethod
    def _split(
        *,
        transaction_type: str,
        amount: float,
        description: str,
        date: str | None,
        currency_code: str | None,
        category_name: str | None,
        external_id: str | None,
        tags: list[str] | None,
        notes: str | None,
        source_id: str | None = None,
        destination_id: str | None = None,
        source_name: str | None = None,
        destination_name: str | None = None,
    ) -> dict[str, Any]:
        split: dict[str, Any] = {
            "type": transaction_type,
            "amount": str(amount),
            "description": description,
            "date": date or datetime.now().strftime("%Y-%m-%d"),
        }
        if currency_code:
            split["currency_code"] = currency_code
        if category_name:
            split["category_name"] = category_name
        if external_id:
            split["external_id"] = external_id
        if tags:
            split["tags"] = tags
        if notes:
            split["notes"] = notes
        if source_id:
            split["source_id"] = str(source_id)
        if destination_id:
            split["destination_id"] = str(destination_id)
        if source_name:
            split["source_name"] = source_name
        if destination_name:
            split["destination_name"] = destination_name
        return split

    async def create_withdrawal(
        self,
        source_account_id: str,
        amount: float,
        description: str,
        currency_code: str | None = None,
        category_name: str | None = None,
        date: str | None = None,
        destination_name: str | None = None,
        destination_id: str | None = None,
        external_id: str | None = None,
        tags: list[str] | None = None,
        notes: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        transaction = self._split(
            transaction_type="withdrawal",
            amount=amount,
            description=description,
            date=date,
            currency_code=currency_code,
            category_name=category_name,
            external_id=external_id,
            tags=tags,
            notes=notes,
            source_id=source_account_id,
            destination_id=destination_id,
            destination_name=destination_name,
        )
        return await self.create_transaction(transaction, dry_run=dry_run)

    async def create_deposit(
        self,
        destination_account_id: str,
        amount: float,
        description: str,
        currency_code: str | None = None,
        category_name: str | None = None,
        date: str | None = None,
        source_name: str | None = None,
        source_id: str | None = None,
        external_id: str | None = None,
        tags: list[str] | None = None,
        notes: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Money arriving in an asset account, from a revenue account."""
        transaction = self._split(
            transaction_type="deposit",
            amount=amount,
            description=description,
            date=date,
            currency_code=currency_code,
            category_name=category_name,
            external_id=external_id,
            tags=tags,
            notes=notes,
            source_id=source_id,
            destination_id=destination_account_id,
            source_name=source_name,
        )
        return await self.create_transaction(transaction, dry_run=dry_run)

    async def create_transfer(
        self,
        source_account_id: str,
        destination_account_id: str,
        amount: float,
        description: str,
        currency_code: str | None = None,
        category_name: str | None = None,
        date: str | None = None,
        external_id: str | None = None,
        tags: list[str] | None = None,
        notes: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Move money between two asset accounts; neither leg is income or expense."""
        transaction = self._split(
            transaction_type="transfer",
            amount=amount,
            description=description,
            date=date,
            currency_code=currency_code,
            category_name=category_name,
            external_id=external_id,
            tags=tags,
            notes=notes,
            source_id=source_account_id,
            destination_id=destination_account_id,
        )
        return await self.create_transaction(transaction, dry_run=dry_run)

    async def list_transactions(
        self,
        page: int = 1,
        limit: int = 50,
        start: str | None = None,
        end: str | None = None,
        transaction_type: str | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"page": page, "limit": limit}
        if start:
            params["start"] = start
        if end:
            params["end"] = end
        if transaction_type:
            params["type"] = transaction_type
        data = await self.http.request("GET", "/v1/transactions", params=params)
        return data.get("data", [])

    async def find_by_external_id(
        self,
        external_id: str,
        start: str | None = None,
        end: str | None = None,
        max_pages: int = 10,
    ) -> list[dict[str, Any]]:
        """Scan a date range for transactions carrying this external id.

        Firefly has no external_id index in the v1 API, so this pages through
        the range and filters client-side. Keep the range tight.
        """
        matches: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            batch = await self.list_transactions(
                page=page, limit=100, start=start, end=end
            )
            if not batch:
                break
            for group in batch:
                for split in group.get("attributes", {}).get("transactions", []):
                    if split.get("external_id") == external_id:
                        matches.append(group)
                        break
            if len(batch) < 100:
                break
        return matches
