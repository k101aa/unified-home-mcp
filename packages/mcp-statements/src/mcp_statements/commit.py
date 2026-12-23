"""Post staged rows to Firefly III.

The store is not the only source of truth: before posting, the statement
period is read back from Firefly and anything already carrying the same
external_id is adopted rather than duplicated. That makes a commit safe even
if the staging database is lost or the same month was imported by hand.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from mcp_firefly.client import FireflyClient
from unified_home_core.reconciliation import (
    ReconciliationError, decimal_amount, invoice_payment, is_blinkit,
    matches_payment, scan_payments, unique_payment,
)

from .store import Store, money
from .reconcile import validate_statement

ACCOUNT_TYPES = {"asset", "expense", "revenue", "liability", "cash"}


class CommitError(RuntimeError):
    pass


def flows_into_source(row: sqlite3.Row) -> bool:
    """True when the money arrives in the statement account, not leaves it."""
    if row["action"] == "deposit":
        return True
    if row["action"] == "transfer":
        return money(row["deposit"]) > 0
    return False


def target_account(row: sqlite3.Row, config: dict) -> tuple[str, str]:
    """The non-statement side of a row: (account name, account type)."""
    if row["action"] == "withdrawal":
        if config.get("expense_strategy") == "single":
            return config["fallback_expense_account"], "expense"
        if config.get("expense_strategy") == "named" and row["merchant_kind"] != "brand":
            return config["fallback_expense_account"], "expense"
        return row["merchant"] or config["fallback_expense_account"], "expense"

    if row["action"] == "deposit":
        return config["revenue_account"], "revenue"

    if row["action"] == "transfer":
        name = row["counterparty"]
        if not name:
            raise CommitError(
                f"{row['external_id']}: transfer with no counterparty. "
                "Resolve it first with statement_resolve."
            )
        return name, config.get("counterparty_types", {}).get(name, "asset")

    raise CommitError(f"{row['external_id']}: unexpected action {row['action']!r}")


def _account_payload(name: str, account_type: str, config: dict) -> dict[str, Any]:
    payload: dict[str, Any] = {"name": name, "type": account_type, "currency_code": "INR"}
    cards = config.get("credit_cards", {})
    if name in cards:
        card = cards[name]
        payload.update(
            {
                "account_role": "ccAsset",
                "credit_card_type": card.get("credit_card_type", "monthlyFull"),
                "monthly_payment_date": card["monthly_payment_date"],
            }
        )
        if card.get("opening_balance") and card.get("opening_balance_date"):
            payload["opening_balance"] = card["opening_balance"]
            payload["opening_balance_date"] = card["opening_balance_date"]
        return payload
    if account_type == "asset":
        payload["account_role"] = "defaultAsset"
    elif account_type == "liability":
        payload.update({"liability_type": "debt", "liability_direction": "credit"})
    return payload


async def _accounts_by_name(firefly: FireflyClient) -> dict[str, str]:
    rows = await firefly.list_accounts()
    return {a["attributes"]["name"]: str(a["id"]) for a in rows}


def _resolve(existing: dict[str, str], account: str) -> str:
    if account in existing:
        return existing[account]
    if account.isdigit() and account in existing.values():
        return account
    raise CommitError(
        f"account {account!r} not found in Firefly. "
        f"Known asset accounts: {', '.join(sorted(existing)) or '(none)'}"
    )


async def _ensure(
    firefly: FireflyClient, existing: dict[str, str], name: str, account_type: str, config: dict
) -> str:
    if name in existing:
        return existing[name]
    if account_type not in ACCOUNT_TYPES:
        raise CommitError(f"{name!r}: unknown account type {account_type!r}")
    payload = _account_payload(name, account_type, config)
    if payload["currency_code"] == "INR" and config.get("currency_code"):
        payload["currency_code"] = config["currency_code"]
    created = await firefly.http.request("POST", "/v1/accounts", json=payload)
    data = created.get("data", {})
    existing[name] = str(data["id"])
    return existing[name]


def _existing_match(row: sqlite3.Row, payments: list[dict], account_id: str,
                    currency: str, accounts: dict[str, str], config: dict) -> str | None:
    candidates = [p for p in payments if p.get("external_id") == row["external_id"]]
    match = unique_payment(candidates)
    if match is None:
        return None
    incoming = flows_into_source(row)
    side = "destination_id" if incoming else "source_id"
    amount = money(row["withdrawal"]) or money(row["deposit"])
    target_name, _ = target_account(row, config)
    other_side = "source_id" if incoming else "destination_id"
    if (match.get("type") != row["action"] or str(match.get(side)) != account_id
            or str(match.get("currency_code") or "").upper() != currency.upper()
            or abs(decimal_amount(match.get("amount")) - amount) > Decimal("0.01")
            or str(match.get("date"))[:10] != row["date"]
            or target_name not in accounts or str(match.get(other_side)) != accounts[target_name]):
        raise ReconciliationError(f"Existing external_id {row['external_id']} conflicts with the staged payment")
    return match["group_id"]


def _invoice_match(row: sqlite3.Row, payments: list[dict], account_id: str,
                   currency: str, days: int = 2) -> str | None:
    if row["action"] != "withdrawal" or not is_blinkit(row["merchant"]):
        return None
    candidates = [p for p in payments if invoice_payment(p) and matches_payment(
        p, account_id=account_id, amount=money(row["withdrawal"]), currency=currency,
        when=row["date"], days=days,
    )]
    match = unique_payment(candidates)
    return match["group_id"] if match else None


async def _maybe_opening_balance(
    firefly: FireflyClient,
    account_id: str,
    statement: sqlite3.Row,
    existing: dict[str, str],
) -> str | None:
    """Set the account's opening balance only when the account is untouched.

    Re-applying it later would shift every balance on the account.
    """
    opening = statement["opening"]
    if not opening or statement["period_start"] is None:
        return None
    if existing:
        return None
    attrs = (await firefly.get_account(account_id)).get("attributes", {})
    if money(attrs.get("current_balance")) != 0 or attrs.get("opening_balance") not in (
        None,
        "0",
        "0.00",
    ):
        return None
    history = await firefly.http.request(
        "GET", f"/v1/accounts/{account_id}/transactions", params={"limit": 1, "page": 1}
    )
    if history.get("data"):
        return None

    opening_date = (
        date.fromisoformat(statement["period_start"]) - timedelta(days=1)
    ).isoformat()
    await firefly.update_account(
        account_id,
        {"opening_balance": str(money(opening)), "opening_balance_date": opening_date},
    )
    return opening_date


def _split(row: sqlite3.Row, config: dict, accounts: dict[str, str], source_id: str) -> dict:
    amount = money(row["withdrawal"]) or money(row["deposit"])
    name, _ = target_account(row, config)
    target = accounts[name]
    if target == source_id:
        raise CommitError(
            f"{row['external_id']}: source and destination are both {name!r}"
        )

    split: dict[str, Any] = {
        "type": row["action"],
        "date": row["date"],
        "amount": f"{amount:.2f}",
        "description": row["merchant"] or name,
        "currency_code": config.get("currency_code", "INR"),
        "external_id": row["external_id"],
        "tags": [config.get("tag", "statement-import")],
        "notes": f"{row['particulars']}\nmcc={row['mcc'] or '-'} vpa={row['vpa'] or '-'}",
    }
    if flows_into_source(row):
        split["source_id"] = target
        split["destination_id"] = source_id
    else:
        split["source_id"] = source_id
        split["destination_id"] = target
    if row["category"]:
        split["category_name"] = row["category"]
    return split


async def commit_statement(
    store: Store,
    firefly: FireflyClient,
    statement_id: str,
    *,
    confirm: bool,
    limit: int | None = None,
) -> dict:
    statement = store.statement(statement_id)
    if statement is None:
        raise CommitError(f"no statement with id {statement_id}")
    all_rows = store.rows(statement_id, status=None)
    validate_statement(statement, all_rows)
    if limit is not None and limit <= 0:
        raise CommitError("limit must be positive")

    config = store.accounts()
    accounts = await _accounts_by_name(firefly)
    source_id = _resolve(accounts, statement["account"])
    source_attrs = (await firefly.get_account(source_id)).get("attributes", {})
    currency = config.get("currency_code", "INR")
    if str(source_attrs.get("currency_code") or "").upper() != currency.upper():
        raise CommitError("Statement currency does not match the Firefly account currency")
    invoice_days = int(config.get("invoice_match_days", 2))
    if not 0 <= invoice_days <= 31:
        raise CommitError("invoice_match_days must be between 0 and 31")
    scan_days = max(3, invoice_days)

    start = statement["period_start"] or "1970-01-01"
    end = statement["period_end"] or date.today().isoformat()

    # An invoice may be dated a day or two either side of the bank posting.
    if statement["period_start"]:
        window_start = (date.fromisoformat(start) - timedelta(days=scan_days)).isoformat()
    else:
        window_start = start
    if statement["period_end"]:
        window_end = (date.fromisoformat(end) + timedelta(days=scan_days)).isoformat()
    else:
        window_end = end
    payments = await scan_payments(firefly, window_start, window_end)
    existing: dict[str, str] = {}
    for row in all_rows:
        match = _existing_match(row, payments, source_id, currency, accounts, config)
        if match:
            existing[row["external_id"]] = match

    rows = [
        r
        for r in all_rows
        if r["status"] in {"proposed", "resolved"} and r["action"] != "skip"
    ]

    # Decide every adoption before applying opening balances, creating accounts,
    # adding stock, or posting money. One invoice payment may cover only one row.
    used = {str(r["firefly_id"]) for r in store.rows()
            if r["status"] == "committed" and r["firefly_id"]}
    used.update(existing.values())
    plan_rows = []
    for row in rows:
        name, account_type = target_account(row, config)
        if account_type not in ACCOUNT_TYPES or accounts.get(name) == source_id:
            raise CommitError("Invalid counterparty account/type; reconcile the row before posting")
        invoice_id = None if row["external_id"] in existing else _invoice_match(
            row, payments, source_id, currency, invoice_days)
        if invoice_id and invoice_id in used:
            raise CommitError("Matching invoice payment is already claimed by another bank row; reconcile manually")
        if invoice_id:
            used.add(invoice_id)
        plan_rows.append({"row": row, "account": name, "type": account_type, "invoice_id": invoice_id})

    if limit:
        plan_rows = plan_rows[:limit]

    if not confirm:
        invoice_hits = [
            p
            for p in plan_rows
            if p["row"]["external_id"] not in existing
            and p["invoice_id"]
        ]
        return {
            "dry_run": True,
            "statement_id": statement_id,
            "account": statement["account"],
            "account_id": source_id,
            "current_balance": source_attrs.get("current_balance"),
            "opening_balance": statement["opening"],
            "already_in_firefly": len(existing),
            "invoiced": len(invoice_hits),
            "would_post": len(
                [
                    p
                    for p in plan_rows
                    if p["row"]["external_id"] not in existing
                    and not p["invoice_id"]
                ]
            ),
            "adopt": len(
                [
                    p
                    for p in plan_rows
                    if p["row"]["external_id"] in existing
                    or p["invoice_id"]
                ]
            ),
            "pending": plan_rows,
        }

    opening_date = await _maybe_opening_balance(firefly, source_id, statement, existing)

    posted = adopted = failed = 0
    failures: list[str] = []
    for item in plan_rows:
        row = item["row"]
        external_id = row["external_id"]

        if external_id in existing:
            store.mark_committed(external_id, existing[external_id], adopted=True)
            adopted += 1
            continue

        invoice_id = item["invoice_id"]
        if invoice_id:
            store.mark_committed(external_id, invoice_id, adopted=True)
            adopted += 1
            continue

        try:
            target_id = await _ensure(
                firefly, accounts, item["account"], item["type"], config
            )
            split = _split(row, config, accounts, source_id)
            created = await firefly.create_transaction(split)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            failures.append(f"{external_id}: {type(exc).__name__}: {exc}")
            continue

        store.mark_committed(external_id, str(created.get("id")))
        posted += 1

    after = (await firefly.get_account(source_id)).get("attributes", {})
    return {
        "dry_run": False,
        "statement_id": statement_id,
        "account": statement["account"],
        "account_id": source_id,
        "opening_balance_applied": opening_date,
        "posted": posted,
        "adopted": adopted,
        "failed": failed,
        "failures": failures,
        "balance_now": after.get("current_balance"),
    }
