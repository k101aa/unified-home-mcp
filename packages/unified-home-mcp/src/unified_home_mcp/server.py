"""Unified MCP server: re-exports the per-service tools and adds composites."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastmcp import FastMCP

from mcp_firefly.client import FireflyClient
from mcp_firefly.tools import register as register_firefly
from mcp_grocy.client import GrocyClient
from mcp_grocy.models import MealPlanEntry
from mcp_grocy.tools import prep_issue_for_recipe
from mcp_grocy.tools import register as register_grocy
from mcp_grocy.tools import schedule_prep_tasks

mcp = FastMCP("unified-home-mcp")

grocy = GrocyClient()
firefly = FireflyClient()

register_grocy(mcp, grocy)
register_firefly(mcp, firefly)

_WEEKDAYS = [
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
]


@mcp.tool()
async def connection_check() -> str:
    """Verify the server can reach both Grocy and Firefly III.

    Shows the resolved base URL and service version for each backend so
    configuration problems (wrong host, missing /api, wrong subpath) are
    visible immediately. Run this first after configuring .env.
    """
    results: list[str] = []

    grocy_url = grocy.http.base_url or "(not configured)"
    try:
        products = await grocy.list_products()
        version = ""
        try:
            info = await grocy.get_system_info()
            version = info.get("grocy_version", {}).get("Version", "")
        except Exception:  # noqa: BLE001
            pass
        version_text = f", v{version}" if version else ""
        results.append(
            f"Grocy: OK — {grocy_url}{version_text} "
            f"({len(products)} products visible)"
        )
    except Exception as exc:  # noqa: BLE001
        results.append(f"Grocy: FAILED — {grocy_url}: {exc}")

    firefly_url = firefly.http.base_url or "(not configured)"
    try:
        accounts = await firefly.list_accounts()
        version = ""
        try:
            about = await firefly.get_about()
            version = about.get("data", {}).get("version", "")
        except Exception:  # noqa: BLE001
            pass
        version_text = f", v{version}" if version else ""
        results.append(
            f"Firefly III: OK — {firefly_url}{version_text} "
            f"({len(accounts)} accounts visible)"
        )
    except Exception as exc:  # noqa: BLE001
        results.append(f"Firefly III: FAILED — {firefly_url}: {exc}")

    return "\n".join(results)


@mcp.tool()
async def log_purchase(
    firefly_account_id: str,
    amount: float,
    description: str,
    currency_code: str | None = None,
    category_name: str = "General",
    destination_name: str | None = None,
    grocy_product_id: int | None = None,
    grocy_action: str = "stock",
    grocy_amount: float = 1.0,
    grocy_price: float | None = None,
    grocy_best_before_date: str | None = None,
    grocy_purchased_date: str | None = None,
) -> str:
    """Composite: record a purchase in Firefly III and update Grocy.

    ``currency_code`` defaults to the Firefly account's currency.
    ``destination_name`` is the merchant or expense account.

    ``grocy_action`` controls the Grocy side:
      - ``stock``    add stock for the product (default)
      - ``shopping`` add the product to the shopping list
      - ``both``     do both
      - ``none``     skip Grocy

    When adding stock, ``grocy_price`` defaults to the Firefly ``amount`` (the
    total spend) so Grocy's price history matches the transaction.
    ``grocy_best_before_date`` and ``grocy_purchased_date`` are ISO dates.
    """
    if grocy_action not in {"stock", "shopping", "both", "none"}:
        raise ValueError(
            "grocy_action must be one of: stock, shopping, both, none"
        )
    if grocy_action != "none" and grocy_product_id is None:
        raise ValueError(
            "grocy_product_id is required unless grocy_action='none'"
        )

    tx = await firefly.create_withdrawal(
        source_account_id=firefly_account_id,
        amount=amount,
        description=description,
        currency_code=currency_code,
        category_name=category_name,
        destination_name=destination_name,
    )
    tx_id = tx.get("id") if isinstance(tx, dict) else None

    grocy_note = ""
    if grocy_product_id is not None and grocy_action != "none":
        try:
            if grocy_action in {"stock", "both"}:
                await grocy.add_stock(
                    grocy_product_id,
                    grocy_amount,
                    best_before_date=grocy_best_before_date,
                    price=grocy_price if grocy_price is not None else amount,
                    purchased_date=grocy_purchased_date,
                )
            if grocy_action in {"shopping", "both"}:
                note = f"Firefly tx {tx_id}" if tx_id else ""
                await grocy.add_shopping_list_item(
                    grocy_product_id, grocy_amount, note=note
                )
            grocy_note = (
                f"; Grocy product {grocy_product_id} updated ({grocy_action})"
            )
        except Exception as exc:  # noqa: BLE001
            grocy_note = (
                f"; Grocy update FAILED for product {grocy_product_id}: {exc}"
            )

    return (
        f"Logged purchase '{description}': Firefly transaction {tx_id} "
        f"({amount} {currency_code or 'account currency'}){grocy_note}."
    )


@mcp.tool()
async def plan_week_meals(
    week_start: str,
    meals: list[MealPlanEntry],
    add_to_shopping_list: bool = False,
    schedule_prep: bool = True,
    allow_past_prep: bool = False,
) -> str:
    """Create a week of Grocy meal plans in one call.

    ``week_start`` is the first day of the plan (YYYY-MM-DD). Each meal's
    ``day`` can be a weekday name (monday..sunday) or an ISO date.

    Set ``add_to_shopping_list`` to true to add each recipe's missing
    ingredients to the Grocy shopping list (deduplicated per recipe).

    ``schedule_prep`` (default true) creates Grocy tasks for each recipe's
    prep steps, such as soaking dal or chole the day before. A meal whose prep
    lead time has already passed is reported as a failure and is not created.
    Pass ``allow_past_prep=true`` only when the prep was already done; its
    prep tasks are then skipped.

    Returns a per-meal report so partial failures are visible.
    """
    try:
        start = date.fromisoformat(week_start)
    except ValueError as exc:
        raise ValueError("week_start must be an ISO date (YYYY-MM-DD)") from exc

    lines: list[str] = []
    recipes_to_add: set[int] = set()

    for index, entry in enumerate(meals, start=1):
        try:
            if entry.day.lower() in _WEEKDAYS:
                day = start + timedelta(days=_WEEKDAYS.index(entry.day.lower()))
            else:
                day = date.fromisoformat(entry.day)

            fields: dict[str, Any] = {
                "day": day.isoformat(),
                "type": entry.meal_type,
                "done": 0,
            }
            prep_issue = None
            if entry.meal_type == "recipe":
                if entry.recipe_id is None:
                    raise ValueError("recipe_id is required for type='recipe'")
                prep_issue = await prep_issue_for_recipe(
                    grocy, entry.recipe_id, day.isoformat()
                )
                if prep_issue and not allow_past_prep:
                    raise ValueError(
                        f"{prep_issue} Pass allow_past_prep=true if the "
                        "prep was already done."
                    )
                fields["recipe_id"] = entry.recipe_id
                fields["recipe_servings"] = entry.recipe_servings
            elif entry.meal_type == "product":
                if entry.product_id is None:
                    raise ValueError("product_id is required for type='product'")
                fields["product_id"] = entry.product_id
                fields["product_amount"] = entry.product_amount
                if entry.product_qu_id is not None:
                    fields["product_qu_id"] = entry.product_qu_id
            else:
                raise ValueError("type must be 'recipe' or 'product'")
            if entry.section_id is not None:
                fields["section_id"] = entry.section_id
            if entry.note:
                fields["note"] = entry.note

            result = await grocy.create_meal_plan(fields)
            new_id = result.get("created_object_id")
            lines.append(
                f"OK   {index}. {day.isoformat()} {entry.meal_type} "
                f"{entry.recipe_id if entry.meal_type == 'recipe' else entry.product_id} "
                f"(meal_plan_id={new_id})"
            )
            if prep_issue:
                lines.append(f"     prep skipped: {prep_issue}")
            if (
                schedule_prep
                and prep_issue is None
                and new_id is not None
                and entry.meal_type == "recipe"
                and entry.recipe_id is not None
            ):
                try:
                    prep_report = await schedule_prep_tasks(
                        grocy,
                        {
                            "id": int(new_id),
                            "day": day.isoformat(),
                            "type": "recipe",
                            "recipe_id": entry.recipe_id,
                            "recipe_servings": entry.recipe_servings,
                            "section_id": entry.section_id,
                        },
                    )
                    if prep_report:
                        for report_line in prep_report.splitlines():
                            lines.append(f"     {report_line}")
                except Exception as exc:  # noqa: BLE001
                    lines.append(f"     prep task scheduling failed: {exc}")
            if (
                add_to_shopping_list
                and entry.meal_type == "recipe"
                and entry.recipe_id is not None
            ):
                recipes_to_add.add(entry.recipe_id)
        except Exception as exc:  # noqa: BLE001
            lines.append(f"FAIL {index}. {entry.day}: {exc}")

    for recipe_id in sorted(recipes_to_add):
        try:
            await grocy.add_recipe_to_shopping_list(recipe_id)
            lines.append(
                f"OK   recipe {recipe_id}: missing ingredients added to shopping list"
            )
        except Exception as exc:  # noqa: BLE001
            lines.append(f"FAIL recipe {recipe_id} shopping list: {exc}")

    return "\n".join(lines)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
