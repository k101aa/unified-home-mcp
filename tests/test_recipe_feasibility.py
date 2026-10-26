from __future__ import annotations

import unittest
from datetime import date, timedelta
from typing import Any

from fastmcp import FastMCP

from mcp_grocy.models import PrepStep
from mcp_grocy.tools import (
    _prep_lead_time_issue,
    _prep_required_days,
    _prep_steps_payload,
    _prep_summary,
    _recipe_choice_lines,
    register,
)


class FakeGrocy:
    def __init__(self, recipes: list[dict[str, Any]]) -> None:
        self.recipes = recipes
        self.created: list[dict[str, Any]] = []
        self.tasks: list[dict[str, Any]] = []

    async def list_recipes(self) -> list[dict[str, Any]]:
        return self.recipes

    async def list_tasks(self) -> list[dict[str, Any]]:
        return list(self.tasks)

    async def create_task(self, fields: dict[str, Any]) -> dict[str, Any]:
        task_id = len(self.tasks) + 1
        self.tasks.append({**fields, "id": task_id})
        return {"created_object_id": str(task_id)}

    async def get_recipe(self, recipe_id: int) -> dict[str, Any]:
        return next(recipe for recipe in self.recipes if recipe["id"] == recipe_id)

    async def list_meal_plan_sections(self) -> list[dict[str, Any]]:
        return []

    async def create_meal_plan(self, fields: dict[str, Any]) -> dict[str, Any]:
        self.created.append(fields)
        return {"created_object_id": "123"}


def recipe(
    recipe_id: int,
    name: str,
    steps: list[PrepStep] | None = None,
) -> dict[str, Any]:
    return {
        "id": recipe_id,
        "name": name,
        "type": "normal",
        "base_servings": 4,
        "userfields": {"prep": _prep_steps_payload(steps or [])},
    }


class PrepSummaryTests(unittest.TestCase):
    def test_summary_marks_missing_and_advance_prep(self) -> None:
        self.assertEqual(_prep_summary([]), "prep=none recorded")
        self.assertEqual(
            _prep_summary([PrepStep(label="Soak rajma overnight", days_before=1)]),
            "prep=1d before: Soak rajma overnight",
        )

    def test_required_days_uses_longest_step(self) -> None:
        steps = [
            PrepStep(label="Chop onions", days_before=0),
            PrepStep(label="Soak rajma overnight", days_before=1),
        ]
        self.assertEqual(_prep_required_days(steps), 1)
        self.assertEqual(_prep_required_days([]), 0)

    def test_lead_time_issue_compares_meal_and_reference_dates(self) -> None:
        steps = [PrepStep(label="Soak rajma overnight", days_before=1)]
        self.assertIn(
            "needs 1 day(s) of prep",
            _prep_lead_time_issue(
                steps, "2026-10-26", as_of=date(2026, 10, 26)
            )
            or "",
        )
        self.assertIsNone(
            _prep_lead_time_issue(
                steps, "2026-10-27", as_of=date(2026, 10, 26)
            )
        )

    def test_recipe_lines_include_prep(self) -> None:
        line = _recipe_choice_lines(
            [
                recipe(
                    14,
                    "Rajma",
                    [PrepStep(label="Soak rajma overnight", days_before=1)],
                )
            ]
        )
        self.assertIn("prep=1d before: Soak rajma overnight", line)


class FeasibleRecipeToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.mcp = FastMCP("test-grocy")
        self.fake = FakeGrocy(
            [
                recipe(1, "Paneer Bhurji"),
                recipe(
                    14,
                    "Rajma",
                    [PrepStep(label="Soak rajma overnight", days_before=1)],
                ),
            ]
        )
        register(self.mcp, self.fake)

    async def test_today_excludes_overnight_recipe(self) -> None:
        result = await self.mcp.call_tool(
            "grocy_list_feasible_recipes",
            {"meal_date": "2026-10-26", "as_of_date": "2026-10-26"},
        )
        text = result.content[0].text
        feasible, blocked = text.split("Blocked by prep lead time:", 1)
        self.assertIn("Paneer Bhurji", feasible)
        self.assertNotIn("Rajma", feasible)
        self.assertIn("Rajma", blocked)

    async def test_tomorrow_includes_overnight_recipe(self) -> None:
        result = await self.mcp.call_tool(
            "grocy_list_feasible_recipes",
            {"meal_date": "2026-10-27", "as_of_date": "2026-10-26"},
        )
        text = result.content[0].text
        feasible, blocked = text.split("Blocked by prep lead time:", 1)
        self.assertIn("Rajma", feasible)
        self.assertIn("(none)", blocked)

    async def test_blocked_section_can_be_hidden(self) -> None:
        result = await self.mcp.call_tool(
            "grocy_list_feasible_recipes",
            {
                "meal_date": "2026-10-26",
                "as_of_date": "2026-10-26",
                "include_blocked": False,
            },
        )
        self.assertNotIn("Blocked by prep lead time:", result.content[0].text)


class MealPlanPrepGuardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.mcp = FastMCP("test-grocy-guard")
        self.fake = FakeGrocy(
            [
                recipe(
                    14,
                    "Rajma",
                    [PrepStep(label="Soak rajma overnight", days_before=1)],
                )
            ]
        )
        register(self.mcp, self.fake)

    async def test_overnight_recipe_is_not_planned_for_today(self) -> None:
        result = await self.mcp.call_tool(
            "grocy_create_meal_plan",
            {"day": date.today().isoformat(), "recipe_id": 14},
        )
        self.assertIn("No meal plan was created", result.content[0].text)
        self.assertEqual(self.fake.created, [])

    async def test_allow_past_prep_skips_prep_tasks(self) -> None:
        result = await self.mcp.call_tool(
            "grocy_create_meal_plan",
            {
                "day": date.today().isoformat(),
                "recipe_id": 14,
                "allow_past_prep": True,
            },
        )
        self.assertIn("no prep tasks were scheduled", result.content[0].text)
        self.assertEqual(len(self.fake.created), 1)
        self.assertEqual(self.fake.tasks, [])

    async def test_schedule_prep_false_still_blocks_past_prep(self) -> None:
        result = await self.mcp.call_tool(
            "grocy_create_meal_plan",
            {
                "day": date.today().isoformat(),
                "recipe_id": 14,
                "schedule_prep": False,
            },
        )
        self.assertIn("No meal plan was created", result.content[0].text)
        self.assertEqual(self.fake.created, [])

    async def test_overnight_recipe_is_allowed_tomorrow(self) -> None:
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        result = await self.mcp.call_tool(
            "grocy_create_meal_plan",
            {"day": tomorrow, "recipe_id": 14},
        )
        self.assertIn("Created meal plan", result.content[0].text)
        self.assertIn("Created prep task(s)", result.content[0].text)
        self.assertEqual(len(self.fake.created), 1)
        self.assertEqual(len(self.fake.tasks), 1)
        self.assertEqual(self.fake.tasks[0]["due_date"], date.today().isoformat())


if __name__ == "__main__":
    unittest.main()
