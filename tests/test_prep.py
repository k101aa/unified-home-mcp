from __future__ import annotations

import unittest
from typing import Any

from mcp_grocy.tools import (
    _prep_steps_from_userfields,
    _prep_steps_payload,
    schedule_prep_tasks,
)
from mcp_grocy.models import PrepStep


class FakeGrocy:
    """Small in-memory stand-in for the Grocy client methods used by prep."""

    def __init__(self, recipe: dict[str, Any]) -> None:
        self.recipe = recipe
        self.tasks: list[dict[str, Any]] = []
        self.next_task_id = 1

    async def get_recipe(self, recipe_id: int) -> dict[str, Any]:
        assert recipe_id == self.recipe["id"]
        return self.recipe

    async def list_tasks(self) -> list[dict[str, Any]]:
        return [dict(task) for task in self.tasks]

    async def create_task(self, fields: dict[str, Any]) -> dict[str, Any]:
        task = dict(fields)
        task["id"] = self.next_task_id
        self.next_task_id += 1
        self.tasks.append(task)
        return {"created_object_id": str(task["id"])}

    async def delete_task(self, task_id: int) -> None:
        self.tasks = [task for task in self.tasks if task.get("id") != task_id]


class PrepStepTests(unittest.TestCase):
    def test_round_trip(self) -> None:
        steps = [
            PrepStep(
                label="Soak dal and chole overnight",
                days_before=1,
                note="Use plenty of water",
            ),
            PrepStep(label="Chop vegetables", days_before=0),
        ]
        payload = _prep_steps_payload(steps)
        parsed = _prep_steps_from_userfields({"prep": payload})
        self.assertEqual(parsed, steps)

    def test_malformed_values_are_ignored(self) -> None:
        self.assertEqual(_prep_steps_from_userfields(None), [])
        self.assertEqual(_prep_steps_from_userfields({"prep": "not json"}), [])
        self.assertEqual(
            _prep_steps_from_userfields({"prep": '{"steps": [{"label": ""}]}'}),
            [],
        )
        self.assertEqual(
            _prep_steps_from_userfields(
                {"prep": '{"steps": ["Soak overnight"]}'}
            ),
            [PrepStep(label="Soak overnight", days_before=1)],
        )


class SchedulePrepTests(unittest.IsolatedAsyncioTestCase):
    def make_grocy(self, steps: list[PrepStep]) -> FakeGrocy:
        recipe = {
            "id": 7,
            "name": "Dal Makhani",
            "userfields": {"prep": _prep_steps_payload(steps)},
        }
        return FakeGrocy(recipe)

    async def test_tasks_use_days_before_and_are_idempotent(self) -> None:
        grocy = self.make_grocy(
            [
                PrepStep(label="Soak dal overnight", days_before=1),
                PrepStep(label="Chop onions", days_before=0),
            ]
        )
        plan = {"id": 42, "day": "2026-10-26", "type": "recipe", "recipe_id": 7}

        report = await schedule_prep_tasks(grocy, plan)
        self.assertIn("Created prep task(s)", report)
        self.assertEqual(len(grocy.tasks), 2)
        due_dates = sorted(task["due_date"] for task in grocy.tasks)
        self.assertEqual(due_dates, ["2026-10-25", "2026-10-26"])
        self.assertTrue(
            all("[uhm:meal_plan:42:prep:" in task["description"] for task in grocy.tasks)
        )

        again = await schedule_prep_tasks(grocy, plan)
        self.assertIn("already existed", again)
        self.assertEqual(len(grocy.tasks), 2)

    async def test_force_replaces_tasks(self) -> None:
        grocy = self.make_grocy([PrepStep(label="Soak dal", days_before=1)])
        first_plan = {
            "id": 42,
            "day": "2026-10-26",
            "type": "recipe",
            "recipe_id": 7,
        }
        await schedule_prep_tasks(grocy, first_plan)
        old_ids = {task["id"] for task in grocy.tasks}

        new_plan = {**first_plan, "day": "2026-10-28"}
        await schedule_prep_tasks(grocy, new_plan, force=True)
        self.assertEqual(len(grocy.tasks), 1)
        self.assertNotIn(grocy.tasks[0]["id"], old_ids)
        self.assertEqual(grocy.tasks[0]["due_date"], "2026-10-27")

    async def test_non_recipe_plan_removes_linked_tasks(self) -> None:
        grocy = self.make_grocy([PrepStep(label="Soak dal", days_before=1)])
        recipe_plan = {
            "id": 42,
            "day": "2026-10-26",
            "type": "recipe",
            "recipe_id": 7,
        }
        await schedule_prep_tasks(grocy, recipe_plan)
        self.assertEqual(len(grocy.tasks), 1)

        report = await schedule_prep_tasks(
            grocy,
            {"id": 42, "day": "2026-10-26", "type": "product", "product_id": 1},
        )
        self.assertIn("removed 1 old prep task", report)
        self.assertEqual(grocy.tasks, [])

    async def test_no_prep_returns_no_report(self) -> None:
        grocy = self.make_grocy([])
        plan = {"id": 42, "day": "2026-10-26", "type": "recipe", "recipe_id": 7}
        report = await schedule_prep_tasks(grocy, plan)
        self.assertEqual(report, "")
        self.assertEqual(grocy.tasks, [])

    async def test_removing_prep_steps_removes_tasks(self) -> None:
        grocy = self.make_grocy([PrepStep(label="Soak dal", days_before=1)])
        plan = {"id": 42, "day": "2026-10-26", "type": "recipe", "recipe_id": 7}
        await schedule_prep_tasks(grocy, plan)
        grocy.recipe["userfields"] = {"prep": _prep_steps_payload([])}

        report = await schedule_prep_tasks(grocy, plan)
        self.assertIn("removed 1 old prep task", report)
        self.assertEqual(grocy.tasks, [])


if __name__ == "__main__":
    unittest.main()
