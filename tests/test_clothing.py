from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
from fastmcp import FastMCP
from mcp_wardrowbe.client import WardrowbeClient, WardrowbeSettings
from unified_home_mcp.clothing import ClothingLedger, register_clothing


def group(kind="withdrawal", currency="INR", splits=1):
    return {
        "id": "42",
        "attributes": {
            "transactions": [
                {
                    "type": kind,
                    "transaction_journal_id": str(101 + n),
                    "amount": "2990.00",
                    "date": "2026-12-17T12:00:00+05:30",
                    "currency_code": currency,
                    "destination_name": "Uniqlo",
                }
                for n in range(splits)
            ]
        },
    }


class ClothingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.image = Path(self.temp.name) / "shirt.png"
        self.image.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
        self.wardrobe = SimpleNamespace(
            http=SimpleNamespace(base_url="http://wardrobe"),
            settings=SimpleNamespace(
                wardrowbe_currency="INR", wardrowbe_email="dev@example.com"
            ),
            get_me=AsyncMock(return_value={"id": "user1"}),
            create_item=AsyncMock(return_value={"id": "item1"}),
            update_item=AsyncMock(return_value={"id": "item1"}),
        )
        self.firefly = SimpleNamespace(
            http=SimpleNamespace(base_url="http://firefly/api"),
            get_transaction=AsyncMock(return_value=group()),
            create_withdrawal=AsyncMock(return_value=group()),
        )
        self.ledger = ClothingLedger(Path(self.temp.name) / "ledger.db")
        self.mcp = FastMCP("test clothing")
        register_clothing(self.mcp, self.wardrobe, self.firefly, self.ledger)
        self.args = {
            "purchase_key": "receipt1",
            "image_path": str(self.image),
            "name": "Navy shirt",
            "firefly_account_id": "3",
            "amount": "2990",
            "purchase_date": "2026-12-17",
            "currency_code": "INR",
            "merchant": "Uniqlo",
        }

    async def call(self, args=None):
        result = await self.mcp.call_tool("log_clothing_purchase", args or self.args)
        return result.structured_content

    async def test_default_preview_no_remote_writes_or_ledger(self):
        result = await self.call()
        self.assertEqual(result["status"], "preview")
        self.firefly.create_withdrawal.assert_not_awaited()
        self.wardrobe.create_item.assert_not_awaited()
        self.wardrobe.get_me.assert_not_awaited()
        self.assertFalse(self.ledger.path.exists())

    async def test_new_purchase_upload_patch_and_repeat(self):
        args = dict(self.args, dry_run=False)
        self.assertEqual((await self.call(args))["status"], "complete")
        self.assertEqual((await self.call(args))["status"], "already_complete")
        self.firefly.create_withdrawal.assert_awaited_once()
        self.wardrobe.create_item.assert_awaited_once()
        self.wardrobe.update_item.assert_awaited_once_with(
            "item1", purchase_price="2990", purchase_date="2026-12-17"
        )
        self.assertIn(
            "[uhm:firefly:42:101]", self.wardrobe.create_item.call_args.kwargs["notes"]
        )

    def imported(self, **extra):
        return dict(
            purchase_key="import1",
            image_path=str(self.image),
            name="Navy shirt",
            firefly_transaction_id="42",
            dry_run=False,
            **extra,
        )

    async def test_import_never_reposts_money(self):
        result = await self.call(self.imported())
        self.assertEqual(result["status"], "complete")
        self.firefly.create_withdrawal.assert_not_awaited()
        self.wardrobe.update_item.assert_awaited_once_with(
            "item1", purchase_price="2990.00", purchase_date="2026-12-17"
        )

    async def test_import_duplicate_with_other_key_blocked(self):
        await self.call(self.imported())
        args = self.imported()
        args["purchase_key"] = "other"
        with self.assertRaisesRegex(Exception, "already linked"):
            await self.call(args)
        self.wardrobe.create_item.assert_awaited_once()

    async def test_split_requires_explicit_selection(self):
        self.firefly.get_transaction.return_value = group(splits=2)
        with self.assertRaisesRegex(Exception, "Select one Firefly split"):
            await self.call(self.imported())
        self.assertEqual(
            (await self.call(self.imported(firefly_journal_id="102")))["status"],
            "complete",
        )

    async def test_deposit_currency_override_and_invalid_image_fail_before_writes(self):
        self.firefly.get_transaction.return_value = group(kind="deposit")
        with self.assertRaisesRegex(Exception, "withdrawal"):
            await self.call(self.imported())
        self.firefly.get_transaction.return_value = group(currency="USD")
        with self.assertRaisesRegex(Exception, "currency"):
            await self.call(self.imported())
        with self.assertRaisesRegex(Exception, "do not override"):
            await self.call(self.imported(amount="3"))
        self.image.write_text("not an image")
        with self.assertRaisesRegex(Exception, "PNG, JPEG, or WebP"):
            await self.call(dict(self.args, dry_run=False))
        self.firefly.create_withdrawal.assert_not_awaited()
        self.wardrobe.create_item.assert_not_awaited()

    async def test_metadata_failure_resumes_without_duplicate_create(self):
        self.wardrobe.update_item.side_effect = RuntimeError("temporary failure")
        args = dict(self.args, dry_run=False)
        result = await self.call(args)
        self.assertEqual(result["stage"], "metadata")
        # Simulate a process restart using the same durable ledger.
        self.mcp = FastMCP("restarted")
        register_clothing(
            self.mcp, self.wardrobe, self.firefly, ClothingLedger(self.ledger.path)
        )
        self.wardrobe.update_item.side_effect = None
        self.assertEqual((await self.call(args))["status"], "complete")
        self.firefly.create_withdrawal.assert_awaited_once()
        self.wardrobe.create_item.assert_awaited_once()

    async def test_uncertain_create_blocks_retry(self):
        self.wardrobe.create_item.side_effect = TimeoutError("response lost")
        args = dict(self.args, dry_run=False)
        self.assertEqual((await self.call(args))["stage"], "wardrobe_pending")
        self.assertEqual((await self.call(args))["status"], "needs_inspection")
        self.wardrobe.create_item.assert_awaited_once()
        self.firefly.create_withdrawal.assert_awaited_once()

    async def test_uncertain_firefly_create_blocks_retry(self):
        self.firefly.create_withdrawal.side_effect = TimeoutError("response lost")
        args = dict(self.args, dry_run=False)
        self.assertEqual((await self.call(args))["stage"], "firefly_pending")
        self.assertEqual((await self.call(args))["status"], "needs_inspection")
        self.firefly.create_withdrawal.assert_awaited_once()
        self.wardrobe.create_item.assert_not_awaited()

    async def test_key_reuse_with_different_arguments_rejected(self):
        await self.call(dict(self.args, dry_run=False))
        with self.assertRaisesRegex(Exception, "different arguments"):
            await self.call(dict(self.args, amount="4000", dry_run=False))

    async def test_import_changed_payment_blocks_metadata_resume(self):
        self.wardrobe.update_item.side_effect = RuntimeError("unavailable")
        self.assertEqual((await self.call(self.imported()))["stage"], "metadata")
        changed = group()
        changed["attributes"]["transactions"][0]["amount"] = "3990.00"
        self.firefly.get_transaction.return_value = changed
        with self.assertRaisesRegex(Exception, "payment changed"):
            await self.call(self.imported())
        self.wardrobe.create_item.assert_awaited_once()

    async def test_status_and_user_identity_scope(self):
        await self.call(dict(self.args, dry_run=False))
        status = await self.mcp.call_tool(
            "clothing_purchase_status", {"purchase_key": "receipt1"}
        )
        self.assertEqual(status.structured_content["stage"], "complete")
        self.wardrobe.get_me.return_value = {"id": "other-user"}
        status = await self.mcp.call_tool(
            "clothing_purchase_status", {"purchase_key": "receipt1"}
        )
        self.assertEqual(status.structured_content["status"], "not_found")

    async def test_compare_and_set_prevents_second_create_claim(self):
        self.ledger.start("key", "payload", None, "plan")
        self.ledger.move("key", "ready", "firefly_pending")
        with self.assertRaisesRegex(ValueError, "already in progress"):
            self.ledger.move("key", "ready", "firefly_pending")


class UploadTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_http_multipart_and_patch(self):
        seen = []

        def handle(request):
            seen.append(request)
            return httpx.Response(
                201 if request.method == "POST" else 200, json={"id": "item1"}
            )

        client = WardrowbeClient(
            WardrowbeSettings(
                wardrowbe_base_url="http://wardrobe",
                wardrowbe_token="fixture",
                _env_file=None,
            )
        )
        client.http._client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        try:
            await client.create_item(
                "shirt.png", b"image bytes", "image/png", name="Shirt", skip_ai=True
            )
            await client.update_item(
                "item1", purchase_price="2990.00", purchase_date="2026-12-17"
            )
        finally:
            await client.aclose()
        self.assertIn("multipart/form-data", seen[0].headers["content-type"])
        self.assertIn(b'filename="shirt.png"', seen[0].content)
        self.assertIn(b"image bytes", seen[0].content)
        self.assertIn(b"true", seen[0].content)
        self.assertEqual(seen[1].method, "PATCH")
        self.assertIn(b'"purchase_price":"2990.00"', seen[1].content)
