from __future__ import annotations

from typing import Any

from unified_home_core.config import ServiceSettings
from unified_home_core.errors import ServiceHTTPError
from unified_home_core.http import ServiceHTTP
from unified_home_core.urls import normalize_grocy_base_url


class GrocySettings(ServiceSettings):
    grocy_base_url: str = ""
    grocy_api_key: str = ""
    grocy_verify_ssl: bool = True
    grocy_ca_bundle: str = ""

    @property
    def verify(self) -> bool | str:
        return self.httpx_verify(self.grocy_verify_ssl, self.grocy_ca_bundle)


class GrocyClient:
    """Client for the Grocy REST API.

    Grocy 4.x exposes most entities with plural names (``products``,
    ``locations``, ...), while 3.x used singular names. The helpers below try
    the modern name first and fall back to the legacy name when Grocy reports
    that the entity is not exposed.
    """

    def __init__(self, settings: GrocySettings | None = None) -> None:
        self.settings = settings or GrocySettings()
        self.http = ServiceHTTP(
            service="Grocy",
            base_url=normalize_grocy_base_url(self.settings.grocy_base_url),
            headers={"GROCY-API-KEY": self.settings.grocy_api_key},
            verify=self.settings.verify,
        )
        self._recipe_prep_userfield_ready = False

    async def _object_request(
        self,
        method: str,
        entities: tuple[str, ...],
        *,
        suffix: str = "",
        json: dict[str, Any] | None = None,
    ) -> Any:
        last_error: ServiceHTTPError | None = None
        for entity in entities:
            try:
                return await self.http.request(
                    method,
                    f"/api/objects/{entity}{suffix}",
                    json=json,
                )
            except ServiceHTTPError as exc:
                if exc.status_code == 400 and "not exposed" in exc.detail:
                    last_error = exc
                    continue
                raise
        if last_error is not None:
            raise last_error
        raise RuntimeError("No entity candidates provided")

    async def _objects(self, entities: tuple[str, ...]) -> list[dict[str, Any]]:
        data = await self._object_request("GET", entities)
        if isinstance(data, dict):
            return data.get("_embedded", {}).get("objects", [])
        return data or []

    # -- system -------------------------------------------------------------

    async def get_system_info(self) -> dict[str, Any]:
        return await self.http.request("GET", "/api/system/info")

    # -- products -----------------------------------------------------------

    async def list_products(self) -> list[dict[str, Any]]:
        return await self._objects(("products", "product"))

    async def get_product(self, product_id: int) -> dict[str, Any]:
        return await self._object_request(
            "GET", ("products", "product"), suffix=f"/{product_id}"
        )

    async def create_product(self, fields: dict[str, Any]) -> dict[str, Any]:
        result = await self._object_request(
            "POST", ("products", "product"), json=fields
        )
        if isinstance(result, dict):
            return result
        return {"created_object_id": result}

    async def update_product(
        self, product_id: int, fields: dict[str, Any]
    ) -> None:
        await self._object_request(
            "PUT",
            ("products", "product"),
            suffix=f"/{product_id}",
            json=fields,
        )

    # -- reference data -----------------------------------------------------

    async def list_locations(self) -> list[dict[str, Any]]:
        return await self._objects(("locations", "location"))

    async def list_quantity_units(self) -> list[dict[str, Any]]:
        return await self._objects(("quantity_units", "quantity_unit"))

    async def list_product_groups(self) -> list[dict[str, Any]]:
        return await self._objects(("product_groups", "product_group"))

    async def list_shopping_locations(self) -> list[dict[str, Any]]:
        return await self._objects(
            ("shopping_locations", "shopping_location")
        )

    async def list_unit_conversions(self) -> list[dict[str, Any]]:
        return await self._objects(
            ("quantity_unit_conversions", "quantity_unit_conversion")
        )

    async def create_unit_conversion(
        self, fields: dict[str, Any]
    ) -> dict[str, Any]:
        result = await self._object_request(
            "POST",
            ("quantity_unit_conversions", "quantity_unit_conversion"),
            json=fields,
        )
        if isinstance(result, dict):
            return result
        return {"created_object_id": result}

    async def update_unit_conversion(
        self, conversion_id: int, fields: dict[str, Any]
    ) -> None:
        await self._object_request(
            "PUT",
            ("quantity_unit_conversions", "quantity_unit_conversion"),
            suffix=f"/{conversion_id}",
            json=fields,
        )

    # -- shopping list ------------------------------------------------------

    async def list_shopping_list(self) -> list[dict[str, Any]]:
        return await self._objects(("shopping_list",))

    async def add_shopping_list_item(
        self,
        product_id: int,
        amount: float = 1.0,
        note: str = "",
        list_id: int = 1,
    ) -> None:
        payload: dict[str, Any] = {
            "product_id": product_id,
            "product_amount": amount,
            "list_id": list_id,
        }
        if note:
            payload["note"] = note
        await self.http.request(
            "POST", "/api/stock/shoppinglist/add-product", json=payload
        )

    # -- stock --------------------------------------------------------------

    async def get_stock(self, product_id: int) -> dict[str, Any]:
        return await self.http.request("GET", f"/api/stock/products/{product_id}")

    async def add_stock(
        self,
        product_id: int,
        amount: float,
        best_before_date: str | None = None,
        price: float | None = None,
        purchased_date: str | None = None,
        location_id: int | None = None,
    ) -> None:
        payload: dict[str, Any] = {"amount": amount}
        if best_before_date:
            payload["best_before_date"] = best_before_date
        if price is not None:
            payload["price"] = price
        if purchased_date:
            payload["purchased_date"] = purchased_date
        if location_id is not None:
            payload["location_id"] = location_id
        await self.http.request(
            "POST",
            f"/api/stock/products/{product_id}/add",
            json=payload,
        )

    async def consume_stock(
        self,
        product_id: int,
        amount: float,
        spoiled: bool = False,
        location_id: int | None = None,
    ) -> None:
        payload: dict[str, Any] = {"amount": amount, "spoiled": spoiled}
        if location_id is not None:
            payload["location_id"] = location_id
        await self.http.request(
            "POST",
            f"/api/stock/products/{product_id}/consume",
            json=payload,
        )

    async def inventory_stock(
        self,
        product_id: int,
        new_amount: float,
        best_before_date: str | None = None,
        purchased_date: str | None = None,
        location_id: int | None = None,
        price: float | None = None,
    ) -> None:
        payload: dict[str, Any] = {"new_amount": new_amount}
        if best_before_date:
            payload["best_before_date"] = best_before_date
        if purchased_date:
            payload["purchased_date"] = purchased_date
        if location_id is not None:
            payload["location_id"] = location_id
        if price is not None:
            payload["price"] = price
        await self.http.request(
            "POST",
            f"/api/stock/products/{product_id}/inventory",
            json=payload,
        )

    # -- meal plans ---------------------------------------------------------

    async def list_meal_plans(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> list[dict[str, Any]]:
        plans = await self._objects(("meal_plan",))
        if start_date:
            plans = [p for p in plans if (p.get("day") or "") >= start_date]
        if end_date:
            plans = [p for p in plans if (p.get("day") or "") <= end_date]
        return plans

    async def list_meal_plan_sections(self) -> list[dict[str, Any]]:
        return await self._objects(("meal_plan_sections", "meal_plan_section"))

    async def get_meal_plan(self, plan_id: int) -> dict[str, Any]:
        return await self._object_request(
            "GET", ("meal_plan",), suffix=f"/{plan_id}"
        )

    async def create_meal_plan(self, fields: dict[str, Any]) -> dict[str, Any]:
        result = await self._object_request("POST", ("meal_plan",), json=fields)
        if isinstance(result, dict):
            return result
        return {"created_object_id": result}

    async def update_meal_plan(
        self, plan_id: int, fields: dict[str, Any]
    ) -> None:
        await self._object_request(
            "PUT", ("meal_plan",), suffix=f"/{plan_id}", json=fields
        )

    async def delete_meal_plan(self, plan_id: int) -> None:
        await self._object_request("DELETE", ("meal_plan",), suffix=f"/{plan_id}")

    # -- tasks --------------------------------------------------------------

    async def list_tasks(self) -> list[dict[str, Any]]:
        return await self._objects(("tasks", "task"))

    async def create_task(self, fields: dict[str, Any]) -> dict[str, Any]:
        result = await self._object_request("POST", ("tasks", "task"), json=fields)
        if isinstance(result, dict):
            return result
        return {"created_object_id": result}

    async def delete_task(self, task_id: int) -> None:
        await self._object_request(
            "DELETE", ("tasks", "task"), suffix=f"/{task_id}"
        )

    async def complete_task(self, task_id: int) -> None:
        await self.http.request(
            "POST", f"/api/tasks/{task_id}/complete", json={}
        )

    # -- userfields ---------------------------------------------------------

    async def list_userfields(self) -> list[dict[str, Any]]:
        return await self._objects(("userfields", "userfield"))

    async def create_userfield(self, fields: dict[str, Any]) -> dict[str, Any]:
        result = await self._object_request(
            "POST", ("userfields", "userfield"), json=fields
        )
        if isinstance(result, dict):
            return result
        return {"created_object_id": result}

    async def get_userfields(
        self, entity: str, object_id: int
    ) -> dict[str, Any]:
        data = await self.http.request(
            "GET", f"/api/userfields/{entity}/{object_id}"
        )
        return data if isinstance(data, dict) else {}

    async def set_userfields(
        self, entity: str, object_id: int, fields: dict[str, Any]
    ) -> None:
        await self.http.request(
            "PUT", f"/api/userfields/{entity}/{object_id}", json=fields
        )

    async def ensure_recipe_prep_userfield(self) -> None:
        """Create the ``recipes.prep`` text userfield if it does not exist.

        Grocy stores userfield definitions separately from the values, so a
        fresh instance has no ``prep`` field until it is created here (or by
        hand in the Grocy UI). Existing definitions are left untouched.
        """
        if self._recipe_prep_userfield_ready:
            return
        userfields = await self.list_userfields()
        exists = any(
            str(field.get("entity") or "") == "recipes"
            and str(field.get("name") or "") == "prep"
            for field in userfields
        )
        if not exists:
            try:
                await self.create_userfield(
                    {
                        "entity": "recipes",
                        "name": "prep",
                        "caption": "Prep steps",
                        "type": "text",
                    }
                )
            except ServiceHTTPError as exc:
                if exc.status_code != 400:
                    raise
                # A concurrent caller may have created it first.
                userfields = await self.list_userfields()
                if not any(
                    str(field.get("entity") or "") == "recipes"
                    and str(field.get("name") or "") == "prep"
                    for field in userfields
                ):
                    raise
        self._recipe_prep_userfield_ready = True

    # -- recipes ------------------------------------------------------------

    async def list_recipes(self) -> list[dict[str, Any]]:
        return await self._objects(("recipes", "recipe"))

    async def get_recipe(self, recipe_id: int) -> dict[str, Any]:
        return await self._object_request(
            "GET", ("recipes", "recipe"), suffix=f"/{recipe_id}"
        )

    async def list_recipe_positions(
        self, recipe_id: int | None = None
    ) -> list[dict[str, Any]]:
        positions = await self._objects(("recipes_pos_resolved",))
        if recipe_id is not None:
            positions = [p for p in positions if p.get("recipe_id") == recipe_id]
        return positions

    async def list_recipe_positions_raw(
        self, recipe_id: int | None = None
    ) -> list[dict[str, Any]]:
        positions = await self._objects(("recipes_pos",))
        if recipe_id is not None:
            positions = [p for p in positions if p.get("recipe_id") == recipe_id]
        return positions

    async def create_recipe(self, fields: dict[str, Any]) -> dict[str, Any]:
        result = await self._object_request("POST", ("recipes", "recipe"), json=fields)
        if isinstance(result, dict):
            return result
        return {"created_object_id": result}

    async def update_recipe(
        self, recipe_id: int, fields: dict[str, Any]
    ) -> None:
        await self._object_request(
            "PUT",
            ("recipes", "recipe"),
            suffix=f"/{recipe_id}",
            json=fields,
        )

    async def delete_recipe(self, recipe_id: int) -> None:
        await self._object_request(
            "DELETE", ("recipes", "recipe"), suffix=f"/{recipe_id}"
        )

    async def create_recipe_position(
        self, fields: dict[str, Any]
    ) -> dict[str, Any]:
        result = await self._object_request(
            "POST", ("recipes_pos", "recipe_pos"), json=fields
        )
        if isinstance(result, dict):
            return result
        return {"created_object_id": result}

    async def update_recipe_position(
        self, position_id: int, fields: dict[str, Any]
    ) -> None:
        await self._object_request(
            "PUT",
            ("recipes_pos", "recipe_pos"),
            suffix=f"/{position_id}",
            json=fields,
        )

    async def delete_recipe_position(self, position_id: int) -> None:
        await self._object_request(
            "DELETE", ("recipes_pos", "recipe_pos"), suffix=f"/{position_id}"
        )

    async def create_quantity_unit(self, fields: dict[str, Any]) -> dict[str, Any]:
        result = await self._object_request(
            "POST", ("quantity_units", "quantity_unit"), json=fields
        )
        if isinstance(result, dict):
            return result
        return {"created_object_id": result}

    async def find_meal_plan_shadow(
        self, day: str, plan_id: int
    ) -> dict[str, Any] | None:
        """Return the hidden meal-plan recipe Grocy creates for a plan entry."""
        name = f"{day}#{plan_id}"
        for recipe in await self.list_recipes():
            if (
                recipe.get("type") == "mealplan-shadow"
                and str(recipe.get("name") or "") == name
            ):
                return recipe
        return None

    async def remove_shopping_list_item(
        self, product_id: int, amount: float, list_id: int = 1
    ) -> None:
        await self.http.request(
            "POST",
            "/api/stock/shoppinglist/remove-product",
            json={
                "product_id": product_id,
                "product_amount": amount,
                "list_id": list_id,
            },
        )

    async def add_recipe_to_shopping_list(
        self,
        recipe_id: int,
        excluded_product_ids: list[int] | None = None,
    ) -> None:
        payload: dict[str, Any] = {}
        if excluded_product_ids:
            payload["excludedProductIds"] = excluded_product_ids
        await self.http.request(
            "POST",
            f"/api/recipes/{recipe_id}/add-not-fulfilled-products-to-shoppinglist",
            json=payload,
        )

    async def consume_recipe(self, recipe_id: int) -> None:
        await self.http.request("POST", f"/api/recipes/{recipe_id}/consume")
