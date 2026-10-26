from __future__ import annotations

from fastmcp import FastMCP

from .client import FireflyClient


def register(mcp: FastMCP, firefly: FireflyClient) -> None:
    """Register all Firefly III tools on the given FastMCP instance."""

    @mcp.tool()
    async def firefly_list_accounts() -> str:
        """List Firefly III accounts."""
        accounts = await firefly.list_accounts()
        if not accounts:
            return "(no accounts)"
        lines: list[str] = []
        for account in accounts:
            attrs = account.get("attributes", {})
            lines.append(
                f"- {attrs.get('name')} (id={account.get('id')}, "
                f"type={attrs.get('type')}, currency={attrs.get('currency_code')})"
            )
        return "\n".join(lines)

    @mcp.tool()
    async def firefly_get_account(account_id: str) -> str:
        """Get details for one Firefly III account."""
        return str(await firefly.get_account(account_id))

    @mcp.tool()
    async def firefly_create_withdrawal(
        source_account_id: str,
        amount: float,
        description: str,
        currency_code: str | None = None,
        category_name: str | None = None,
        date: str | None = None,
        destination_name: str | None = None,
    ) -> str:
        """Create a withdrawal (expense) in Firefly III.

        ``currency_code`` defaults to the source account's currency.
        ``date`` is an ISO date or datetime (YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS)
        and defaults to today. ``destination_name`` is the merchant or expense
        account; Firefly uses a default destination if omitted.
        """
        tx = await firefly.create_withdrawal(
            source_account_id=source_account_id,
            amount=amount,
            description=description,
            currency_code=currency_code,
            category_name=category_name,
            date=date,
            destination_name=destination_name,
        )
        tx_id = tx.get("id") if isinstance(tx, dict) else None
        return (
            f"Created Firefly withdrawal {tx_id}: {description} "
            f"({amount} {currency_code or 'account currency'})"
        )

    @mcp.tool()
    async def firefly_list_transactions(page: int = 1, limit: int = 50) -> str:
        """List recent Firefly III transactions."""
        transactions = await firefly.list_transactions(page=page, limit=limit)
        if not transactions:
            return "(no transactions)"
        lines: list[str] = []
        for tx in transactions:
            attrs = tx.get("attributes", {})
            lines.append(
                f"- {attrs.get('description')} "
                f"({attrs.get('amount')} {attrs.get('currency_code')}) id={tx.get('id')}"
            )
        return "\n".join(lines)
