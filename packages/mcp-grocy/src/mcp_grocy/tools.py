from __future__ import annotations

import asyncio
import json
import os
import re
from datetime import date, timedelta
from typing import Any

from fastmcp import FastMCP
from pydantic import ValidationError

from .client import GrocyClient
from .models import PrepStep, RecipeIngredient


def _product_lines(products: list[dict[str, Any]]) -> str:
    if not products:
        return "(no products)"
    return "\n".join(f"- {p.get('name')} (id={p.get('id')})" for p in products)


def _named_lines(rows: list[dict[str, Any]], empty: str) -> str:
    if not rows:
        return empty
    return "\n".join(f"- {row.get('name')} (id={row.get('id')})" for row in rows)


def _format_choices(items: list[dict[str, Any]]) -> str:
    if not items:
        return "(none)"
    return ", ".join(
        f"{item.get('name')} (id={item.get('id')})" for item in items
    )


def _resolve_choice(
    value: str | int | None,
    items: list[dict[str, Any]],
    label: str,
) -> tuple[int, str] | None:
    """Resolve a Grocy reference by ID, exact name, or unique partial name."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None

    if isinstance(value, int) or (
        isinstance(value, str) and value.strip().isdigit()
    ):
        target = int(value)
        for item in items:
            if item.get("id") == target:
                return target, str(item.get("name") or target)
        raise ValueError(
            f"{label} id {target} does not exist. "
            f"Available: {_format_choices(items)}"
        )

    text = str(value).strip().lower()
    exact = [
        item
        for item in items
        if str(item.get("name") or "").strip().lower() == text
    ]
    if len(exact) == 1:
        return int(exact[0]["id"]), str(exact[0].get("name"))

    matches = [
        item for item in items if text in str(item.get("name") or "").lower()
    ]
    if len(matches) == 1:
        return int(matches[0]["id"]), str(matches[0].get("name"))
    if not matches:
        raise ValueError(
            f"{label} '{value}' does not exist. "
            f"Available: {_format_choices(items)}"
        )
    raise ValueError(
        f"{label} '{value}' is ambiguous: {_format_choices(matches)}"
    )


def _lookup_by_id(
    value: int, items: list[dict[str, Any]], label: str
) -> tuple[int, str]:
    for item in items:
        if item.get("id") == value:
            return int(value), str(item.get("name") or value)
    raise ValueError(
        f"{label} id {value} does not exist. "
        f"Available: {_format_choices(items)}"
    )


def _num(value: Any) -> str:
    """Format a number without a pointless trailing .0."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return f"{number:g}"


def _unit_name(units: list[dict[str, Any]], unit_id: Any) -> str:
    for unit in units:
        if unit.get("id") == unit_id:
            return str(unit.get("name") or unit_id)
    return f"unit {unit_id}"


