from __future__ import annotations

import unittest

from unified_home_core.urls import (
    normalize_firefly_base_url,
    normalize_grocy_base_url,
    normalize_wardrowbe_base_url,
)
from unified_home_mcp.server import mcp

EXPECTED_TOOLS = {
    "connection_check",
    "clothing_purchase_status",
    "log_clothing_purchase",
    "firefly_create_category",
    "firefly_create_deposit",
    "firefly_create_transfer",
    "firefly_create_withdrawal",
    "firefly_find_by_external_id",
    "firefly_get_account",
    "firefly_list_accounts",
    "firefly_list_categories",
    "firefly_list_transactions",
    "grocy_add_recipe_ingredient",
    "grocy_add_recipe_to_shopping_list",
    "grocy_add_stock",
    "grocy_add_to_shopping_list",
    "grocy_complete_task",
    "grocy_consume_recipe",
    "grocy_consume_stock",
    "grocy_create_meal_plan",
    "grocy_create_product",
    "grocy_create_quantity_unit",
    "grocy_create_recipe",
    "grocy_delete_meal_plan",
    "grocy_find_product",
    "grocy_find_recipe",
    "grocy_get_product",
    "grocy_get_recipe",
    "grocy_get_stock",
    "grocy_inventory_stock",
    "grocy_list_feasible_recipes",
    "grocy_list_locations",
    "grocy_list_meal_plan_sections",
    "grocy_list_meal_plans",
    "grocy_list_product_groups",
    "grocy_list_products",
    "grocy_list_quantity_units",
    "grocy_list_recipes",
    "grocy_list_shopping_list",
    "grocy_list_shopping_locations",
    "grocy_list_tasks",
    "grocy_list_unit_conversions",
    "grocy_log_meal",
    "grocy_remove_recipe_ingredient",
    "grocy_schedule_meal_prep",
    "grocy_set_unit_conversion",
    "grocy_update_meal_plan",
    "grocy_update_product",
    "grocy_update_recipe",
    "grocy_update_recipe_ingredient",
    "invoice_aliases",
    "invoice_packs",
    "invoice_post",
    "invoice_preview",
    "log_purchase",
    "plan_week_meals",
    "reconcile_wardrobe_spend",
    "statement_commit",
    "statement_import",
    "statement_resolve",
    "statement_review",
    "statement_rollback",
    "statement_rules",
    "statement_status",
    "wardrobe_cost_report",
    "wardrowbe_analytics",
    "wardrowbe_connection_check",
    "wardrowbe_get_item",
    "wardrowbe_list_item_types",
    "wardrowbe_list_items",
    "wardrowbe_wear_stats",
}


class ToolRegistryTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_documented_tools_are_registered(self) -> None:
        tools = await mcp.list_tools()
        self.assertEqual({tool.name for tool in tools}, EXPECTED_TOOLS)


class UrlNormalizationTests(unittest.TestCase):
    def test_grocy_accepts_root_and_api_forms(self) -> None:
        self.assertEqual(
            normalize_grocy_base_url("http://host:9283"),
            "http://host:9283",
        )
        self.assertEqual(
            normalize_grocy_base_url("http://host:9283/"),
            "http://host:9283",
        )
        self.assertEqual(
            normalize_grocy_base_url("http://host:9283/api"),
            "http://host:9283",
        )
        self.assertEqual(
            normalize_grocy_base_url("https://host/grocy/api/"),
            "https://host/grocy",
        )

    def test_firefly_accepts_root_api_and_versioned_forms(self) -> None:
        self.assertEqual(
            normalize_firefly_base_url("http://host:8080"),
            "http://host:8080/api",
        )
        self.assertEqual(
            normalize_firefly_base_url("http://host:8080/api"),
            "http://host:8080/api",
        )
        self.assertEqual(
            normalize_firefly_base_url("http://host:8080/api/v1"),
            "http://host:8080/api",
        )
        self.assertEqual(
            normalize_firefly_base_url("https://host/firefly/api/v1/"),
            "https://host/firefly/api",
        )

    def test_wardrowbe_accepts_root_api_and_versioned_forms(self) -> None:
        self.assertEqual(
            normalize_wardrowbe_base_url("http://host:8000"),
            "http://host:8000",
        )
        self.assertEqual(
            normalize_wardrowbe_base_url("http://host:8000/"),
            "http://host:8000",
        )
        self.assertEqual(
            normalize_wardrowbe_base_url("http://host:8000/api"),
            "http://host:8000",
        )
        self.assertEqual(
            normalize_wardrowbe_base_url("http://host:8000/api/v1"),
            "http://host:8000",
        )
        self.assertEqual(
            normalize_wardrowbe_base_url("https://host/wardrobe/api/v1/"),
            "https://host/wardrobe",
        )

    def test_empty_urls_stay_empty(self) -> None:
        self.assertEqual(normalize_grocy_base_url(""), "")
        self.assertEqual(normalize_firefly_base_url(""), "")
        self.assertEqual(normalize_wardrowbe_base_url(""), "")


if __name__ == "__main__":
    unittest.main()
