from __future__ import annotations

import copy
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp_invoices.match import Product
from mcp_invoices.parser import Invoice, Item, Order, _parse_table
from mcp_invoices.parser import money as invoice_money
from mcp_invoices.state import InvoiceState
from mcp_invoices.tools import _firefly_candidates
from mcp_invoices.tools import register as register_invoices
from mcp_statements.commit import commit_statement
from mcp_statements.parser import Result, Txn, parse_amount
from mcp_statements.reconcile import validate_statement
from mcp_statements.settings import StatementSettings
from mcp_statements.store import Store
from mcp_statements.tools import _from_csv
from unified_home_core.reconciliation import ReconciliationError, scan_payments

D = Decimal
DAY = date(2026, 12, 17)


def order():
    item = Item(
        "1", None, "Rice", "Rice", None, None, None, D("100"), D("0"), D("1"), D("100")
    )
    invoice = Invoice("INV1", "Seller", "ORDER1", DAY, [item], D("10"), D("110"))
    return Order("ORDER1", DAY, [invoice], "fixture.pdf")


class FakeFirefly:
    def __init__(self):
        self.groups = []
        self.created = 0
        self.account_writes = 0
        self.http = self

    async def list_accounts(self, account_type=None):
        accounts = [
            {
                "id": "1",
                "attributes": {
                    "name": "Example savings account",
                    "type": "asset",
                    "currency_code": "INR",
                },
            },
            {
                "id": "2",
                "attributes": {
                    "name": "Blinkit",
                    "type": "expense",
                    "currency_code": "INR",
                },
            },
        ]
        return [
            a
            for a in accounts
            if not account_type or a["attributes"]["type"] == account_type
        ]

    async def get_account(self, account_id):
        return {
            "id": account_id,
            "attributes": {
                "currency_code": "INR",
                "current_balance": "1000",
                "opening_balance": "1000",
            },
        }

    async def list_transactions(self, **kwargs):
        return self.groups if kwargs.get("page", 1) == 1 else []

    async def request(self, method, path, **kwargs):
        if method != "GET":
            self.account_writes += 1
            raise AssertionError("Unexpected account write during preflight")
        return {"data": self.groups}

    async def create_transaction(self, transaction):
        self.created += 1
        split = {
            "source_id": "1",
            "destination_id": "2",
            "destination_name": "Blinkit",
            **transaction,
            "transaction_journal_id": str(100 + self.created),
        }
        group = {"id": str(self.created), "attributes": {"transactions": [split]}}
        self.groups.append(group)
        return group

    async def create_withdrawal(self, **kwargs):
        transaction = {
            **kwargs,
            "source_id": kwargs["source_account_id"],
            "type": "withdrawal",
        }
        return await self.create_transaction(transaction)

    def payment(self, **overrides):
        split = {
            "type": "withdrawal",
            "source_id": "1",
            "destination_id": "2",
            "destination_name": "Blinkit",
            "description": "Blinkit",
            "amount": "110",
            "date": DAY.isoformat(),
            "currency_code": "INR",
            "external_id": "bank-ref",
            "transaction_journal_id": str(100 + len(self.groups)),
            **overrides,
        }
        self.groups.append(
            {"id": str(10 + len(self.groups)), "attributes": {"transactions": [split]}}
        )


class ReconciliationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.store = Store(
            StatementSettings(data_dir=str(root / "statements"), _env_file=None)
        )
        self.addCleanup(self.store.conn.close)
        self.state = InvoiceState(root / "invoices")
        self.addCleanup(self.state.conn.close)
        self.firefly = FakeFirefly()
        self.grocy = AsyncMock()
        self.mcp = FastMCP("reconciliation tests")
        register_invoices(self.mcp, self.state, self.grocy, self.firefly)
        self.source = root / "fixture.pdf"
        self.source.touch()

    def stage(self, count=1, reconciled=True):
        total = D("110") * count
        self.store.save_statement(
            {
                "id": "statement1",
                "source": "fixture.csv",
                "account": "Example savings account",
                "account_number": None,
                "period_start": DAY.isoformat(),
                "period_end": DAY.isoformat(),
                "opening": "1000",
                "closing": str(D("1000") - total),
                "credits": "0",
                "debits": str(total),
                "reconciled": int(reconciled),
            }
        )
        self.store.upsert_rows(
            "statement1",
            None,
            [
                {
                    "seq": n + 1,
                    "date": DAY.isoformat(),
                    "value_date": None,
                    "particulars": "UPI BLINKIT",
                    "tran_type": "UPI",
                    "tran_id": f"bank-ref{n}" if count > 1 else "bank-ref",
                    "withdrawal": "110",
                    "deposit": "0",
                    "balance": str(D("1000") - D("110") * (n + 1)),
                    "merchant": "Blinkit",
                    "merchant_kind": "brand",
                    "action": "withdrawal",
                    "status": "proposed",
                    "category": "Groceries",
                    "counterparty": None,
                }
                for n in range(count)
            ],
        )

    async def invoice(self, invoice=None, confirm=True):
        with (
            patch("mcp_invoices.tools.parse", return_value=invoice or order()),
            patch(
                "mcp_invoices.tools._catalogue",
                new=AsyncMock(
                    return_value=[Product(1, "Rice", "piece", "Shelf", "Food")]
                ),
            ),
        ):
            result = await self.mcp.call_tool(
                "invoice_post", {"path": str(self.source), "confirm": confirm}
            )
            return result.structured_content["result"]

    def assert_no_writes(self):
        self.assertEqual(self.firefly.created, 0)
        self.assertEqual(self.firefly.account_writes, 0)
        self.grocy.add_stock.assert_not_awaited()

    async def test_bank_then_invoice_one_payment(self):
        self.stage()
        report = await commit_statement(
            self.store, self.firefly, "statement1", confirm=True
        )
        self.assertEqual(report["posted"], 1)
        text = await self.invoice()
        self.assertIn("matched existing transaction", text)
        self.assertEqual(self.firefly.created, 1)
        self.grocy.add_stock.assert_awaited_once()
        self.assertIn("already posted", await self.invoice())
        self.assertEqual(self.firefly.created, 1)

    async def test_invoice_then_bank_one_payment(self):
        self.assertIn("created transaction", await self.invoice())
        self.stage()
        report = await commit_statement(
            self.store, self.firefly, "statement1", confirm=True
        )
        self.assertEqual((report["posted"], report["adopted"]), (0, 1))
        self.assertEqual(self.firefly.created, 1)
        self.assertTrue(self.store.row("bank-ref")["adopted"])

    async def test_unreconciled_statement_blocks_before_any_api_or_write(self):
        self.stage(reconciled=False)
        self.firefly.list_accounts = AsyncMock(
            side_effect=AssertionError("No API needed")
        )
        with self.assertRaisesRegex(ReconciliationError, "not reconciled"):
            await commit_statement(self.store, self.firefly, "statement1", confirm=True)
        self.assert_no_writes()

    async def test_tampered_balance_totals_and_direction_block(self):
        self.stage()
        for fields in (
            {"balance": "889"},
            {"withdrawal": "109"},
            {"deposit": "5"},
            {"action": "deposit"},
            {"balance": None},
            {"status": "needs_review"},
            {"action": "skip", "status": "skipped"},
            {"withdrawal": "NaN"},
        ):
            with self.subTest(fields=fields):
                row = dict(self.store.row("bank-ref"))
                row.update(fields)
                with self.assertRaises(ReconciliationError):
                    validate_statement(self.store.statement("statement1"), [row])
        self.assert_no_writes()

    async def test_invoice_bad_totals_identity_and_duplicate_invoice_block(self):
        for mode in ("total", "id", "date", "mixed", "duplicate", "negative", "nan"):
            invoice = order()
            if mode == "total":
                invoice.invoices[0].total = D("111")
            if mode == "id":
                invoice.order_id = ""
            if mode == "date":
                invoice.date = None
            if mode == "mixed":
                invoice.invoices[0].order_id = "other"
            if mode == "duplicate":
                invoice.invoices.append(copy.deepcopy(invoice.invoices[0]))
            if mode == "negative":
                invoice.invoices[0].fees = D("-10")
            if mode == "nan":
                invoice.invoices[0].total = D("NaN")
            with self.subTest(mode=mode), self.assertRaises(ToolError):
                await self.invoice(invoice)
        self.assert_no_writes()

    async def test_unrelated_payments_do_not_match_invoice(self):
        for field in (
            {"source_id": "other"},
            {"currency_code": "USD"},
            {"type": "deposit"},
            {"amount": "110.50"},
            {"date": "2026-11-01"},
            {"destination_name": "Amazon", "description": "Amazon"},
        ):
            self.firefly.groups = []
            self.firefly.payment(**field)
            with self.subTest(field=field):
                self.assertEqual(
                    await _firefly_candidates(
                        self.firefly, order(), self.state.config()
                    ),
                    [],
                )
        self.assert_no_writes()

    async def test_ambiguous_invoice_match_blocks_before_stock(self):
        self.firefly.payment()
        self.firefly.payment(external_id="bank-other")
        with self.assertRaisesRegex(Exception, "Multiple matching payments"):
            await self.invoice()
        self.assert_no_writes()

    async def test_conflicting_exact_order_reference_blocks(self):
        self.firefly.payment(external_id="blinkit:ORDER1", amount="111")
        with self.assertRaisesRegex(Exception, "reference conflicts"):
            await self.invoice()
        self.assert_no_writes()

    async def test_one_invoice_payment_cannot_cover_two_bank_rows(self):
        self.stage(count=2)
        self.firefly.payment(external_id="blinkit:ORDER1", tags=["blinkit-invoice"])
        with self.assertRaisesRegex(Exception, "already claimed"):
            await commit_statement(self.store, self.firefly, "statement1", confirm=True)
        self.assert_no_writes()

    async def test_limit_does_not_bypass_whole_statement_ambiguity(self):
        self.stage(count=2)
        self.firefly.payment(external_id="blinkit:ORDER1", tags=["blinkit-invoice"])
        with self.assertRaisesRegex(Exception, "already claimed"):
            await commit_statement(
                self.store, self.firefly, "statement1", confirm=True, limit=1
            )
        self.assert_no_writes()

    async def test_duplicate_bank_external_reference_is_rejected(self):
        self.stage()
        self.firefly.payment()
        self.firefly.payment()
        with self.assertRaisesRegex(ReconciliationError, "Multiple matching payments"):
            await commit_statement(self.store, self.firefly, "statement1", confirm=True)
        self.assert_no_writes()

    async def test_wrong_merchant_bank_row_cannot_adopt_invoice(self):
        self.stage()
        self.store.update("bank-ref", merchant="Amazon")
        self.firefly.payment(external_id="blinkit:ORDER1", tags=["blinkit-invoice"])
        preview = await commit_statement(
            self.store, self.firefly, "statement1", confirm=False
        )
        self.assertEqual((preview["adopt"], preview["would_post"]), (0, 1))
        self.assert_no_writes()

    async def test_existing_bank_reference_mismatch_blocks(self):
        self.stage()
        self.firefly.payment(amount="111")
        with self.assertRaisesRegex(ReconciliationError, "external_id.*conflicts"):
            await commit_statement(self.store, self.firefly, "statement1", confirm=True)
        self.assert_no_writes()

    async def test_split_group_requires_manual_reconciliation(self):
        self.firefly.payment()
        split = copy.deepcopy(self.firefly.groups[0]["attributes"]["transactions"][0])
        split["transaction_journal_id"] = "extra"
        split["amount"] = "1"
        self.firefly.groups[0]["attributes"]["transactions"].append(split)
        with self.assertRaisesRegex(Exception, "split transaction"):
            await self.invoice()
        self.assert_no_writes()

    async def test_previews_write_nothing(self):
        self.stage()
        self.assertTrue(
            (
                await commit_statement(
                    self.store, self.firefly, "statement1", confirm=False
                )
            )["dry_run"]
        )
        self.assertIn("dry run", await self.invoice(confirm=False))
        self.assert_no_writes()

    async def test_stock_failure_blocks_unsafe_retry(self):
        self.grocy.add_stock.side_effect = RuntimeError("response lost")
        with self.assertRaisesRegex(Exception, "response lost"):
            await self.invoice()
        self.assertIn("uncertain prior attempt", await self.invoice())
        self.grocy.add_stock.assert_awaited_once()

    async def test_another_invoice_cannot_claim_posted_bank_payment(self):
        self.firefly.payment()
        await self.invoice()
        other = order()
        other.order_id = other.invoices[0].order_id = "ORDER2"
        self.assertIn("already linked", await self.invoice(other))
        self.grocy.add_stock.assert_awaited_once()

    async def test_scan_limit_is_an_error_not_partial_success(self):
        for n in range(100):
            self.firefly.payment(external_id=f"ref{n}")
        with self.assertRaisesRegex(ReconciliationError, "incomplete"):
            await scan_payments(
                self.firefly, DAY.isoformat(), DAY.isoformat(), max_pages=1
            )

    async def test_source_currency_mismatch_blocks_statement(self):
        self.stage()
        self.firefly.get_account = AsyncMock(
            return_value={"attributes": {"currency_code": "USD"}}
        )
        with self.assertRaisesRegex(Exception, "currency"):
            await commit_statement(self.store, self.firefly, "statement1", confirm=True)
        self.assert_no_writes()

    async def test_existing_history_prevents_opening_balance_write(self):
        from mcp_statements.commit import _maybe_opening_balance

        self.stage()
        self.firefly.get_account = AsyncMock(
            return_value={
                "attributes": {"current_balance": "0", "opening_balance": "0"}
            }
        )
        self.firefly.payment(external_id=None)
        result = await _maybe_opening_balance(
            self.firefly, "1", self.store.statement("statement1"), {}
        )
        self.assertIsNone(result)
        self.assert_no_writes()

    async def test_changed_invoice_total_under_same_order_is_flagged(self):
        await self.invoice()
        changed = order()
        changed.invoices[0].fees = D("11")
        changed.invoices[0].total = D("111")
        self.assertIn("different total", await self.invoice(changed))
        self.assertEqual(self.firefly.created, 1)
        self.grocy.add_stock.assert_awaited_once()


