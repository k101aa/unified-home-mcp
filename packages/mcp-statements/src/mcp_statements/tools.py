from __future__ import annotations

import asyncio
import csv as csv_module
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastmcp import FastMCP
from mcp_firefly.client import FireflyClient

from .classify import classify
from .commit import commit_statement
from .parser import PasswordError, parse_pdf
from .store import Store, money
from .reconcile import validate_statement


def _f(value: Any) -> str:
    try:
        return f"{Decimal(str(value)):,.2f}"
    except Exception:  # noqa: BLE001
        return str(value)


def _row(seq: int, entry: dict, cls: dict) -> dict:
    return {
        "seq": seq,
        "date": entry["date"].isoformat() if isinstance(entry["date"], date) else entry["date"],
        "value_date": (
            entry["value_date"].isoformat()
            if isinstance(entry.get("value_date"), date)
            else entry.get("value_date")
        ),
        "particulars": entry["particulars"],
        "tran_type": entry.get("tran_type") or None,
        "tran_id": entry.get("tran_id") or None,
        "withdrawal": str(entry["withdrawal"]),
        "deposit": str(entry["deposit"]),
        "balance": str(entry["balance"]) if entry.get("balance") is not None else None,
        **cls,
    }


def _from_pdf(path: Path, password: str | None) -> tuple[list[dict], dict, str | None]:
    result = parse_pdf(path, password)
    return (
        [
            {
                "date": t.date,
                "value_date": t.value_date,
                "particulars": t.particulars,
                "tran_type": t.tran_type,
                "tran_id": t.tran_id,
                "withdrawal": t.withdrawal,
                "deposit": t.deposit,
                "balance": t.balance,
            }
            for t in result.txns
        ],
        result.reconciliation(),
        "; ".join(result.warnings) or None,
    )


def _from_csv(path: Path) -> tuple[list[dict], dict, str]:
    entries: list[dict] = []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for record in csv_module.DictReader(handle):
            balance_text = record.get("balance") or ""
            entries.append(
                {
                    "date": date.fromisoformat(record["date"]),
                    "value_date": (
                        date.fromisoformat(record["value_date"])
                        if record.get("value_date")
                        else None
                    ),
                    "particulars": record["particulars"],
                    "tran_type": record.get("tran_type"),
                    "tran_id": record.get("tran_id"),
                    "withdrawal": money(record.get("withdrawal")),
                    "deposit": money(record.get("deposit")),
                    "balance": money(balance_text) if balance_text else None,
                }
            )

    if not entries:
        raise ValueError("no rows in the CSV")

    first = entries[0]
    opening = None
    if first["balance"] is not None:
        opening = first["balance"] + first["withdrawal"] - first["deposit"]

    breaks = 0
    running = opening
    for entry in entries:
        if running is None or entry["balance"] is None:
            running = entry["balance"] if entry["balance"] is not None else running
            continue
        expected = running - entry["withdrawal"] + entry["deposit"]
        if abs(expected - entry["balance"]) > Decimal("0.01"):
            breaks += 1
        running = entry["balance"]

    credits = sum((e["deposit"] for e in entries), Decimal("0"))
    debits = sum((e["withdrawal"] for e in entries), Decimal("0"))
    closing = entries[-1]["balance"]
    expected_closing = opening + credits - debits if opening is not None else None
    arithmetic_ok = (
        expected_closing is not None
        and closing is not None
        and abs(expected_closing - closing) <= Decimal("0.01")
    )
    return (
        entries,
        {
            "rows": len(entries),
            "opening": str(opening) if opening is not None else None,
            "credits": f"{credits:.2f}",
            "debits": f"{debits:.2f}",
            "closing": f"{closing:.2f}" if closing is not None else None,
            "expected": f"{expected_closing:.2f}" if expected_closing is not None else None,
            "arithmetic_ok": arithmetic_ok,
            "chain_breaks": breaks,
            "reconciled": arithmetic_ok and breaks == 0
            and all(e["balance"] is not None for e in entries),
            "period": f"{entries[0]['date']}..{entries[-1]['date']}",
        },
        "csv (opening derived from the first row, so arithmetic is self-consistent)",
    )


async def _resolve_account(firefly: FireflyClient, account: str) -> str:
    rows = await firefly.list_accounts(account_type="asset")
    for row in rows:
        attrs = row["attributes"]
        if account in (attrs["name"], str(row["id"])):
            return attrs["name"]
    for row in rows:
        if row["attributes"]["name"].lower() == account.lower():
            return row["attributes"]["name"]
    known = ", ".join(sorted(r["attributes"]["name"] for r in rows))
    raise ValueError(f"no asset account {account!r}; known: {known}")


