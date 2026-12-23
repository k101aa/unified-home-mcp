from __future__ import annotations

import unittest
from decimal import Decimal
from typing import Any

from unified_home_core.errors import ServiceHTTPError

from mcp_wardrowbe.client import WardrowbeClient, WardrowbeSettings
from mcp_wardrowbe.report import (
    build_cost_rows,
    cost_per_wear,
    never_worn_value,
    parse_price,
    reconcile_spend,
)


class PriceParsingTests(unittest.TestCase):
    def test_plain_and_formatted_values(self) -> None:
        self.assertEqual(parse_price("2990.00"), Decimal("2990.00"))
        self.assertEqual(parse_price("INR 2,990.00"), Decimal("2990.00"))
        self.assertEqual(parse_price("1,299"), Decimal("1299"))
        self.assertEqual(parse_price("2990,50"), Decimal("2990.50"))
        self.assertEqual(parse_price(1200), Decimal("1200"))

    def test_missing_and_invalid_values(self) -> None:
        self.assertIsNone(parse_price(None))
        self.assertIsNone(parse_price(""))
        self.assertIsNone(parse_price("free"))
        self.assertIsNone(parse_price("-100"))


class CostPerWearTests(unittest.TestCase):
    def test_rounding_and_zero_wears(self) -> None:
        self.assertEqual(cost_per_wear("2990.00", 3), Decimal("996.67"))
        self.assertEqual(cost_per_wear(1000, 4), Decimal("250.00"))
        self.assertIsNone(cost_per_wear(1000, 0))
        self.assertIsNone(cost_per_wear(None, 3))

    def test_rows_sort_worn_by_cost_then_never_worn_by_price(self) -> None:
        items = [
            {"id": "a", "name": "Shirt", "type": "top", "purchase_price": "1000", "wear_count": 10},
            {"id": "b", "name": "Coat", "type": "outerwear", "purchase_price": "5000", "wear_count": 2},
            {"id": "c", "name": "Blazer", "type": "top", "purchase_price": "12000", "wear_count": 0},
            {"id": "d", "name": "Socks", "type": "accessory", "purchase_price": "", "wear_count": 5},
            {"id": "e", "name": "Scarf", "type": "accessory", "purchase_price": "500", "wear_count": 0},
        ]
        rows = build_cost_rows(items)
        self.assertEqual([row.item_id for row in rows], ["b", "a", "c", "e"])
        self.assertEqual(rows[0].cost, Decimal("2500.00"))
        self.assertEqual(never_worn_value(rows), Decimal("12500"))

        priced = build_cost_rows(items, min_price=Decimal("1000"))
        self.assertEqual([row.item_id for row in priced], ["b", "a", "c"])

        worn_only = build_cost_rows(items, include_never_worn=False)
        self.assertEqual([row.item_id for row in worn_only], ["b", "a"])


class ReconcileTests(unittest.TestCase):
    def test_matches_amount_and_near_date_one_to_one(self) -> None:
        items = [
            {"id": "a", "name": "Coat", "purchase_price": "5000", "purchase_date": "2026-12-01"},
            {"id": "b", "name": "Jeans", "purchase_price": "2990", "purchase_date": "2026-12-10"},
        ]
        spends = [
            {"date": "2026-12-02", "amount": "5000.00", "description": "COAT"},
            {"date": "2026-12-12", "amount": "2990.00", "description": "JEANS"},
            {"date": "2026-12-14", "amount": "1200.00", "description": "SOCKS"},
        ]
        result = reconcile_spend(items, spends)
        self.assertEqual(
            [(entry["item"]["id"], entry["spend"]["description"]) for entry in result["matched"]],
            [("a", "COAT"), ("b", "JEANS")],
        )
        self.assertEqual(len(result["unmatched_spends"]), 1)
        self.assertEqual(
            result["unmatched_spends"][0]["spend"]["description"], "SOCKS"
        )
        self.assertEqual(result["unmatched_items"], [])
        self.assertEqual(result["matched_total"], Decimal("7990.00"))

    def test_date_tolerance_excludes_far_purchase(self) -> None:
        items = [
            {"id": "a", "name": "Coat", "purchase_price": "5000", "purchase_date": "2026-12-01"}
        ]
        spends = [{"date": "2026-12-20", "amount": "5000", "description": "COAT"}]
        result = reconcile_spend(items, spends, date_tolerance_days=3)
        self.assertEqual(result["matched"], [])
        self.assertEqual(len(result["unmatched_items"]), 1)
        self.assertEqual(len(result["unmatched_spends"]), 1)

    def test_undated_item_can_match_on_amount_alone(self) -> None:
        items = [{"id": "a", "name": "Coat", "purchase_price": "5000"}]
        spends = [{"date": "2026-12-20", "amount": "5000", "description": "COAT"}]
        result = reconcile_spend(items, spends)
        self.assertEqual(len(result["matched"]), 1)