def _normal_recipes(recipes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return user-facing recipes, not Grocy's meal-plan shadow recipes."""
    return [
        recipe
        for recipe in recipes
        if str(recipe.get("type") or "").lower() == "normal"
        and int(recipe.get("id") or 0) > 0
    ]


def _matches(value: str | int, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return exact matches first, otherwise partial case-insensitive matches."""
    if isinstance(value, int) or (
        isinstance(value, str) and value.strip().isdigit()
    ):
        target = int(value)
        return [item for item in items if item.get("id") == target]

    text = str(value).strip().lower()
    if not text:
        return []
    exact = [
        item
        for item in items
        if str(item.get("name") or "").strip().lower() == text
    ]
    if exact:
        return exact
    return [
        item
        for item in items
        if text in str(item.get("name") or "").strip().lower()
    ]


def _recipe_choice_lines(recipes: list[dict[str, Any]]) -> str:
    if not recipes:
        return "(no recipes)"
    lines = []
    for recipe in recipes:
        steps = _prep_steps_from_userfields(recipe.get("userfields"))
        lines.append(
            f"- {recipe.get('name')} (id={recipe.get('id')}, "
            f"base_servings={recipe.get('base_servings')}, "
            f"{_prep_summary(steps)})"
        )
    return "\n".join(lines)


def _stock_amount(stock: dict[str, Any]) -> float:
    """Use aggregated stock when present so parent/child products work."""
    for key in ("stock_amount_aggregated", "stock_amount"):
        if stock.get(key) is not None:
            return float(stock[key])
    return 0.0


def _find_existing_plan(
    plans: list[dict[str, Any]],
    *,
    section_id: int | None,
    recipe_id: int | None = None,
    product_id: int | None = None,
) -> dict[str, Any] | None:
    for plan in plans:
        if section_id is not None and plan.get("section_id") != section_id:
            continue
        if (
            recipe_id is not None
            and plan.get("type") == "recipe"
            and plan.get("recipe_id") == recipe_id
        ):
            return plan
        if (
            product_id is not None
            and plan.get("type") == "product"
            and plan.get("product_id") == product_id
        ):
            return plan
    return None


_PREP_MARKER = re.compile(r"\[uhm:meal_plan:(\d+):prep:(\d+)\]")


def _prep_steps_from_userfields(
    userfields: Any,
) -> list[PrepStep]:
    """Read the structured prep steps stored in ``recipes.userfields.prep``.

    Grocy returns userfields as a flat key/value object. Malformed or older
    values are ignored rather than breaking recipe reads.
    """
    if not userfields:
        return []
    if isinstance(userfields, str):
        try:
            userfields = json.loads(userfields)
        except (TypeError, ValueError):
            return []
    if not isinstance(userfields, dict):
        return []
    raw = userfields.get("prep")
    if not raw:
        return []
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    if isinstance(data, dict):
        data = data.get("steps")
    if not isinstance(data, list):
        return []
    steps: list[PrepStep] = []
    for item in data:
        if isinstance(item, str):
            item = {"label": item}
        try:
            steps.append(PrepStep.model_validate(item))
        except (ValidationError, TypeError):
            continue
    return steps


def _prep_steps_payload(steps: list[PrepStep]) -> str:
    return json.dumps(
        {
            "version": 1,
            "steps": [step.model_dump(exclude_none=True) for step in steps],
        },
        separators=(",", ":"),
    )


def _prep_step_lines(steps: list[PrepStep]) -> list[str]:
    if not steps:
        return ["- (none)"]
    lines: list[str] = []
    for step in steps:
        timing = (
            "same day"
            if step.days_before == 0
            else f"{step.days_before} day(s) before"
        )
        note = f" — {step.note}" if step.note else ""
        lines.append(f"- {step.label} ({timing}){note}")
    return lines


def _prep_summary(steps: list[PrepStep]) -> str:
    """Return a compact, one-line prep summary for recipe lists."""
    if not steps:
        return "prep=none recorded"
    parts = []
    for step in steps:
        timing = "same day" if step.days_before == 0 else f"{step.days_before}d before"
        parts.append(f"{timing}: {step.label}")
    return "prep=" + "; ".join(parts)


def _prep_required_days(steps: list[PrepStep]) -> int:
    """Return the longest prep lead time in whole days."""
    return max((step.days_before for step in steps), default=0)


def _prep_lead_time_issue(
    steps: list[PrepStep],
    meal_day: str,
    as_of: date | None = None,
) -> str | None:
    """Explain why a recipe cannot be ready for ``meal_day``, if it cannot."""
    try:
        target = date.fromisoformat(meal_day)
    except ValueError:
        return None
    today = as_of or date.today()
    available_days = (target - today).days
    required_days = _prep_required_days(steps)
    if required_days <= available_days:
        return None
    return (
        f"needs {required_days} day(s) of prep before {meal_day}, but only "
        f"{max(available_days, 0)} day(s) remain ({_prep_summary(steps)})"
    )


async def prep_issue_for_recipe(
    grocy: GrocyClient,
    recipe_id: int,
    meal_day: str,
) -> str | None:
    """Return a prep-lead-time issue for one recipe and meal date."""
    recipe = await grocy.get_recipe(recipe_id)
    steps = _prep_steps_from_userfields(recipe.get("userfields"))
    issue = _prep_lead_time_issue(steps, meal_day)
    if issue is None:
        return None
    return f"Recipe '{recipe.get('name')}' {issue}."


def _prep_marker(plan_id: int, index: int) -> str:
    return f"[uhm:meal_plan:{plan_id}:prep:{index}]"


def _prep_marker_match(description: Any) -> tuple[int, int] | None:
    match = _PREP_MARKER.search(str(description or ""))
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


async def _prep_tasks_for_plan(
    grocy: GrocyClient, plan_id: int
) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    for task in await grocy.list_tasks():
        marker = _prep_marker_match(task.get("description"))
        if marker is not None and marker[0] == plan_id:
            tasks.append(task)
    return tasks


async def delete_prep_tasks(grocy: GrocyClient, plan_id: int) -> int:
    """Delete the prep tasks linked to one meal plan. Returns the count."""
    deleted = 0
    for task in await _prep_tasks_for_plan(grocy, plan_id):
        task_id = task.get("id")
        if task_id is None:
            continue
        await grocy.delete_task(int(task_id))
        deleted += 1
    return deleted


async def schedule_prep_tasks(
    grocy: GrocyClient,
    plan: dict[str, Any],
    *,
    force: bool = False,
) -> str:
    """Create Grocy tasks for a meal plan's recipe prep steps.

    Tasks are linked by a marker in their description, so re-running the call
    does not create duplicates. ``force=True`` replaces the plan's existing
    prep tasks (used when a plan's day or recipe changes).
    """
    plan_id_value = plan.get("id")
    if plan_id_value is None:
        return "No prep tasks: meal plan has no id."
    plan_id = int(plan_id_value)
    existing = await _prep_tasks_for_plan(grocy, plan_id)

    if plan.get("type") != "recipe":
        if existing:
            removed = await delete_prep_tasks(grocy, plan_id)
            return (
                "This meal-plan entry is not a recipe; "
                f"removed {removed} old prep task(s)."
            )
        return ""

    recipe_id = plan.get("recipe_id")
    if recipe_id is None:
        if existing:
            removed = await delete_prep_tasks(grocy, plan_id)
            return (
                "The meal-plan entry has no recipe id; "
                f"removed {removed} old prep task(s)."
            )
        return ""

    recipe = await grocy.get_recipe(int(recipe_id))
    steps = _prep_steps_from_userfields(recipe.get("userfields"))

    if not steps:
        if existing:
            removed = await delete_prep_tasks(grocy, plan_id)
            return (
                f"Recipe '{recipe.get('name')}' has no prep steps; "
                f"removed {removed} old prep task(s)."
            )
        return ""

    try:
        plan_day = date.fromisoformat(str(plan.get("day")))
    except ValueError:
        return f"Meal plan {plan_id} has an invalid day: {plan.get('day')}"

    if force and existing:
        await delete_prep_tasks(grocy, plan_id)
        existing = []
    elif existing:
        # Remove tasks for prep steps that no longer exist on the recipe.
        for task in existing:
            marker = _prep_marker_match(task.get("description"))
            if (
                marker is not None
                and marker[1] >= len(steps)
                and task.get("id") is not None
            ):
                await grocy.delete_task(int(task["id"]))
        existing = [
            task
            for task in existing
            if (
                (marker := _prep_marker_match(task.get("description")))
                is not None
                and marker[1] < len(steps)
            )
        ]

    existing_indexes: set[int] = set()
    for task in existing:
        marker = _prep_marker_match(task.get("description"))
        if marker is not None and marker[0] == plan_id:
            existing_indexes.add(marker[1])
    created: list[str] = []
    skipped: list[str] = []
    for index, step in enumerate(steps):
        if index in existing_indexes:
            skipped.append(step.label)
            continue
        due_date = plan_day - timedelta(days=step.days_before)
        description = (
            f"{step.note}\n{_prep_marker(plan_id, index)}"
            if step.note
            else _prep_marker(plan_id, index)
        )
        result = await grocy.create_task(
            {
                "name": (
                    f"Prep: {recipe.get('name')} — {step.label} "
                    f"(for {plan_day.isoformat()})"
                ),
                "description": description,
                "due_date": due_date.isoformat(),
                "done": 0,
            }
        )
        task_id = (
            result.get("created_object_id")
            if isinstance(result, dict)
            else None
        )
        created.append(
            f"{step.label} (due {due_date.isoformat()}, task_id={task_id})"
        )

    lines: list[str] = []
    if created:
        lines.append("Created prep task(s): " + "; ".join(created))
    if skipped:
        lines.append("Prep task(s) already existed: " + "; ".join(skipped))
    return "\n".join(lines) if lines else "No prep tasks created."


def _prep_warning(recipe_name: str, steps: list[PrepStep]) -> str:
    if not steps:
        return ""
    labels = "; ".join(step.label for step in steps)
    return (
        f"Note: '{recipe_name}' has prep steps ({labels}). "
        "grocy_log_meal records an already-eaten meal, so it does not create "
        "or complete prep tasks. Use grocy_schedule_meal_prep when planning "
        "the meal ahead of time."
    )


def register(mcp: FastMCP, grocy: GrocyClient) -> None:
    """Register all Grocy tools on the given FastMCP instance."""

    @mcp.tool()
    async def grocy_list_products() -> str:
        """List products in the Grocy inventory."""
        return _product_lines(await grocy.list_products())

    @mcp.tool()
    async def grocy_get_product(product_id: int) -> str:
        """Get details for one Grocy product."""
        return str(await grocy.get_product(product_id))

    @mcp.tool()
    async def grocy_create_product(
        name: str,
        location: str | int | None = None,
        shopping_location: str | int | None = None,
        unit: str | int | None = None,
        purchase_unit: str | int | None = None,
        stock_unit: str | int | None = None,
        purchase_to_stock_factor: float | None = None,
        product_group: str | int | None = None,
        min_stock_amount: float | None = None,
        default_best_before_days: int | None = None,
        description: str = "",
        copy_from_product_id: int | None = None,
        dry_run: bool = False,
    ) -> str:
        """Create a new product, resolving missing reference data for you.

        ``location`` (where it is stored), ``shopping_location`` (where you
        buy it), ``unit``, ``purchase_unit``, ``stock_unit`` and
        ``product_group`` accept either a name or an ID. If ``location`` or
        ``unit`` is omitted, the tool can inherit them from
        ``copy_from_product_id`` or from GROCY_DEFAULT_LOCATION_ID /
        GROCY_DEFAULT_QU_ID. If it still cannot decide, it returns the
        available options instead of failing with a raw validation error.
        ``shopping_location`` falls back to
        GROCY_DEFAULT_SHOPPING_LOCATION_ID when set, otherwise it is left
        empty.

        When purchase and stock units differ, set ``purchase_to_stock_factor``
        (for example 1 Pack = 12 Piece -> 12). Otherwise Grocy creates a 1:1
        conversion and the result warns you about it.

        Set ``dry_run=True`` to preview the resolved values without creating
        anything. Existing products with the same name are reported instead of
        causing a duplicate-name error.
        """
        if not name.strip():
            raise ValueError("name is required")

        existing = [
            product
            for product in await grocy.list_products()
            if str(product.get("name") or "").strip().lower()
            == name.strip().lower()
        ]
        if existing:
            return (
                f"Product '{name}' already exists "
                f"(id={existing[0].get('id')}). Use grocy_update_product or "
                "grocy_add_stock to change it."
            )

        locations = await grocy.list_locations()
        shopping_locations = await grocy.list_shopping_locations()
        units = await grocy.list_quantity_units()
        groups = await grocy.list_product_groups()

        template: dict[str, Any] = {}
        if copy_from_product_id is not None:
            template = await grocy.get_product(copy_from_product_id)
            if not template:
                raise ValueError(
                    f"copy_from_product_id {copy_from_product_id} not found"
                )

        location_choice = _resolve_choice(location, locations, "location")
        if location_choice is None and template.get("location_id") is not None:
            location_choice = _lookup_by_id(
                int(template["location_id"]), locations, "location"
            )
        if location_choice is None:
            default_location = os.getenv(
                "GROCY_DEFAULT_LOCATION_ID", ""
            ).strip()
            if default_location:
                location_choice = _resolve_choice(
                    default_location, locations, "location"
                )
            elif len(locations) == 1:
                location_choice = _lookup_by_id(
                    int(locations[0]["id"]), locations, "location"
                )
            else:
                raise ValueError(
                    "location is required. Pass a location name or ID, set "
                    "GROCY_DEFAULT_LOCATION_ID, or use copy_from_product_id. "
                    f"Available locations: {_format_choices(locations)}"
                )

        shopping_choice = _resolve_choice(
            shopping_location, shopping_locations, "shopping_location"
        )
        if (
            shopping_choice is None
            and template.get("shopping_location_id") is not None
        ):
            shopping_choice = _lookup_by_id(
                int(template["shopping_location_id"]),
                shopping_locations,
                "shopping_location",
            )
        if shopping_choice is None:
            default_shopping = os.getenv(
                "GROCY_DEFAULT_SHOPPING_LOCATION_ID", ""
            ).strip()
            if default_shopping:
                shopping_choice = _resolve_choice(
                    default_shopping,
                    shopping_locations,
                    "shopping_location",
                )

        purchase_choice = _resolve_choice(
            purchase_unit, units, "purchase_unit"
        ) or _resolve_choice(unit, units, "unit")
        stock_choice = _resolve_choice(
            stock_unit, units, "stock_unit"
        ) or _resolve_choice(unit, units, "unit")

        if (
            purchase_choice is None
            and template.get("qu_id_purchase") is not None
        ):
            purchase_choice = _lookup_by_id(
                int(template["qu_id_purchase"]), units, "purchase_unit"
            )
        if stock_choice is None and template.get("qu_id_stock") is not None:
            stock_choice = _lookup_by_id(
                int(template["qu_id_stock"]), units, "stock_unit"
            )
        if purchase_choice is None:
            purchase_choice = stock_choice
        if stock_choice is None:
            stock_choice = purchase_choice
        if purchase_choice is None or stock_choice is None:
            default_unit = os.getenv("GROCY_DEFAULT_QU_ID", "").strip()
            if default_unit:
                default_choice = _resolve_choice(
                    default_unit, units, "unit"
                )
                purchase_choice = purchase_choice or default_choice
                stock_choice = stock_choice or default_choice
            elif len(units) == 1:
                only = _lookup_by_id(int(units[0]["id"]), units, "unit")
                purchase_choice = purchase_choice or only
                stock_choice = stock_choice or only
            else:
                raise ValueError(
                    "unit is required. Pass a unit name or ID, set "
                    "GROCY_DEFAULT_QU_ID, or use copy_from_product_id. "
                    f"Available units: {_format_choices(units)}"
                )

        group_choice = _resolve_choice(
            product_group, groups, "product_group"
        )
        if (
            group_choice is None
            and template.get("product_group_id") is not None
        ):
            group_choice = _lookup_by_id(
                int(template["product_group_id"]), groups, "product_group"
            )

        minimum = min_stock_amount
        if minimum is None and template.get("min_stock_amount") is not None:
            minimum = float(template["min_stock_amount"])
        if minimum is None:
            minimum = 0.0

        best_before = default_best_before_days
        if (
            best_before is None
            and template.get("default_best_before_days") is not None
        ):
            best_before = int(template["default_best_before_days"])
        if best_before is None:
            best_before = 0

        fields: dict[str, Any] = {
            "name": name,
            "location_id": location_choice[0],
            "qu_id_purchase": purchase_choice[0],
            "qu_id_stock": stock_choice[0],
            "min_stock_amount": minimum,
            "default_best_before_days": best_before,
        }
        if group_choice is not None:
            fields["product_group_id"] = group_choice[0]
        if shopping_choice is not None:
            fields["shopping_location_id"] = shopping_choice[0]
        if description:
            fields["description"] = description

        shopping_text = (
            f"{shopping_choice[1]} (id={shopping_choice[0]})"
            if shopping_choice is not None
            else "(none)"
        )
        summary = (
            f"name={name}; location={location_choice[1]} "
            f"(id={location_choice[0]}); "
            f"shopping_location={shopping_text}; "
            f"purchase_unit={purchase_choice[1]} (id={purchase_choice[0]}); "
            f"stock_unit={stock_choice[1]} (id={stock_choice[0]}); "
            f"min_stock={minimum}; "
            f"best_before_days={best_before}; group="
            + (
                f"{group_choice[1]} (id={group_choice[0]})"
                if group_choice is not None
                else "(none)"
            )
        )

        notes: list[str] = []
        if purchase_to_stock_factor is not None and purchase_to_stock_factor <= 0:
            raise ValueError("purchase_to_stock_factor must be greater than 0")
        if purchase_choice[0] == stock_choice[0]:
            if purchase_to_stock_factor is not None:
                notes.append(
                    "purchase_to_stock_factor is ignored because purchase and "
                    "stock units are the same."
                )
        elif purchase_to_stock_factor is None:
            notes.append(
                "Purchase and stock units differ; Grocy will store a 1:1 "
                f"conversion ({purchase_choice[1]} -> {stock_choice[1]}). "
                "Pass purchase_to_stock_factor to set the real factor."
            )
        else:
            notes.append(
                f"Conversion: 1 {purchase_choice[1]} = "
                f"{purchase_to_stock_factor} {stock_choice[1]}."
            )
        note_text = " ".join(notes)

        if dry_run:
            suffix = f" {note_text}" if note_text else ""
            return f"Would create Grocy product: {summary}{suffix}"

        result = await grocy.create_product(fields)
        new_id = result.get("created_object_id") if isinstance(result, dict) else None
        if (
            new_id is not None
            and purchase_choice[0] != stock_choice[0]
            and purchase_to_stock_factor is not None
        ):
            product_id = int(new_id)
            conversions = await grocy.list_unit_conversions()
            match = [
                conversion
                for conversion in conversions
                if conversion.get("product_id") == product_id
                and conversion.get("from_qu_id") == purchase_choice[0]
                and conversion.get("to_qu_id") == stock_choice[0]
            ]
            if match:
                await grocy.update_unit_conversion(
                    int(match[0]["id"]),
                    {"factor": purchase_to_stock_factor},
                )
                note_text += " Conversion factor updated."
            else:
                await grocy.create_unit_conversion(
                    {
                        "from_qu_id": purchase_choice[0],
                        "to_qu_id": stock_choice[0],
                        "factor": purchase_to_stock_factor,
                        "product_id": product_id,
                    }
                )
                note_text += " Conversion factor created."

        suffix = f" {note_text}" if note_text else ""
        return f"Created Grocy product {new_id}: {summary}{suffix}"

    @mcp.tool()
    async def grocy_update_product(
        product_id: int,
        name: str | None = None,
        location_id: int | None = None,
        location: str | int | None = None,
        shopping_location_id: int | None = None,
        shopping_location: str | int | None = None,
        product_group_id: int | None = None,
        product_group: str | int | None = None,
        purchase_unit: str | int | None = None,
        stock_unit: str | int | None = None,
        min_stock_amount: float | None = None,
        default_best_before_days: int | None = None,
        description: str | None = None,
    ) -> str:
        """Update fields on an existing Grocy product.

        Location, shopping location, product group and units accept a name or
        an ID.
        """
        fields: dict[str, Any] = {}
        if name is not None:
            fields["name"] = name

        if location is not None:
            resolved = _resolve_choice(
                location, await grocy.list_locations(), "location"
            )
            if resolved is not None:
                fields["location_id"] = resolved[0]
        elif location_id is not None:
            fields["location_id"] = location_id

        if shopping_location is not None:
            resolved = _resolve_choice(
                shopping_location,
                await grocy.list_shopping_locations(),
                "shopping_location",
            )
            if resolved is not None:
                fields["shopping_location_id"] = resolved[0]
        elif shopping_location_id is not None:
            fields["shopping_location_id"] = shopping_location_id

        if product_group is not None:
            resolved = _resolve_choice(
                product_group,
                await grocy.list_product_groups(),
                "product_group",
            )
            if resolved is not None:
                fields["product_group_id"] = resolved[0]
        elif product_group_id is not None:
            fields["product_group_id"] = product_group_id

        if purchase_unit is not None:
            resolved = _resolve_choice(
                purchase_unit,
                await grocy.list_quantity_units(),
                "purchase_unit",
            )
            if resolved is not None:
                fields["qu_id_purchase"] = resolved[0]
        if stock_unit is not None:
            resolved = _resolve_choice(
                stock_unit, await grocy.list_quantity_units(), "stock_unit"
            )
            if resolved is not None:
                fields["qu_id_stock"] = resolved[0]

        if min_stock_amount is not None:
            fields["min_stock_amount"] = min_stock_amount
        if default_best_before_days is not None:
            fields["default_best_before_days"] = default_best_before_days
        if description is not None:
            fields["description"] = description
        if not fields:
            return "No fields to update."
        await grocy.update_product(product_id, fields)
        return f"Updated Grocy product {product_id}."

    @mcp.tool()
    async def grocy_list_locations() -> str:
        """List Grocy locations (fridge, pantry, ...)."""
        return _named_lines(await grocy.list_locations(), "(no locations)")

    @mcp.tool()
    async def grocy_list_shopping_locations() -> str:
        """List Grocy shopping locations (stores)."""
        return _named_lines(
            await grocy.list_shopping_locations(), "(no shopping locations)"
        )

    @mcp.tool()
    async def grocy_list_quantity_units() -> str:
        """List Grocy quantity units (pcs, kg, L, ...)."""
        return _named_lines(await grocy.list_quantity_units(), "(no quantity units)")

    @mcp.tool()
    async def grocy_list_product_groups() -> str:
        """List Grocy product groups (categories)."""
        return _named_lines(await grocy.list_product_groups(), "(no product groups)")

    @mcp.tool()
    async def grocy_list_unit_conversions() -> str:
        """List Grocy quantity-unit conversions (global and product-specific)."""
        conversions = await grocy.list_unit_conversions()
        if not conversions:
            return "(no unit conversions)"
        units = await grocy.list_quantity_units()
        names = {u.get("id"): u.get("name") for u in units}
        products = await grocy.list_products()
        product_names = {p.get("id"): p.get("name") for p in products}
        lines: list[str] = []
        for conversion in conversions:
            from_id = conversion.get("from_qu_id")
            to_id = conversion.get("to_qu_id")
            from_name = names.get(from_id, f"unit {from_id}")
            to_name = names.get(to_id, f"unit {to_id}")
            product_id = conversion.get("product_id")
            if product_id is None:
                scope = "global"
            else:
                scope = product_names.get(product_id) or f"product {product_id}"
            lines.append(
                f"- 1 {from_name} = {conversion.get('factor')} "
                f"{to_name} ({scope})"
            )
        return "\n".join(lines)

    @mcp.tool()
    async def grocy_set_unit_conversion(
        from_unit: str | int,
        to_unit: str | int,
        factor: float,
        product_id: int | None = None,
    ) -> str:
        """Create or update a Grocy quantity-unit conversion.

        Use ``product_id`` for a product-specific conversion (for example
        1 Pack = 12 Piece); omit it for a global conversion (for example
        1 kg = 1000 g).
        """
        if factor <= 0:
            raise ValueError("factor must be greater than 0")
        units = await grocy.list_quantity_units()
        from_choice = _resolve_choice(from_unit, units, "from_unit")
        to_choice = _resolve_choice(to_unit, units, "to_unit")
        if from_choice is None or to_choice is None:
            raise ValueError("from_unit and to_unit are required")
        if from_choice[0] == to_choice[0]:
            raise ValueError("from_unit and to_unit must differ")

        conversions = await grocy.list_unit_conversions()
        match = [
            conversion
            for conversion in conversions
            if conversion.get("from_qu_id") == from_choice[0]
            and conversion.get("to_qu_id") == to_choice[0]
            and conversion.get("product_id") == product_id
        ]
        scope = "global" if product_id is None else f"product {product_id}"
        if match:
            await grocy.update_unit_conversion(
                int(match[0]["id"]), {"factor": factor}
            )
            return (
                f"Updated conversion: 1 {from_choice[1]} = {factor} "
                f"{to_choice[1]} ({scope})."
            )
        await grocy.create_unit_conversion(
            {
                "from_qu_id": from_choice[0],
                "to_qu_id": to_choice[0],
                "factor": factor,
                "product_id": product_id,
            }
        )
        return (
            f"Created conversion: 1 {from_choice[1]} = {factor} "
            f"{to_choice[1]} ({scope})."
        )

    @mcp.tool()
    async def grocy_list_shopping_list() -> str:
        """List the current Grocy shopping list."""
        items = await grocy.list_shopping_list()
        if not items:
            return "(shopping list is empty)"
        products = await grocy.list_products()
        names = {p.get("id"): p.get("name") for p in products}
        lines: list[str] = []
        for item in items:
            product_id = item.get("product_id")
            name = names.get(product_id) or item.get("note") or f"product {product_id}"
            lines.append(
                f"- {name} (id={item.get('id')}, amount={item.get('amount')})"
            )
        return "\n".join(lines)

    @mcp.tool()
    async def grocy_add_to_shopping_list(
        product_id: int,
        amount: float = 1.0,
        note: str = "",
        list_id: int = 1,
    ) -> str:
        """Add an existing Grocy product to the shopping list."""
        await grocy.add_shopping_list_item(product_id, amount, note, list_id)
        return f"Added product {product_id} x{amount} to Grocy shopping list."

    @mcp.tool()
    async def grocy_get_stock(product_id: int) -> str:
        """Get the current stock for a Grocy product."""
        return str(await grocy.get_stock(product_id))

    @mcp.tool()
    async def grocy_add_stock(
        product_id: int,
        amount: float,
        best_before_date: str | None = None,
        price: float | None = None,
        purchased_date: str | None = None,
        location_id: int | None = None,
    ) -> str:
        """Add stock (a purchase) for a Grocy product.

        ``best_before_date`` and ``purchased_date`` are ISO dates
        (YYYY-MM-DD). ``price`` is the total price for the added amount, if you
        want Grocy to record it.
        """
        await grocy.add_stock(
            product_id,
            amount,
            best_before_date,
            price,
            purchased_date,
            location_id,
        )
        return f"Added {amount} to stock for Grocy product {product_id}."

    @mcp.tool()
    async def grocy_consume_stock(
        product_id: int,
        amount: float,
        spoiled: bool = False,
        location_id: int | None = None,
    ) -> str:
        """Consume (use up) stock for a Grocy product."""
        await grocy.consume_stock(product_id, amount, spoiled, location_id)
        return f"Consumed {amount} of Grocy product {product_id}."

    @mcp.tool()
    async def grocy_inventory_stock(
        product_id: int,
        new_amount: float,
        best_before_date: str | None = None,
        purchased_date: str | None = None,
        location_id: int | None = None,
        price: float | None = None,
    ) -> str:
        """Set the counted stock for a Grocy product (inventory correction)."""
        await grocy.inventory_stock(
            product_id,
            new_amount,
            best_before_date,
            purchased_date,
            location_id,
            price,
        )
        return f"Set stock for Grocy product {product_id} to {new_amount}."

    # -- recipes ------------------------------------------------------------

    @mcp.tool()
    async def grocy_list_recipes() -> str:
        """List normal recipes available for meal plans.

        Grocy's hidden meal-plan shadow recipes are filtered out. Each line
        includes a prep summary so make-ahead recipes such as overnight
        soaking are visible before suggesting or planning a meal.
        """
        recipes = _normal_recipes(await grocy.list_recipes())
        if not recipes:
            return "(no recipes)"
        return _recipe_choice_lines(recipes)

    @mcp.tool()
    async def grocy_find_recipe(name: str) -> str:
        """Find a recipe by exact or partial name.

        Use this before logging a meal. Each match includes its prep summary
        so make-ahead work is visible. If nothing matches, create the recipe
        with grocy_create_recipe or ask the user for its ingredients.
        """
        if not name.strip():
            raise ValueError("name is required")
        recipes = _normal_recipes(await grocy.list_recipes())
        matches = _matches(name, recipes)
        if not matches:
            return (
                f"No recipe matching '{name}'. Available recipes:\n"
                f"{_recipe_choice_lines(recipes)}"
            )
        return _recipe_choice_lines(matches)

    @mcp.tool()
    async def grocy_list_feasible_recipes(
        meal_date: str | None = None,
        as_of_date: str | None = None,
        include_blocked: bool = True,
    ) -> str:
        """List recipes whose prep lead time fits a target meal date.

        ``meal_date`` and ``as_of_date`` are ISO dates (YYYY-MM-DD) and both
        default to today. A recipe with a prep step due N days before the meal
        is feasible only when at least N days remain. Recipes without prep
        metadata are treated as same-day recipes and marked
        ``prep=none recorded``.
        """
        try:
            target = date.fromisoformat(meal_date) if meal_date else date.today()
            as_of = date.fromisoformat(as_of_date) if as_of_date else date.today()
        except ValueError as exc:
            raise ValueError(
                "meal_date and as_of_date must be ISO dates (YYYY-MM-DD)"
            ) from exc
        if target < as_of:
            raise ValueError("meal_date cannot be before as_of_date")

        recipes = _normal_recipes(await grocy.list_recipes())
        if not recipes:
            return "(no recipes)"
        available_days = (target - as_of).days
        feasible: list[dict[str, Any]] = []
        blocked: list[tuple[dict[str, Any], list[PrepStep], int]] = []
        for recipe in sorted(
            recipes, key=lambda item: str(item.get("name") or "").lower()
        ):
            steps = _prep_steps_from_userfields(recipe.get("userfields"))
            required_days = _prep_required_days(steps)
            if required_days <= available_days:
                feasible.append(recipe)
            else:
                blocked.append((recipe, steps, required_days))

        lines = [
            f"Feasible for {target.isoformat()} "
            f"(as of {as_of.isoformat()}):",
        ]
        lines.append(_recipe_choice_lines(feasible) if feasible else "(none)")
        if include_blocked:
            lines.append("")
            lines.append("Blocked by prep lead time:")
            if blocked:
                for recipe, steps, required_days in blocked:
                    lines.append(
                        f"- {recipe.get('name')} (id={recipe.get('id')}) - "
                        f"needs {required_days} day(s) before: "
                        f"{'; '.join(step.label for step in steps)}"
                    )
            else:
                lines.append("(none)")
        lines.append("")
        lines.append(
            'Note: "prep=none recorded" means no prep steps are configured; '
            "add them with grocy_update_recipe for accurate filtering."
        )
        return "\n".join(lines)

    @mcp.tool()
    async def grocy_find_product(name: str) -> str:
        """Find a product by exact or partial name, with stock and unit info.

        Use this to resolve a recipe ingredient before creating a product or
        adding it to a recipe.
        """
        if not name.strip():
            raise ValueError("name is required")
        products = await grocy.list_products()
        matches = _matches(name, products)[:10]
        if not matches:
            return (
                f"No product matching '{name}'. Create it with "
                "grocy_create_product(name=..., unit=..., location=...)."
            )
        units = await grocy.list_quantity_units()
        locations = await grocy.list_locations()
        groups = await grocy.list_product_groups()
        location_names = {item.get("id"): item.get("name") for item in locations}
        group_names = {item.get("id"): item.get("name") for item in groups}
        lines: list[str] = []
        for product in matches:
            product_id = int(product["id"])
            stock = await grocy.get_stock(product_id)
            stock_unit = _unit_name(units, product.get("qu_id_stock"))
            location = location_names.get(product.get("location_id"), "(none)")
            group = group_names.get(product.get("product_group_id"), "(none)")
            lines.append(
                f"- {product.get('name')} (id={product_id}, "
                f"stock={_num(_stock_amount(stock))} {stock_unit}, "
                f"location={location}, group={group})"
            )
        return "\n".join(lines)

    @mcp.tool()
    async def grocy_get_recipe(recipe_id: int) -> str:
        """Get a recipe, its servings, ingredient positions, and prep steps."""
        recipe = await grocy.get_recipe(recipe_id)
        positions = await grocy.list_recipe_positions(recipe_id)
        units = await grocy.list_quantity_units()
        lines = [
            f"Recipe {recipe_id}: {recipe.get('name')} "
            f"(type={recipe.get('type')}, "
            f"base_servings={recipe.get('base_servings')}, "
            f"desired_servings={recipe.get('desired_servings')})"
        ]
        if not positions:
            lines.append("(no ingredient positions)")
        for pos in positions:
            unit = _unit_name(units, pos.get("qu_id"))
            lines.append(
                f"- {pos.get('product_name')} "
                f"(product_id={pos.get('product_id')}, "
                f"amount={_num(pos.get('recipe_amount'))} {unit}, "
                f"stock={_num(pos.get('stock_amount'))}, "
                f"missing={_num(pos.get('missing_amount'))})"
            )
        lines.append("Prep steps:")
        lines.extend(
            _prep_step_lines(_prep_steps_from_userfields(recipe.get("userfields")))
        )
        return "\n".join(lines)

    @mcp.tool()
    async def grocy_create_recipe(
        name: str,
        base_servings: float = 1,
        desired_servings: float | None = None,
        description: str = "",
        ingredients: list[RecipeIngredient] | None = None,
        prep_steps: list[PrepStep] | None = None,
        dry_run: bool = False,
    ) -> str:
        """Create a normal Grocy recipe with optional ingredient positions.

        ``ingredients`` must reference existing products. If a product or unit
        is missing, the tool reports it and makes no changes so you can ask the
        user or call grocy_create_product first. ``dry_run`` previews without
        writing.

        ``prep_steps`` records make-ahead work such as soaking dal or chole.
        Use ``days_before=1`` for overnight prep. The steps are stored in
        Grocy's ``recipes.prep`` userfield (created automatically) and can be
        turned into task reminders with grocy_schedule_meal_prep.
        """
        if not name.strip():
            raise ValueError("name is required")
        if base_servings <= 0:
            raise ValueError("base_servings must be greater than 0")
        if desired_servings is not None and desired_servings <= 0:
            raise ValueError("desired_servings must be greater than 0")

        existing = _normal_recipes(await grocy.list_recipes())
        duplicate = [
            recipe
            for recipe in existing
            if str(recipe.get("name") or "").strip().lower()
            == name.strip().lower()
        ]
        if duplicate:
            return (
                f"Recipe '{name}' already exists "
                f"(id={duplicate[0].get('id')}). Use grocy_update_recipe "
                "or add ingredients to the existing recipe."
            )

        products = await grocy.list_products()
        units = await grocy.list_quantity_units()
        resolved: list[tuple[RecipeIngredient, int, int, str]] = []
        errors: list[str] = []

        for ingredient in ingredients or []:
            matches = _matches(ingredient.product, products)
            if not matches:
                errors.append(
                    f"ingredient product '{ingredient.product}' does not exist. "
                    "Create it first with grocy_create_product"
                )
                continue
            if len(matches) > 1:
                names = ", ".join(
                    f"{item.get('name')} (id={item.get('id')})"
                    for item in matches
                )
                errors.append(
                    f"ingredient product '{ingredient.product}' is ambiguous: "
                    f"{names}. Use a product ID"
                )
                continue
            product = matches[0]
            product_id = int(product["id"])
            if ingredient.unit is not None:
                try:
                    unit_choice = _resolve_choice(
                        ingredient.unit, units, "ingredient unit"
                    )
                except ValueError as exc:
                    errors.append(
                        f"ingredient '{product.get('name')}': {exc}"
                    )
                    continue
            else:
                unit_id = product.get("qu_id_stock") or product.get("qu_id_purchase")
                if unit_id is None:
                    errors.append(
                        f"ingredient '{product.get('name')}' has no stock unit; "
                        f"pass a unit. Available units: {_format_choices(units)}"
                    )
                    continue
                unit_choice = _lookup_by_id(int(unit_id), units, "ingredient unit")
            assert unit_choice is not None
            resolved.append(
                (
                    ingredient,
                    product_id,
                    unit_choice[0],
                    str(product.get("name") or ingredient.product),
                )
            )

        if errors:
            return (
                f"Cannot create recipe '{name}'. No changes were made.\n- "
                + "\n- ".join(errors)
                + f"\nAvailable units: {_format_choices(units)}"
            )

        servings = desired_servings if desired_servings is not None else base_servings
        summary_lines = [
            f"name={name}",
            f"base_servings={_num(base_servings)}",
            f"desired_servings={_num(servings)}",
        ]
        for ingredient, product_id, unit_id, product_name in resolved:
            summary_lines.append(
                f"{product_name} x{_num(ingredient.amount)} "
                f"{_unit_name(units, unit_id)}"
            )
        if prep_steps:
            summary_lines.append("Prep steps:")
            summary_lines.extend(_prep_step_lines(prep_steps))

        if dry_run:
            return "Would create Grocy recipe:\n- " + "\n- ".join(summary_lines)

        result = await grocy.create_recipe(
            {
                "name": name,
                "description": description,
                "base_servings": base_servings,
                "desired_servings": servings,
                "type": "normal",
                "not_check_shoppinglist": 0,
            }
        )
        recipe_id = result.get("created_object_id") if isinstance(result, dict) else None
        if recipe_id is None:
            raise RuntimeError("Grocy did not return a recipe id")
        recipe_id = int(recipe_id)

        try:
            for ingredient, product_id, unit_id, _ in resolved:
                fields: dict[str, Any] = {
                    "recipe_id": recipe_id,
                    "product_id": product_id,
                    "amount": ingredient.amount,
                    "qu_id": unit_id,
                    "only_check_single_unit_in_stock": 0,
                    "not_check_stock_fulfillment": 0,
                }
                if ingredient.note:
                    fields["note"] = ingredient.note
                await grocy.create_recipe_position(fields)
        except Exception:
            await grocy.delete_recipe(recipe_id)
            raise

        prep_note = ""
        if prep_steps:
            try:
                await grocy.ensure_recipe_prep_userfield()
                await grocy.set_userfields(
                    "recipes", recipe_id, {"prep": _prep_steps_payload(prep_steps)}
                )
            except Exception as exc:  # noqa: BLE001
                prep_note = f" Prep steps could not be saved: {exc}"

        suffix = (
            f" with {len(resolved)} ingredient(s)" if resolved else " (no ingredients)"
        )
        return f"Created Grocy recipe {recipe_id}: {name}{suffix}.{prep_note}"

    @mcp.tool()
    async def grocy_update_recipe(
        recipe_id: int,
        name: str | None = None,
        base_servings: float | None = None,
        desired_servings: float | None = None,
        description: str | None = None,
        prep_steps: list[PrepStep] | None = None,
    ) -> str:
        """Update a recipe's name, servings, description, or prep steps.

        Pass ``prep_steps=[]`` to clear existing prep steps. Changing prep
        steps does not rewrite tasks already created for planned meals; call
        grocy_schedule_meal_prep(meal_plan_id=..., force=true) to refresh a
        specific plan.
        """
        fields: dict[str, Any] = {}
        if name is not None:
            if not name.strip():
                raise ValueError("name cannot be empty")
            fields["name"] = name
        if base_servings is not None:
            if base_servings <= 0:
                raise ValueError("base_servings must be greater than 0")
            fields["base_servings"] = base_servings
        if desired_servings is not None:
            if desired_servings <= 0:
                raise ValueError("desired_servings must be greater than 0")
            fields["desired_servings"] = desired_servings
        if description is not None:
            fields["description"] = description

        if not fields and prep_steps is None:
            return "No fields to update."

        updated: list[str] = []
        if fields:
            await grocy.update_recipe(recipe_id, fields)
            updated.extend(fields)

        if prep_steps is not None:
            await grocy.ensure_recipe_prep_userfield()
            await grocy.set_userfields(
                "recipes",
                recipe_id,
                {"prep": _prep_steps_payload(prep_steps) if prep_steps else None},
            )
            updated.append(
                f"prep steps ({len(prep_steps)})" if prep_steps else "prep steps (cleared)"
            )

        return (
            f"Updated Grocy recipe {recipe_id}: " + ", ".join(updated) + "."
            + (
                " Existing prep tasks were not changed; use "
                "grocy_schedule_meal_prep(force=true) to refresh a plan."
                if prep_steps is not None
                else ""
            )
        )

    @mcp.tool()
    async def grocy_add_recipe_ingredient(
        recipe_id: int,
        product: str | int,
        amount: float,
        unit: str | int | None = None,
        note: str | None = None,
    ) -> str:
        """Add an existing product as an ingredient of a recipe."""
        if amount <= 0:
            raise ValueError("amount must be greater than 0")
        recipe = await grocy.get_recipe(recipe_id)
        if str(recipe.get("type") or "").lower() != "normal":
            raise ValueError(f"Recipe {recipe_id} is not a normal recipe")

        products = await grocy.list_products()
        units = await grocy.list_quantity_units()
        matches = _matches(product, products)
        if not matches:
            return (
                f"Product '{product}' does not exist. Create it first with "
                "grocy_create_product, then retry. "
                f"Available units: {_format_choices(units)}"
            )
        if len(matches) > 1:
            names = ", ".join(
                f"{item.get('name')} (id={item.get('id')})" for item in matches
            )
            return (
                f"Product '{product}' is ambiguous: {names}. "
                "Call again with a product ID."
            )
        product_record = matches[0]
        product_id = int(product_record["id"])
        if unit is not None:
            unit_choice = _resolve_choice(unit, units, "unit")
        else:
            unit_id = product_record.get("qu_id_stock") or product_record.get(
                "qu_id_purchase"
            )
            if unit_id is None:
                return (
                    f"Product '{product_record.get('name')}' has no stock unit; "
                    f"pass a unit. Available units: {_format_choices(units)}"
                )
            unit_choice = _lookup_by_id(int(unit_id), units, "unit")
        assert unit_choice is not None

        fields: dict[str, Any] = {
            "recipe_id": recipe_id,
            "product_id": product_id,
            "amount": amount,
            "qu_id": unit_choice[0],
            "only_check_single_unit_in_stock": 0,
            "not_check_stock_fulfillment": 0,
        }
        if note:
            fields["note"] = note
        result = await grocy.create_recipe_position(fields)
        position_id = result.get("created_object_id") if isinstance(result, dict) else None
        return (
            f"Added {product_record.get('name')} x{_num(amount)} "
            f"{unit_choice[1]} to recipe {recipe_id} "
            f"(position_id={position_id})."
        )

    @mcp.tool()
    async def grocy_update_recipe_ingredient(
        position_id: int,
        product: str | int | None = None,
        amount: float | None = None,
        unit: str | int | None = None,
        note: str | None = None,
    ) -> str:
        """Update one recipe ingredient position by position ID."""
        positions = await grocy.list_recipe_positions_raw()
        position = next(
            (row for row in positions if row.get("id") == position_id), None
        )
        if position is None:
            raise ValueError(f"Recipe ingredient position {position_id} not found")
        fields: dict[str, Any] = {}
        if amount is not None:
            if amount <= 0:
                raise ValueError("amount must be greater than 0")
            fields["amount"] = amount
        if product is not None:
            products = await grocy.list_products()
            matches = _matches(product, products)
            if len(matches) != 1:
                return (
                    f"Product '{product}' did not resolve to exactly one product. "
                    f"Use a product ID."
                )
            fields["product_id"] = int(matches[0]["id"])
        if unit is not None:
            unit_choice = _resolve_choice(
                unit, await grocy.list_quantity_units(), "unit"
            )
            if unit_choice is not None:
                fields["qu_id"] = unit_choice[0]
        if note is not None:
            fields["note"] = note
        if not fields:
            return "No fields to update."
        await grocy.update_recipe_position(position_id, fields)
        return f"Updated recipe ingredient position {position_id}."

    @mcp.tool()
    async def grocy_remove_recipe_ingredient(position_id: int) -> str:
        """Remove one ingredient position from a recipe."""
        await grocy.delete_recipe_position(position_id)
        return f"Removed recipe ingredient position {position_id}."

    @mcp.tool()
    async def grocy_create_quantity_unit(
        name: str,
        name_plural: str | None = None,
        description: str = "",
        dry_run: bool = False,
    ) -> str:
        """Create a Grocy quantity unit such as Cup or Tablespoon."""
        if not name.strip():
            raise ValueError("name is required")
        units = await grocy.list_quantity_units()
        duplicate = [
            unit
            for unit in units
            if str(unit.get("name") or "").strip().lower()
            == name.strip().lower()
        ]
        if duplicate:
            return (
                f"Quantity unit '{name}' already exists "
                f"(id={duplicate[0].get('id')})."
            )
        plural = name_plural or name
        if dry_run:
            return (
                f"Would create quantity unit: name={name}; "
                f"name_plural={plural}; description={description or '(none)'}"
            )
        result = await grocy.create_quantity_unit(
            {
                "name": name,
                "name_plural": plural,
                "description": description,
                "active": 1,
            }
        )
        unit_id = result.get("created_object_id") if isinstance(result, dict) else None
        return f"Created Grocy quantity unit {unit_id}: {name}."

    @mcp.tool()
    async def grocy_add_recipe_to_shopping_list(
        recipe_id: int,
        excluded_product_ids: list[int] | None = None,
    ) -> str:
        """Add a recipe's missing ingredients to the Grocy shopping list."""
        await grocy.add_recipe_to_shopping_list(recipe_id, excluded_product_ids)
        return f"Added missing ingredients for recipe {recipe_id} to the shopping list."

    @mcp.tool()
    async def grocy_consume_recipe(recipe_id: int) -> str:
        """Consume the ingredients for a recipe from Grocy stock."""
        await grocy.consume_recipe(recipe_id)
        return f"Consumed ingredients for recipe {recipe_id}."

    # -- tasks --------------------------------------------------------------

    @mcp.tool()
    async def grocy_list_tasks(
        include_done: bool = False,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> str:
        """List Grocy tasks, including prep reminders created for meal plans."""
        for label, value in (
            ("start_date", start_date),
            ("end_date", end_date),
        ):
            if value:
                try:
                    date.fromisoformat(value)
                except ValueError as exc:
                    raise ValueError(
                        f"{label} must be an ISO date (YYYY-MM-DD)"
                    ) from exc

        tasks = await grocy.list_tasks()
        if not include_done:
            tasks = [task for task in tasks if not int(task.get("done") or 0)]
        if start_date:
            tasks = [
                task for task in tasks if (task.get("due_date") or "") >= start_date
            ]
        if end_date:
            tasks = [
                task for task in tasks if (task.get("due_date") or "") <= end_date
            ]
        if not tasks:
            return "(no tasks)"

        tasks.sort(key=lambda task: (task.get("due_date") or "", task.get("id") or 0))
        lines: list[str] = []
        for task in tasks:
            state = "done" if int(task.get("done") or 0) else "open"
            details = [
                f"id={task.get('id')}",
                f"due={task.get('due_date')}",
            ]
            marker = _prep_marker_match(task.get("description"))
            if marker is not None:
                details.append(f"meal_plan={marker[0]}")
            lines.append(
                f"- [{state}] {task.get('name')} ({', '.join(details)})"
            )
        return "\n".join(lines)

    @mcp.tool()
    async def grocy_complete_task(task_id: int) -> str:
        """Mark one Grocy task as done (for example a meal-prep reminder)."""
        await grocy.complete_task(task_id)
        return f"Completed Grocy task {task_id}."

    @mcp.tool()
    async def grocy_schedule_meal_prep(
        meal_plan_id: int,
        force: bool = False,
    ) -> str:
        """Create Grocy tasks for a planned meal's recipe prep steps.

        Prep steps are stored on the recipe (grocy_create_recipe /
        grocy_update_recipe ``prep_steps``). Each task is due ``days_before``
        the meal day. Re-running returns existing tasks instead of creating
        duplicates; ``force=true`` replaces them, which is useful after
        changing the plan or the recipe's prep steps.
        """
        plan = await grocy.get_meal_plan(meal_plan_id)
        report = await schedule_prep_tasks(grocy, plan, force=force)
        if not report:
            return (
                f"Meal plan {meal_plan_id}: no prep tasks "
                "(not a recipe meal or the recipe has no prep steps)."
            )
        return f"Meal plan {meal_plan_id}: {report}"

    # -- meal plans ---------------------------------------------------------

    @mcp.tool()
    async def grocy_list_meal_plan_sections() -> str:
        """List Grocy meal plan sections (breakfast/lunch/dinner)."""
        sections = await grocy.list_meal_plan_sections()
        if not sections:
            return "(no meal plan sections)"
        lines = [
            f"- {s.get('name') or '(unnamed)'} (id={s.get('id')}, time={s.get('time_info')})"
            for s in sections
        ]
        return "\n".join(lines)

    @mcp.tool()
    async def grocy_list_meal_plans(
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> str:
        """List Grocy meal plans, optionally filtered by ISO date range."""
        plans = await grocy.list_meal_plans(start_date, end_date)
        if not plans:
            return "(no meal plans in range)"
        recipes = {r.get("id"): r.get("name") for r in await grocy.list_recipes()}
        products = {p.get("id"): p.get("name") for p in await grocy.list_products()}
        lines: list[str] = []
        for plan in plans:
            if plan.get("type") == "recipe":
                label = recipes.get(plan.get("recipe_id")) or (
                    f"recipe {plan.get('recipe_id')}"
                )
                detail = f"servings={plan.get('recipe_servings')}"
            else:
                label = products.get(plan.get("product_id")) or (
                    f"product {plan.get('product_id')}"
                )
                detail = f"amount={plan.get('product_amount')}"
            lines.append(
                f"- {plan.get('day')} {label} ({detail}, section_id={plan.get('section_id')}, "
                f"done={plan.get('done')}, id={plan.get('id')})"
            )
        return "\n".join(lines)

    @mcp.tool()
    async def grocy_create_meal_plan(
        day: str,
        meal_type: str = "recipe",
        recipe_id: int | None = None,
        product_id: int | None = None,
        recipe_servings: float = 1,
        product_amount: float = 0,
        product_qu_id: int | None = None,
        section_id: int | None = None,
        section: str | int | None = None,
        note: str | None = None,
        done: bool = False,
        schedule_prep: bool = True,
        allow_past_prep: bool = False,
    ) -> str:
        """Create one Grocy meal plan entry.

        ``meal_type`` is ``recipe`` or ``product``. Use
        grocy_list_meal_plan_sections to find a section ID, or pass
        ``section`` by name (for example ``breakfast``). Set ``done=True`` to
        create an entry that is already marked as eaten.

        ``schedule_prep`` (default true) creates Grocy tasks for the recipe's
        prep steps, such as soaking dal overnight. If the prep lead time has
        already passed, no plan is created unless ``allow_past_prep=true``.
        Use that only when the prep was already done; prep tasks are then
        skipped. Use grocy_schedule_meal_prep to refresh tasks later.
        """
        if meal_type not in {"recipe", "product"}:
            raise ValueError("meal_type must be 'recipe' or 'product'")
        if meal_type == "recipe" and recipe_id is None:
            raise ValueError("recipe_id is required for meal_type='recipe'")
        prep_note = ""
        if meal_type == "recipe" and not done:
            issue = await prep_issue_for_recipe(grocy, recipe_id, day)
            if issue is not None:
                if not allow_past_prep:
                    return (
                        f"{issue}\nNo meal plan was created. Choose another "
                        "recipe, or pass allow_past_prep=true if the prep was "
                        "already done."
                    )
                schedule_prep = False
                prep_note = (
                    " Prep was treated as already done; no prep tasks were "
                    "scheduled."
                )
        if section is not None:
            resolved_section = _resolve_choice(
                section,
                await grocy.list_meal_plan_sections(),
                "section",
            )
            if resolved_section is not None:
                section_id = resolved_section[0]
        fields: dict[str, Any] = {
            "day": day,
            "type": meal_type,
            "done": 1 if done else 0,
        }
        if meal_type == "recipe":
            if recipe_id is None:
                raise ValueError("recipe_id is required for meal_type='recipe'")
            fields["recipe_id"] = recipe_id
            fields["recipe_servings"] = recipe_servings
        else:
            if product_id is None:
                raise ValueError("product_id is required for meal_type='product'")
            fields["product_id"] = product_id
            fields["product_amount"] = product_amount
            if product_qu_id is not None:
                fields["product_qu_id"] = product_qu_id
        if section_id is not None:
            fields["section_id"] = section_id
        if note:
            fields["note"] = note
        result = await grocy.create_meal_plan(fields)
        new_id = result.get("created_object_id") if isinstance(result, dict) else None
        message = (
            f"Created meal plan on {day} ({meal_type}, done={done}): "
            f"meal_plan_id={new_id}{prep_note}"
        )
        if (
            schedule_prep
            and not done
            and new_id is not None
            and meal_type == "recipe"
        ):
            plan = {
                "id": int(new_id),
                "day": day,
                "type": meal_type,
                "recipe_id": recipe_id,
                "recipe_servings": recipe_servings,
                "section_id": section_id,
            }
            try:
                prep_report = await schedule_prep_tasks(grocy, plan)
            except Exception as exc:  # noqa: BLE001
                prep_report = f"Prep task scheduling failed: {exc}"
            if prep_report:
                message += f"\n{prep_report}"
        return message

    @mcp.tool()
    async def grocy_update_meal_plan(
        plan_id: int,
        day: str | None = None,
        meal_type: str | None = None,
        recipe_id: int | None = None,
        product_id: int | None = None,
        recipe_servings: float | None = None,
        product_amount: float | None = None,
        product_qu_id: int | None = None,
        section_id: int | None = None,
        note: str | None = None,
        done: bool | None = None,
        reschedule_prep: bool = True,
    ) -> str:
        """Update fields on an existing Grocy meal plan entry.

        When the day, meal type, recipe, or section changes,
        ``reschedule_prep`` (default true) replaces the plan's linked prep
        tasks so they match the new meal.
        """
        fields: dict[str, Any] = {}
        if day is not None:
            fields["day"] = day
        if meal_type is not None:
            if meal_type not in {"recipe", "product"}:
                raise ValueError("meal_type must be 'recipe' or 'product'")
            fields["type"] = meal_type
        if recipe_id is not None:
            fields["recipe_id"] = recipe_id
        if product_id is not None:
            fields["product_id"] = product_id
        if recipe_servings is not None:
            fields["recipe_servings"] = recipe_servings
        if product_amount is not None:
            fields["product_amount"] = product_amount
        if product_qu_id is not None:
            fields["product_qu_id"] = product_qu_id
        if section_id is not None:
            fields["section_id"] = section_id
        if note is not None:
            fields["note"] = note
        if done is not None:
            fields["done"] = 1 if done else 0
        if not fields:
            raise ValueError("provide at least one field to update")
        await grocy.update_meal_plan(plan_id, fields)

        message = f"Updated meal plan {plan_id}."
        schedule_changed = any(
            value is not None
            for value in (day, meal_type, recipe_id, section_id)
        )
        if reschedule_prep and done is None and schedule_changed:
            try:
                plan = await grocy.get_meal_plan(plan_id)
                prep_report = await schedule_prep_tasks(
                    grocy, plan, force=True
                )
                if prep_report:
                    message += f"\n{prep_report}"
            except Exception as exc:  # noqa: BLE001
                message += f"\nPrep task rescheduling failed: {exc}"
        return message

    @mcp.tool()
    async def grocy_delete_meal_plan(plan_id: int) -> str:
        """Delete a Grocy meal plan entry and its linked prep tasks."""
        await grocy.delete_meal_plan(plan_id)
        try:
            removed = await delete_prep_tasks(grocy, plan_id)
        except Exception as exc:  # noqa: BLE001
            return (
                f"Deleted meal plan {plan_id}, but removing its prep tasks "
                f"failed: {exc}"
            )
        suffix = f" Removed {removed} prep task(s)." if removed else ""
        return f"Deleted meal plan {plan_id}.{suffix}"

    @mcp.tool()
    async def grocy_log_meal(
        recipe: str | int | None = None,
        product: str | int | None = None,
        day: str | None = None,
        section: str | int | None = "breakfast",
        servings: float = 1,
        product_amount: float = 1,
        product_unit: str | int | None = None,
        force: bool = False,
        allow_placeholder: bool = False,
        dry_run: bool = False,
    ) -> str:
        """Log an eaten meal as a done Grocy meal-plan entry.

        Pass either ``recipe`` (a name or ID) or ``product`` (a name or ID).
        For a recipe, Grocy consumes the ingredients from stock, adds only the
        shortfall to the shopping list, and marks the meal-plan entry done.
        If the recipe is missing, has no ingredients, or a product cannot be
        resolved, the tool makes no changes and explains what is needed.
        ``allow_placeholder=true`` explicitly permits recording a recipe
        without ingredients. ``dry_run=true`` previews without writing.
        """
        if recipe is not None and product is not None:
            raise ValueError("Pass either recipe or product, not both.")
        if recipe is None and product is None:
            raise ValueError("Pass recipe or product.")
        if servings <= 0:
            raise ValueError("servings must be greater than 0")
        if product_amount <= 0:
            raise ValueError("product_amount must be greater than 0")

        day_value = day or date.today().isoformat()
        try:
            date.fromisoformat(day_value)
        except ValueError as exc:
            raise ValueError("day must be an ISO date (YYYY-MM-DD)") from exc

        sections = await grocy.list_meal_plan_sections()
        section_choice = (
            _resolve_choice(section, sections, "section")
            if section is not None
            else None
        )
        section_id = section_choice[0] if section_choice else None
        section_name = (
            section_choice[1]
            if section_choice
            else (str(section_id) if section_id is not None else "unspecified")
        )
        plans = await grocy.list_meal_plans(day_value, day_value)

        if recipe is not None:
            recipes = _normal_recipes(await grocy.list_recipes())
            recipe_record: dict[str, Any] | None = None
            placeholder_created = False

            if isinstance(recipe, int) or (
                isinstance(recipe, str) and recipe.strip().isdigit()
            ):
                recipe_id = int(recipe)
                recipe_record = next(
                    (row for row in recipes if row.get("id") == recipe_id), None
                )
                if recipe_record is None:
                    return (
                        f"Recipe id {recipe_id} not found. No changes were made. "
                        "Use grocy_find_recipe to search by name."
                    )
            else:
                matches = _matches(str(recipe), recipes)
                if not matches:
                    if not allow_placeholder:
                        return (
                            f"Recipe '{recipe}' not found. No changes were made.\n"
                            "Ask the user for the recipe's base servings and "
                            "ingredients, create it with grocy_create_recipe, then "
                            "call grocy_log_meal again. Use allow_placeholder=true "
                            "only when the user explicitly wants to record it "
                            "without ingredients.\n"
                            f"Existing recipes:\n{_recipe_choice_lines(recipes)}"
                        )
                    if dry_run:
                        return (
                            f"Would create placeholder recipe '{recipe}' and log "
                            f"it for {section_name} on {day_value}. No changes "
                            "were made."
                        )
                    created = await grocy.create_recipe(
                        {
                            "name": str(recipe).strip(),
                            "description": "Placeholder created by grocy_log_meal",
                            "base_servings": servings,
                            "desired_servings": servings,
                            "type": "normal",
                            "not_check_shoppinglist": 0,
                        }
                    )
                    new_id = (
                        created.get("created_object_id")
                        if isinstance(created, dict)
                        else None
                    )
                    if new_id is None:
                        raise RuntimeError("Grocy did not return a recipe id")
                    recipe_record = await grocy.get_recipe(int(new_id))
                    placeholder_created = True
                elif len(matches) > 1:
                    return (
                        f"Recipe '{recipe}' is ambiguous:\n"
                        f"{_recipe_choice_lines(matches)}\n"
                        "Ask the user which one, or call again with the recipe ID."
                    )
                else:
                    recipe_record = matches[0]

            assert recipe_record is not None
            recipe_id = int(recipe_record["id"])
            recipe_name = str(recipe_record.get("name") or recipe)
            prep_steps = _prep_steps_from_userfields(
                recipe_record.get("userfields")
            )
            prep_warning = _prep_warning(recipe_name, prep_steps)

            existing = _find_existing_plan(
                plans, section_id=section_id, recipe_id=recipe_id
            )
            if existing is not None and not force:
                return (
                    f"{recipe_name} already has a meal-plan entry for "
                    f"{section_name} on {day_value} "
                    f"(meal_plan_id={existing.get('id')}, "
                    f"done={existing.get('done')}). No changes were made. "
                    "Use force=true only to add a second entry."
                )

            recipe_positions = await grocy.list_recipe_positions(recipe_id)
            if not recipe_positions:
                if not allow_placeholder:
                    return (
                        f"Recipe '{recipe_name}' has no ingredient positions, so "
                        "stock cannot be consumed. No changes were made. Ask the "
                        "user for the ingredients and add them with "
                        "grocy_add_recipe_ingredient, then retry. Use "
                        "allow_placeholder=true only to record a meal without "
                        "ingredients."
                    )
                if dry_run:
                    return (
                        f"Would log '{recipe_name}' for {section_name} on "
                        f"{day_value} without stock or shopping-list changes "
                        "(recipe has no ingredients). No changes were made."
                    )
                result = await grocy.create_meal_plan(
                    {
                        "day": day_value,
                        "type": "recipe",
                        "recipe_id": recipe_id,
                        "recipe_servings": servings,
                        "done": 1,
                        **(
                            {"section_id": section_id}
                            if section_id is not None
                            else {}
                        ),
                    }
                )
                new_id = (
                    result.get("created_object_id")
                    if isinstance(result, dict)
                    else None
                )
                return (
                    f"Logged '{recipe_name}' for {section_name} on {day_value} "
                    f"(meal_plan_id={new_id}) without consuming stock because "
                    "the recipe has no ingredient positions."
                    + (f"\n{prep_warning}" if prep_warning else "")
                )

            base_servings = float(recipe_record.get("base_servings") or 1)
            desired_servings = float(
                recipe_record.get("desired_servings") or base_servings
            )
            factor = (
                servings / desired_servings
                if desired_servings
                else servings / base_servings
            )
            units = await grocy.list_quantity_units()

            if dry_run:
                preview_consumed: list[str] = []
                preview_shortfall: list[str] = []
                for pos in recipe_positions:
                    required = float(pos.get("recipe_amount") or 0) * factor
                    stock = float(pos.get("stock_amount") or 0)
                    available = min(required, stock)
                    missing = max(required - stock, 0)
                    name = str(pos.get("product_name") or "product")
                    unit = _unit_name(units, pos.get("qu_id"))
                    if available > 0:
                        preview_consumed.append(
                            f"{name} {_num(available)} {unit}"
                        )
                    if missing > 0:
                        preview_shortfall.append(
                            f"{name} {_num(missing)} {unit}"
                        )
                lines = [
                    f"Would log '{recipe_name}' for {section_name} on "
                    f"{day_value} (servings={_num(servings)}).",
                    "- Consume: "
                    + (
                        ", ".join(preview_consumed)
                        if preview_consumed
                        else "nothing (stock is empty)"
                    ),
                    "- Shopping-list shortfall: "
                    + (
                        ", ".join(preview_shortfall)
                        if preview_shortfall
                        else "none"
                    ),
                    "No changes were made.",
                ]
                if prep_warning:
                    lines.append(prep_warning)
                return "\n".join(lines)

            result = await grocy.create_meal_plan(
                {
                    "day": day_value,
                    "type": "recipe",
                    "recipe_id": recipe_id,
                    "recipe_servings": servings,
                    "done": 0,
                    **(
                        {"section_id": section_id}
                        if section_id is not None
                        else {}
                    ),
                }
            )
            plan_id_value = (
                result.get("created_object_id") if isinstance(result, dict) else None
            )
            if plan_id_value is None:
                raise RuntimeError("Grocy did not return a meal-plan id")
            plan_id = int(plan_id_value)

            shadow: dict[str, Any] | None = None
            for _ in range(6):
                shadow = await grocy.find_meal_plan_shadow(day_value, plan_id)
                if shadow is not None:
                    break
                await asyncio.sleep(0.2)
            if shadow is None:
                await grocy.delete_meal_plan(plan_id)
                raise RuntimeError(
                    "Grocy did not create the meal-plan shadow recipe; "
                    "the meal-plan entry was removed."
                )

            shadow_id = int(shadow["id"])
            shadow_positions = await grocy.list_recipe_positions(shadow_id)
            if not shadow_positions:
                if allow_placeholder:
                    await grocy.update_meal_plan(plan_id, {"done": 1})
                    return (
                        f"Logged '{recipe_name}' for {section_name} on "
                        f"{day_value} (meal_plan_id={plan_id}) without consuming "
                        "stock because the recipe has no ingredient positions."
                        + (f"\n{prep_warning}" if prep_warning else "")
                    )
                await grocy.delete_meal_plan(plan_id)
                return (
                    f"Recipe '{recipe_name}' produced no ingredient positions. "
                    "The meal-plan entry was removed. Add ingredients and retry."
                )

            consumed: list[str] = []
            shortfall: list[str] = []
            for pos in shadow_positions:
                required = float(pos.get("recipe_amount") or 0)
                stock = float(pos.get("stock_amount") or 0)
                available = min(required, stock)
                missing = max(required - stock, 0)
                name = str(pos.get("product_name") or "product")
                unit = _unit_name(units, pos.get("qu_id"))
                if available > 0:
                    consumed.append(f"{name} {_num(available)} {unit}")
                if missing > 0:
                    shortfall.append(f"{name} {_num(missing)} {unit}")

            if shortfall:
                try:
                    await grocy.add_recipe_to_shopping_list(shadow_id)
                except Exception as exc:
                    await grocy.delete_meal_plan(plan_id)
                    return (
                        "Could not add the ingredient shortfall to the shopping "
                        f"list: {exc}. The meal-plan entry was removed and no "
                        "stock was consumed."
                    )

            try:
                await grocy.consume_recipe(shadow_id)
            except Exception as exc:
                return (
                    f"Created meal plan {plan_id} for '{recipe_name}', but "
                    f"consuming ingredients failed: {exc}. The entry is left "
                    "pending (done=0). Check stock before retrying."
                )

            await grocy.update_meal_plan(plan_id, {"done": 1})
            lines = [
                f"Logged '{recipe_name}' for {section_name} on {day_value} "
                f"(meal_plan_id={plan_id}, servings={_num(servings)}).",
                "- Consumed: "
                + (
                    ", ".join(consumed)
                    if consumed
                    else "nothing (stock was empty)"
                ),
                "- Added to shopping list: "
                + (", ".join(shortfall) if shortfall else "no shortfall"),
            ]
            if placeholder_created:
                lines.append(
                    "Note: created a placeholder recipe with no ingredients."
                )
            if prep_warning:
                lines.append(prep_warning)
            return "\n".join(lines)

        # Product meal path.
        assert product is not None
        products = await grocy.list_products()
        matches = _matches(product, products)
        if not matches:
            return (
                f"Product '{product}' not found. No changes were made. Create it "
                "with grocy_create_product(name=..., unit=..., location=...), then "
                "retry."
            )
        if len(matches) > 1:
            names = ", ".join(
                f"{item.get('name')} (id={item.get('id')})" for item in matches
            )
            return (
                f"Product '{product}' is ambiguous: {names}. "
                "Ask the user which one, or call again with the product ID."
            )

        product_record = matches[0]
        product_id = int(product_record["id"])
        product_name = str(product_record.get("name") or product)
        units = await grocy.list_quantity_units()
        stock_unit_id = product_record.get("qu_id_stock") or product_record.get(
            "qu_id_purchase"
        )
        if stock_unit_id is None:
            raise ValueError(
                f"Product '{product_name}' has no stock unit configured"
            )
        if product_unit is not None:
            unit_choice = _resolve_choice(product_unit, units, "product unit")
            if unit_choice is None or unit_choice[0] != int(stock_unit_id):
                return (
                    f"Product '{product_name}' is stocked in "
                    f"{_unit_name(units, stock_unit_id)}. Pass that unit for "
                    "consumption, or convert the amount first."
                )
        else:
            unit_choice = _lookup_by_id(int(stock_unit_id), units, "product unit")

        existing = _find_existing_plan(
            plans, section_id=section_id, product_id=product_id
        )
        if existing is not None and not force:
            return (
                f"{product_name} already has a meal-plan entry for "
                f"{section_name} on {day_value} "
                f"(meal_plan_id={existing.get('id')}, "
                f"done={existing.get('done')}). No changes were made. "
                "Use force=true only to add a second entry."
            )

        stock_data = await grocy.get_stock(product_id)
        stock = _stock_amount(stock_data)
        available = min(product_amount, stock)
        missing = max(product_amount - stock, 0)
        unit_name = unit_choice[1] if unit_choice else _unit_name(units, stock_unit_id)

        if dry_run:
            return (
                f"Would log '{product_name}' for {section_name} on {day_value} "
                f"(amount={_num(product_amount)} {unit_name}).\n"
                f"- Consume: "
                + (
                    f"{_num(available)} {unit_name}"
                    if available > 0
                    else "nothing (stock is empty)"
                )
                + "\n- Shopping-list shortfall: "
                + (f"{_num(missing)} {unit_name}" if missing > 0 else "none")
                + "\nNo changes were made."
            )

        result = await grocy.create_meal_plan(
            {
                "day": day_value,
                "type": "product",
                "product_id": product_id,
                "product_amount": product_amount,
                "product_qu_id": int(stock_unit_id),
                "done": 0,
                **(
                    {"section_id": section_id}
                    if section_id is not None
                    else {}
                ),
            }
        )
        plan_id_value = (
            result.get("created_object_id") if isinstance(result, dict) else None
        )
        if plan_id_value is None:
            raise RuntimeError("Grocy did not return a meal-plan id")
        plan_id = int(plan_id_value)

        if missing > 0:
            try:
                await grocy.add_shopping_list_item(
                    product_id,
                    missing,
                    note=f"Shortfall for {day_value} {section_name}",
                )
            except Exception as exc:
                await grocy.delete_meal_plan(plan_id)
                return (
                    "Could not add the shortfall to the shopping list: "
                    f"{exc}. The meal-plan entry was removed."
                )

        if available > 0:
            try:
                await grocy.consume_stock(product_id, available)
            except Exception as exc:
                return (
                    f"Created meal plan {plan_id} for '{product_name}', but "
                    f"consuming stock failed: {exc}. The entry is left pending "
                    "(done=0). Check stock before retrying."
                )

        await grocy.update_meal_plan(plan_id, {"done": 1})
        return (
            f"Logged '{product_name}' for {section_name} on {day_value} "
            f"(meal_plan_id={plan_id}).\n"
            f"- Consumed: "
            + (
                f"{_num(available)} {unit_name}"
                if available > 0
                else "nothing (stock was empty)"
            )
            + "\n- Added to shopping list: "
            + (f"{_num(missing)} {unit_name}" if missing > 0 else "no shortfall")
        )
