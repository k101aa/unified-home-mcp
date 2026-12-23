from __future__ import annotations

import json
from typing import Any

from fastmcp import FastMCP

from .client import FireflyClient


def _summarise(created: dict[str, Any], fallback: str) -> str:
    if created.get("dry_run"):
        return "dry run, nothing posted:\n" + json.dumps(
            created.get("payload"), indent=2, ensure_ascii=False
        )
    tx_id = created.get("id") if isinstance(created, dict) else None
    return f"Created Firefly transaction {tx_id}: {fallback}"


def register(mcp: FastMCP, firefly: FireflyClient) -> None:
    """Register all Firefly III tools on the given FastMCP instance."""

    @mcp.tool()
    async def firefly_list_accounts(account_type: str | None = None) -> str:
        """List Firefly III accounts.

        ``account_type`` narrows the list: asset, expense, revenue, liability,
        cash, or a comma separated combination.
        """
        accounts = await firefly.list_accounts(account_type=account_type)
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
    async def firefly_list_categories() -> str:
        """List Firefly III categories.

        Use this to get the closed label set before categorising anything; a
        category name Firefly does not know is created silently on write.
        """
        categories = await firefly.list_categories()
        if not categories:
            return "(no categories)"
        names = [
            (c.get("attributes", {}).get("name") or "").strip()
            for c in categories
        ]
        return "\n".join(f"- {name}" for name in sorted(n for n in names if n))

    @mcp.tool()
    async def firefly_create_category(name: str) -> str:
        """Create a Firefly III category by name."""
        created = await firefly.create_category(name)
        return f"Created category {name} (id={created.get('id')})"

    @mcp.tool()
    async def firefly_create_withdrawal(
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
    ) -> str:
        """Create a withdrawal (expense) in Firefly III.

        ``date`` is an ISO date or datetime (YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS)
        and defaults to today.

        Prefer ``destination_id`` with an existing expense account. Passing
        ``destination_name`` makes Firefly create that expense account if it
        does not exist, which is how one statement import ends up with two
        hundred merchant accounts.

        ``external_id`` is the idempotency key: put the bank's own reference
        there, not a hash of the row, so two identical same-day purchases stay
        two transactions.

        ``dry_run`` returns the payload without posting.
        """
        tx = await firefly.create_withdrawal(
            source_account_id=source_account_id,
            amount=amount,
            description=description,
            currency_code=currency_code,
            category_name=category_name,
            date=date,
            destination_name=destination_name,
            destination_id=destination_id,
            external_id=external_id,
            tags=tags,
            notes=notes,
            dry_run=dry_run,
        )
        return _summarise(
            tx,
            f"{description} ({amount} {currency_code or 'account currency'})",
        )

    @mcp.tool()
    async def firefly_create_deposit(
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
    ) -> str:
        """Create a deposit (income) in Firefly III.

        Money arrives in ``destination_account_id`` from a revenue account.
        Pass ``source_id`` for an existing revenue account; ``source_name``
        makes Firefly create one if it does not exist. Omit both to use
        Firefly's default revenue account.
        """
        tx = await firefly.create_deposit(
            destination_account_id=destination_account_id,
            amount=amount,
            description=description,
            currency_code=currency_code,
            category_name=category_name,
            date=date,
            source_name=source_name,
            source_id=source_id,
            external_id=external_id,
            tags=tags,
            notes=notes,
            dry_run=dry_run,
        )
        return _summarise(
            tx,
            f"{description} ({amount} {currency_code or 'account currency'})",
        )

    @mcp.tool()
    async def firefly_create_transfer(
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
    ) -> str:
        """Move money between two asset accounts.

        Use this for anything that is not income or spending: your own
        transfers between banks, cash withdrawals, and credit card bill
        payments. Booked as a withdrawal instead, each one inflates expenses
        without a matching purchase.
        """
        tx = await firefly.create_transfer(
            source_account_id=source_account_id,
            destination_account_id=destination_account_id,
            amount=amount,
            description=description,
            currency_code=currency_code,
            category_name=category_name,
            date=date,
            external_id=external_id,
            tags=tags,
            notes=notes,
            dry_run=dry_run,
        )
        return _summarise(
            tx,
            f"{description} ({amount} {currency_code or 'account currency'})",
        )

    @mcp.tool()
    async def firefly_list_transactions(
        page: int = 1,
        limit: int = 50,
        start: str | None = None,
        end: str | None = None,
        transaction_type: str | None = None,
    ) -> str:
        """List Firefly III transactions, newest first.

        ``start`` and ``end`` are ISO dates and filter the transaction date,
        which is what you need to check whether a statement period is already
        imported. ``transaction_type`` is withdrawal, deposit or transfer.
        """
        transactions = await firefly.list_transactions(
            page=page,
            limit=limit,
            start=start,
            end=end,
            transaction_type=transaction_type,
        )
        if not transactions:
            return "(no transactions)"
        lines: list[str] = []
        for group in transactions:
            attrs = group.get("attributes", {})
            splits = attrs.get("transactions", [])
            first = splits[0] if splits else {}
            external = first.get("external_id") or ""
            category = first.get("category_name") or ""
            lines.append(
                f"- {first.get('date', '')[:10]} {first.get('type')} "
                f"{float(first.get('amount') or 0):,.2f} "
                f"{first.get('currency_code') or attrs.get('currency_code')} "
                f"| {first.get('description') or attrs.get('description')} "
                f"| category={category or '-'} "
                f"| external_id={external or '-'} "
                f"| id={group.get('id')}"
            )
        return "\n".join(lines)

    @mcp.tool()
    async def firefly_find_by_external_id(
        external_id: str,
        start: str | None = None,
        end: str | None = None,
    ) -> str:
        """Check whether a transaction with this external_id already exists.

        Use before importing to make a re-run a no-op. Always pass ``start``
        and ``end``: Firefly has no external_id index, so this scans the range.
        """
        matches = await firefly.find_by_external_id(
            external_id, start=start, end=end
        )
        if not matches:
            return f"no transaction with external_id={external_id}"
        lines = [f"{len(matches)} match(es) for external_id={external_id}"]
        for group in matches:
            attrs = group.get("attributes", {})
            lines.append(
                f"- {attrs.get('description')} {attrs.get('amount')} id={group.get('id')}"
            )
        return "\n".join(lines)
