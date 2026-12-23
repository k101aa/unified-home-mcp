"""Recompute statement reconciliation from staged rows before any write."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from unified_home_core.reconciliation import ReconciliationError, decimal_amount


def validate_statement(statement: Any, rows: list) -> None:
    if not statement["reconciled"]:
        raise ReconciliationError(
            "Statement is not reconciled; fix the source and re-import before posting"
        )
    if not rows:
        raise ReconciliationError("Statement has no staged transactions")
    if statement["opening"] is None or statement["closing"] is None:
        raise ReconciliationError("Opening and closing balances are required")
    if not statement["period_start"] or not statement["period_end"]:
        raise ReconciliationError("Statement period dates are required")
    running = decimal_amount(statement["opening"])
    debits = credits = Decimal(0)
    previous = date.fromisoformat(statement["period_start"])
    end = date.fromisoformat(statement["period_end"])
    for row in rows:
        day = date.fromisoformat(row["date"])
        if not previous <= day <= end:
            raise ReconciliationError(
                "Staged transaction dates are out of order or outside the statement period"
            )
        previous = day
        debit, credit = (
            decimal_amount(row["withdrawal"]),
            decimal_amount(row["deposit"]),
        )
        if debit < 0 or credit < 0 or (debit > 0) == (credit > 0):
            raise ReconciliationError(
                "Each statement row must have exactly one positive debit or credit"
            )
        if row["status"] not in {"proposed", "resolved", "committed"}:
            raise ReconciliationError(
                "Statement has unresolved/skipped rows; resolve every row before posting"
            )
        action = row["action"]
        if (
            action not in {"withdrawal", "deposit", "transfer"}
            or action == "withdrawal"
            and not debit
            or action == "deposit"
            and not credit
        ):
            raise ReconciliationError(
                "Transaction action conflicts with its debit/credit direction"
            )
        if row["balance"] is None:
            raise ReconciliationError(
                "Missing running balance; reconciliation is incomplete"
            )
        running += credit - debit
        if abs(running - decimal_amount(row["balance"])) > Decimal("0.01"):
            raise ReconciliationError(
                f"Running balance mismatch at {row['external_id']}"
            )
        debits += debit
        credits += credit
    for actual, expected in (
        (debits, statement["debits"]),
        (credits, statement["credits"]),
        (running, statement["closing"]),
    ):
        if abs(actual - decimal_amount(expected)) > Decimal("0.01"):
            raise ReconciliationError(
                "Staged totals no longer match statement totals; re-import and review"
            )