class FakeHTTP:
    def __init__(self, *, fail_me_once: bool = False) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.fail_me_once = fail_me_once
        self.me_calls = 0

    async def request(self, method: str, path: str, **kwargs: Any) -> Any:
        self.calls.append((method, path, kwargs))
        if path.endswith("/auth/sync"):
            return {"access_token": "minted-token", "id": "user-1"}
        if path.endswith("/users/me"):
            self.me_calls += 1
            if self.fail_me_once and self.me_calls == 1:
                raise ServiceHTTPError("wardrowbe", 401, "expired")
            return {"id": "user-1", "email": "dev@example.com"}
        return {}


class AuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_dev_email_mints_once_and_reuses_token(self) -> None:
        client = WardrowbeClient(
            WardrowbeSettings(
                wardrowbe_base_url="http://wardrowbe:8000",
                wardrowbe_email="Dev@Example.com",
            )
        )
        fake = FakeHTTP()
        client.http = fake

        self.assertEqual((await client.get_me()).get("id"), "user-1")
        self.assertEqual((await client.get_me()).get("id"), "user-1")

        sync_calls = [c for c in fake.calls if c[1].endswith("/auth/sync")]
        self.assertEqual(len(sync_calls), 1)
        self.assertEqual(
            sync_calls[0][2]["json"]["external_id"], "dev-example-com"
        )
        me_calls = [c for c in fake.calls if c[1].endswith("/users/me")]
        self.assertEqual(
            me_calls[0][2]["headers"]["Authorization"],
            "Bearer minted-token",
        )

    async def test_static_token_skips_dev_mint(self) -> None:
        client = WardrowbeClient(
            WardrowbeSettings(
                wardrowbe_base_url="http://wardrowbe:8000",
                wardrowbe_token="static-token",
            )
        )
        fake = FakeHTTP()
        client.http = fake

        await client.get_me()
        self.assertFalse(any(c[1].endswith("/auth/sync") for c in fake.calls))
        self.assertEqual(
            fake.calls[0][2]["headers"]["Authorization"],
            "Bearer static-token",
        )

    async def test_expired_minted_token_is_refreshed_once(self) -> None:
        client = WardrowbeClient(
            WardrowbeSettings(
                wardrowbe_base_url="http://wardrowbe:8000",
                wardrowbe_email="dev@example.com",
            )
        )
        fake = FakeHTTP(fail_me_once=True)
        client.http = fake

        await client.get_me()
        await client.get_me()

        sync_calls = [c for c in fake.calls if c[1].endswith("/auth/sync")]
        self.assertEqual(len(sync_calls), 2)

    async def test_missing_auth_is_a_clear_error(self) -> None:
        client = WardrowbeClient(
            WardrowbeSettings(wardrowbe_base_url="http://wardrowbe:8000")
        )
        client.http = FakeHTTP()
        with self.assertRaises(ServiceHTTPError) as raised:
            await client.get_me()
        self.assertIn("WARDROWBE_TOKEN", str(raised.exception))


class PaginationTests(unittest.IsolatedAsyncioTestCase):
    async def test_iter_items_follows_has_more(self) -> None:
        client = WardrowbeClient(
            WardrowbeSettings(
                wardrowbe_base_url="http://wardrowbe:8000",
                wardrowbe_token="t",
            )
        )

        async def fake_list_items(**kwargs: Any) -> dict[str, Any]:
            if kwargs["page"] == 1:
                return {
                    "items": [{"id": "a"}, {"id": "b"}],
                    "total": 3,
                    "page": 1,
                    "page_size": 2,
                    "has_more": True,
                }
            return {
                "items": [{"id": "c"}],
                "total": 3,
                "page": 2,
                "page_size": 2,
                "has_more": False,
            }

        client.list_items = fake_list_items  # type: ignore[method-assign]
        ids = [item["id"] async for item in client.iter_items(page_size=2)]
        self.assertEqual(ids, ["a", "b", "c"])


if __name__ == "__main__":
    unittest.main()
