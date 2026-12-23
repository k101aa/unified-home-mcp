"""Strict, read-only payment matching shared by the invoice and bank pipelines."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any


class ReconciliationError(ValueError):
    pass


def decimal_amount(value: Any) -> Decimal:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ReconciliationError(f"Invalid monetary value: {value!r}") from exc
    if not amount.is_finite():
        raise ReconciliationError("Non-finite monetary value")
    return amount


async def scan_payments(
    firefly: Any, start: str, end: str, max_pages: int = 100
) -> list[dict]:
    """Read every split; never silently accept a truncated payment scan."""
    payments = []
    seen: set[tuple[str, str]] = set()
    for page in range(1, max_pages + 1):
        batch = await firefly.list_transactions(
            start=start, end=end, limit=100, page=page
        )
        if not batch:
            return payments
        for group in batch:
            splits = group.get("attributes", {}).get("transactions") or []
            for split in splits:
                group_id = str(group.get("id") or "")
                journal = str(split.get("transaction_journal_id") or "")
                identity = (group_id, journal)
                if not group_id or not journal or identity in seen:
                    raise ReconciliationError(
                        "Payment scan has missing/repeated IDs; cannot reconcile safely"
                    )
                seen.add(identity)
                payments.append(
                    {**split, "group_id": group_id, "split_count": len(splits)}
                )
        if len(batch) < 100:
            return payments
    raise ReconciliationError(
        "Payment scan exceeded max_pages; reconciliation is incomplete"
    )


def is_blinkit(text: Any) -> bool:
    return bool(
        re.search(
            r"\b(blinkit|blink\s+commerce|grofers)\b", str(text or ""), re.IGNORECASE
        )
    )


def blinkit_payment(payment: dict) -> bool:
    return any(
        is_blinkit(payment.get(key)) for key in ("description", "destination_name")
    )


def invoice_payment(payment: dict) -> bool:
    return str(payment.get("external_id") or "").startswith("blinkit:") or (
        "blinkit-invoice" in (payment.get("tags") or []) and blinkit_payment(payment)
    )


def matches_payment(
    payment: dict,
    *,
    account_id: str,
    amount: Decimal,
    currency: str,
    when: str,
    days: int,
    require_blinkit: bool = True,
) -> bool:
    if (
        payment.get("type") != "withdrawal"
        or str(payment.get("source_id")) != account_id
        or str(payment.get("currency_code") or "").upper() != currency.upper()
    ):
        return False
    if require_blinkit and not (blinkit_payment(payment) or invoice_payment(payment)):
        return False
    try:
        delta = abs(
            (
                date.fromisoformat(str(payment.get("date"))[:10])
                - date.fromisoformat(when)
            ).days
        )
        close = abs(decimal_amount(payment.get("amount")) - amount) <= Decimal("0.01")
    except (ValueError, InvalidOperation):
        return False
    return close and delta <= days


def unique_payment(candidates: list[dict]) -> dict | None:
    if len(candidates) > 1:
        raise ReconciliationError(
            "Multiple matching payments; resolve the ambiguity before posting"
        )
    if not candidates:
        return None
    match = candidates[0]
    if match["split_count"] != 1:
        raise ReconciliationError(
            "Matching payment is a split transaction group; manual reconciliation required"
        )
    return match