def register(mcp: FastMCP, store: Store, firefly: FireflyClient) -> None:
    """Register the statement import workflow."""

    @mcp.tool()
    async def statement_import(path: str, account: str) -> str:
        """Parse a bank statement and stage it for import.

        ``path`` is a PDF (Federal Bank layout) or an already-parsed CSV with
        the columns date, value_date, particulars, tran_type, tran_id,
        withdrawal, deposit, balance.

        ``account`` is the Firefly asset account the statement belongs to, by
        name or id. It is validated now so a typo fails here rather than after
        review.

        Nothing is posted. The reply carries the reconciliation verdict and
        every row that needs a decision.
        """
        source = Path(path).expanduser()
        if not source.exists():
            return f"no such file: {source}"

        try:
            account_name = await _resolve_account(firefly, account)
        except ValueError as exc:
            return str(exc)

        try:
            if source.suffix.lower() == ".pdf":
                entries, verdict, note = await asyncio.to_thread(
                    _from_pdf, source, store.settings.password()
                )
            elif source.suffix.lower() == ".csv":
                entries, verdict, note = _from_csv(source)
            else:
                return f"unsupported file type {source.suffix!r}; pass a .pdf or .csv"
        except PasswordError as exc:
            return (
                f"{exc}. Point STATEMENTS_PDF_PASSWORD_FILE at a file holding the "
                "password; it is deliberately not a tool argument."
            )
        except Exception as exc:  # noqa: BLE001
            return f"parse failed: {type(exc).__name__}: {exc}"

        if not entries:
            return "parsed no rows; refusing to stage an empty statement"

        start, end = verdict["period"].split("..")
        statement_id = f"{account_name}:{start}:{end}"

        mcc_map = store.mcc_map()
        config = store.rules()

        rows = []
        for seq, entry in enumerate(entries, start=1):
            cls = classify(
                entry["particulars"],
                entry["withdrawal"],
                entry["deposit"],
                mcc_map=mcc_map,
                config=config,
            )
            rows.append(_row(seq, entry, cls))

        store.save_statement(
            {
                "id": statement_id,
                "source": str(source),
                "account": account_name,
                "account_number": None,
                "period_start": start,
                "period_end": end,
                "opening": verdict["opening"],
                "closing": verdict["closing"],
                "credits": verdict["credits"],
                "debits": verdict["debits"],
                "reconciled": 1 if verdict["reconciled"] else 0,
            }
        )
        counts = store.upsert_rows(statement_id, None, rows)

        review = store.review(statement_id, limit=50)
        lines = [
            f"staged {statement_id}",
            f"  account      {account_name}",
            f"  period       {start} .. {end}",
            f"  rows         {verdict['rows']}",
            f"  credits      {verdict['credits']}",
            f"  debits       {verdict['debits']}",
            f"  opening      {verdict['opening']}  ->  closing {verdict['closing']}",
            f"  reconciled   {'yes' if verdict['reconciled'] else 'NO'} "
            f"(arithmetic {'ok' if verdict['arithmetic_ok'] else 'off'}, "
            f"{verdict['chain_breaks']} chain break(s))",
        ]
        if note:
            lines.append(f"  note         {note}")
        lines.append(
            f"  staged       {counts['inserted']} new, {counts['updated']} updated, "
            f"{counts['kept']} already decided"
        )
        if review:
            lines.append("")
            lines.append(f"{len(review)} row(s) need a decision:")
            for row in review:
                amount = money(row["withdrawal"]) or money(row["deposit"])
                side = "DR" if money(row["withdrawal"]) else "CR"
                lines.append(
                    f"  {row['external_id']:<14} {row['date']} {side} {amount:>10,.2f}  "
                    f"{row['merchant'] or '-'}  [{row['action']}]"
                )
            lines.append("")
            lines.append("Resolve with statement_resolve, then statement_commit.")
        else:
            lines.append("")
            lines.append("Nothing needs review. Call statement_commit to post.")
        return "\n".join(lines)

    @mcp.tool()
    async def statement_review(statement_id: str | None = None, limit: int = 25) -> str:
        """List staged rows that still need a decision, with their narration."""
        rows = store.review(statement_id, limit=limit)
        if not rows:
            return "nothing needs review"

        lines = [f"{len(rows)} row(s) need a decision", ""]
        for row in rows:
            amount = money(row["withdrawal"]) or money(row["deposit"])
            side = "DR" if money(row["withdrawal"]) else "CR"
            lines.append(f"{row['external_id']}  {row['date']}  {side} {amount:,.2f}")
            lines.append(f"  {row['particulars'][:110]}")
            lines.append(
                f"  proposed: action={row['action']} merchant={row['merchant'] or '-'} "
                f"category={row['category'] or '-'} counterparty={row['counterparty'] or '-'}"
            )
            if row["note"]:
                lines.append(f"  why: {row['note']}")
            lines.append("")
        return "\n".join(lines)

    @mcp.tool()
    async def statement_resolve(
        external_id: str,
        action: str | None = None,
        merchant: str | None = None,
        merchant_kind: str | None = None,
        category: str | None = None,
        counterparty: str | None = None,
        note: str | None = None,
        skip: bool = False,
    ) -> str:
        """Record one decision about a staged row.

        ``action`` is withdrawal, deposit, transfer or skip. A transfer needs a
        ``counterparty`` account name. ``merchant_kind`` is brand, person or
        unknown, and decides whether the row gets its own expense account.

        Amounts and dates are not editable: they came from the bank and already
        reconciled.
        """
        row = store.row(external_id)
        if row is None:
            return f"no staged row with external_id={external_id}"

        fields: dict[str, Any] = {}
        for name, value in (
            ("action", action),
            ("merchant", merchant),
            ("merchant_kind", merchant_kind),
            ("category", category),
            ("counterparty", counterparty),
            ("note", note),
        ):
            if value is not None:
                fields[name] = value

        fields["status"] = "skipped" if skip else "resolved"
        fields["rule_source"] = "manual"
        after = store.update(external_id, **fields)

        return (
            f"{external_id}: status={after['status']} action={after['action']} "
            f"merchant={after['merchant'] or '-'} category={after['category'] or '-'} "
            f"counterparty={after['counterparty'] or '-'}"
        )

    @mcp.tool()
    async def statement_commit(
        statement_id: str | None = None,
        confirm: bool = False,
        limit: int | None = None,
    ) -> str:
        """Post staged rows to Firefly III.

        Dry unless ``confirm=True``. Before posting, the statement period is
        read back from Firefly and any transaction already carrying the same
        external_id is adopted instead of duplicated. The opening balance is
        applied only when the account is still untouched.
        """
        statements = (
            [store.statement(statement_id)] if statement_id else store.statements()
        )
        statements = [s for s in statements if s is not None]
        if not statements:
            return "no statements staged"

        blocks: list[str] = []
        for statement in statements:
            pending = [
                r
                for r in store.rows(statement["id"])
                if r["status"] in {"proposed", "resolved"} and r["action"] != "skip"
            ]
            if not pending:
                continue
            try:
                report = await commit_statement(
                    store, firefly, statement["id"], confirm=confirm, limit=limit
                )
            except Exception as exc:  # noqa: BLE001
                blocks.append(f"{statement['id']}: FAILED {type(exc).__name__}: {exc}")
                continue

            if report.get("dry_run"):
                blocks.append(
                    "would post "
                    f"{report['would_post']} row(s) to {report['account']} "
                    f"({report['account_id']}); {report['adopt']} already covered "
                    f"({report['invoiced']} by an invoice import); "
                    f"current balance {report['current_balance']}; "
                    f"opening on the statement {report['opening_balance']}"
                )
            else:
                blocks.append(
                    f"posted {report['posted']} to {report['account']} "
                    f"({report['account_id']}), adopted {report['adopted']}, "
                    f"failed {report['failed']}; balance now {report['balance_now']}"
                    + (
                        f"; opening balance set for {report['opening_balance_applied']}"
                        if report["opening_balance_applied"]
                        else ""
                    )
                )
                for failure in report["failures"][:10]:
                    blocks.append(f"  {failure}")

        if not blocks:
            return "nothing pending across staged statements"
        if not confirm:
            blocks.append("")
            blocks.append("dry run: nothing written. Re-run with confirm=true.")
        return "\n".join(blocks)

    @mcp.tool()
    async def statement_rollback(statement_id: str, confirm: bool = False) -> str:
        """Remove a statement's imported transactions from Firefly.

        Rows that were adopted from a pre-existing Firefly transaction are left
        alone: they were not created by this import.
        """
        if not confirm:
            committed = [
                r for r in store.rows(statement_id) if r["status"] == "committed"
            ]
            own = [r for r in committed if not r["adopted"]]
            return (
                f"would remove {len(own)} transaction(s) for {statement_id} "
                f"({len(committed) - len(own)} adopted rows left alone). "
                "Re-run with confirm=true."
            )

        removed = kept = failed = 0
        for row in store.rows(statement_id):
            if row["status"] != "committed":
                continue
            if row["adopted"] or not row["firefly_id"]:
                store.clear_committed(row["external_id"])
                kept += 1
                continue
            try:
                await firefly.delete_transaction(row["firefly_id"])
            except Exception:  # noqa: BLE001
                failed += 1
                continue
            store.clear_committed(row["external_id"])
            removed += 1
        return (
            f"removed {removed}, left {kept} adopted row(s) in place, failed {failed}"
        )

    @mcp.tool()
    async def statement_status(statement_id: str | None = None) -> str:
        """Show what is staged, what is committed, and how the account looks.

        Reads the live balance from Firefly so a drifted account is visible
        rather than assumed.
        """
        statements = (
            [store.statement(statement_id)] if statement_id else store.statements()
        )
        statements = [s for s in statements if s is not None]
        if not statements:
            return "no statements staged"

        blocks: list[str] = []
        for statement in statements:
            summary = store.summary(statement["id"])
            try:
                validate_statement(statement, store.rows(statement["id"]))
                readiness = "reconciled; ready for payment matching"
            except ValueError as exc:
                readiness = f"BLOCKED: {exc}"
            blocks.append(
                f"{statement['id']}\n"
                f"  rows        {summary['rows']}\n"
                f"  debits      {_f(summary['debits'])}\n"
                f"  credits     {_f(summary['credits'])}\n"
                f"  opening     {statement['opening']}  closing {statement['closing']}\n"
                f"  reconciled  {'yes' if statement['reconciled'] else 'NO'}\n"
                f"  readiness   {readiness}\n"
                f"  status      " + "  ".join(
                    f"{k}={v}" for k, v in sorted(summary["statuses"].items())
                )
            )
            if summary["spend"]:
                blocks.append("  spend       " + ", ".join(
                    f"{k} {_f(v)}" for k, v in sorted(
                        summary["spend"].items(), key=lambda kv: -kv[1]
                    )[:5]
                ))
            if summary["transfers"]:
                blocks.append("  transfers   " + ", ".join(
                    f"{k} {_f(v)}" for k, v in summary["transfers"].items()
                ))
            try:
                accounts = await firefly.list_accounts(account_type="asset")
                match = next(
                    (a for a in accounts if a["attributes"]["name"] == statement["account"]),
                    None,
                )
                if match:
                    attrs = match["attributes"]
                    blocks.append(
                        f"  firefly     {statement['account']} balance "
                        f"{attrs.get('current_balance')} (opening {attrs.get('opening_balance')})"
                    )
            except Exception as exc:  # noqa: BLE001
                blocks.append(f"  firefly     unreachable: {type(exc).__name__}")
            blocks.append("")
        return "\n".join(blocks).rstrip()

    @mcp.tool()
    async def statement_rules(
        action: str = "list",
        match: str | None = None,
        name: str | None = None,
        category: str | None = None,
        counterparty: str | None = None,
        code: str | None = None,
        rule_action: str | None = None,
    ) -> str:
        """Inspect and extend the classification tables.

        ``action`` is list, add_merchant, add_rule or add_mcc.

        add_merchant: match + name (a narration fragment and the merchant name).
        add_rule:     match + rule_action (withdrawal/deposit/transfer) + category,
                      merchant and counterparty as needed.
        add_mcc:      code + category.

        Rules are stored in the data directory and survive a re-import, so a
        decision made once is not asked for again next month.
        """
        config = store.rules()
        mcc_map = store.mcc_map()

        if action == "list":
            lines = [f"rules file  {store.settings.root / 'rules.json'}"]
            lines.append(f"merchants   {len(config.get('merchants', []))}")
            for entry in config.get("merchants", []):
                lines.append(f"  {entry['match']:<28} -> {entry['name']}")
            lines.append(f"rules       {len(config.get('rules', []))}")
            for rule in config.get("rules", []):
                lines.append(
                    f"  {rule['id']:<16} match={rule['match']!r:<28} "
                    f"action={rule.get('action', '-'):<10} "
                    f"counterparty={rule.get('counterparty', '-')}"
                )
            lines.append(f"mcc codes   {len(mcc_map.get('categories', {}))}")
            return "\n".join(lines)

        if action == "add_merchant":
            if not match or not name:
                return "add_merchant needs match and name"
            config.setdefault("merchants", []).insert(0, {"match": match, "name": name})
            store.save_rules(config)
            return f"merchant rule added: {match!r} -> {name}"

        if action == "add_rule":
            if not match or not rule_action:
                return "add_rule needs match and rule_action (withdrawal/deposit/transfer)"
            rule: dict[str, Any] = {
                "id": f"manual-{len(config.get('rules', [])) + 1}",
                "match": match,
                "action": rule_action,
                "merchant": name or "",
                "category": category or "",
                "counterparty": counterparty or None,
            }
            config.setdefault("rules", []).insert(0, rule)
            store.save_rules(config)
            return f"rule added: {match!r} -> {rule['action']} {rule['merchant'] or ''}".strip()

        if action == "add_mcc":
            if not code or not category:
                return "add_mcc needs code and category"
            mcc_map.setdefault("categories", {})[code] = category
            (store.settings.root / "mcc_map.json").write_text(
                json.dumps(mcc_map, indent=2) + "\n", encoding="utf-8"
            )
            return f"mcc {code} -> {category}"

        return f"unknown action {action!r}; use list, add_merchant, add_rule or add_mcc"