class ParserReconciliationTests(unittest.TestCase):
    def test_pdf_missing_balance_or_warning_is_not_reconciled(self):
        first = Txn(DAY, None, "row1", "UPI", "1", D("100"), D("0"), None)
        last = Txn(DAY, None, "row2", "UPI", "2", D("100"), D("0"), D("800"))
        parsed = Result(opening=D("1000"), txns=[first, last])
        self.assertFalse(parsed.reconciliation()["reconciled"])
        first.balance = D("900")
        self.assertTrue(parsed.reconciliation()["reconciled"])
        parsed.warnings.append("unparsed date")
        self.assertFalse(parsed.reconciliation()["reconciled"])

    def test_bad_pdf_amount_is_not_silently_zero(self):
        for value in ("NaN", "Infinity", "bad 100"):
            with self.assertRaises(ValueError):
                parse_amount(value)

    def test_bad_invoice_amount_is_not_silently_zero(self):
        for value in ("NaN", "Infinity", "bad 100"):
            with self.assertRaises(ReconciliationError):
                invoice_money(value)

    def test_invoice_missing_total_is_rejected(self):
        with self.assertRaisesRegex(ReconciliationError, "printed total"):
            _parse_table(
                [["Sr", "Item Description", "Qty", "Total"], ["1", "Rice", "1", "100"]]
            )

    def test_csv_chain_break_is_not_reconciled(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bank.csv"
            path.write_text(
                "date,particulars,withdrawal,deposit,balance\n"
                "2026-12-17,Blinkit,100,0,900\n"
                "2026-12-18,Blinkit,100,0,850\n",
                encoding="utf-8",
            )
            _, verdict, _ = _from_csv(path)
            self.assertFalse(verdict["reconciled"])
