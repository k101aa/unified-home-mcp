from __future__ import annotations

from pydantic import BaseModel, Field


class PrepStep(BaseModel):
    """One make-ahead step that belongs to a recipe.

    Grocy tasks only store a due date (no time), so ``days_before`` is the
    number of whole days before the planned meal day when the task becomes due.
    Use 1 for overnight soaking and 0 for same-day preparation.
    """

    label: str = Field(
        min_length=1,
        description=(
            "What to do, for example 'Soak dal and chole in water overnight'."
        ),
    )
    days_before: int = Field(
        default=1,
        ge=0,
        description=(
            "Days before the meal day when the prep task is due. "
            "1 = previous day (overnight), 0 = same day."
        ),
    )
    note: str | None = Field(
        default=None,
        description="Optional detail, such as water ratio or draining instructions.",
    )


class MealPlanEntry(BaseModel):
    """One meal to add to a Grocy meal plan."""

    day: str = Field(
        description="Weekday name (monday..sunday) or ISO date (YYYY-MM-DD)."
    )
    meal_type: str = Field(default="recipe", description="'recipe' or 'product'.")
    recipe_id: int | None = Field(
        default=None, description="Recipe ID for meal_type='recipe'."
    )
    product_id: int | None = Field(
        default=None, description="Product ID for meal_type='product'."
    )
    recipe_servings: float = Field(
        default=1, description="Servings for a recipe entry."
    )
    product_amount: float = Field(
        default=0, description="Amount for a product entry."
    )
    product_qu_id: int | None = Field(
        default=None, description="Quantity unit ID for a product entry."
    )
    section_id: int | None = Field(
        default=None, description="Meal plan section (breakfast/lunch/dinner)."
    )
    note: str | None = Field(default=None, description="Optional note.")


class RecipeIngredient(BaseModel):
    """One product line for a new or updated Grocy recipe."""

    product: str | int = Field(
        description="Existing product name or ID. Create missing products first."
    )
    amount: float = Field(gt=0, description="Amount used by the recipe.")
    unit: str | int | None = Field(
        default=None,
        description="Quantity unit name or ID. Defaults to the product's stock unit.",
    )
    note: str | None = Field(default=None, description="Optional ingredient note.")
