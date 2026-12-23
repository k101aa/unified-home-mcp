"""Match invoice lines to Grocy products.

Blinkit writes English catalogue names; the Grocy catalogue here uses Hindi
vegetable names. So matching is name first, then an explicit alias table, then
a conservative fuzzy pass. Anything below that is left unmatched on purpose:
wrongly matched stock is worse than unmapped stock.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal
from difflib import SequenceMatcher

from .parser import Item

MASS = {"g": Decimal("1"), "kg": Decimal("1000")}
VOLUME = {"ml": Decimal("1"), "l": Decimal("1000")}


@dataclass
class Product:
    id: int
    name: str
    stock_unit: str
    location: str
    group: str


@dataclass
class Match:
    item: Item
    product: Product | None
    quantity: Decimal | None
    confidence: str
    note: str

    @property
    def ready(self) -> bool:
        return self.product is not None and self.quantity is not None


def normalize(text: str) -> str:
    text = text.lower()
    text = re.sub(r"\([^)]*\)", " ", text)
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def quantity_for(item: Item, stock_unit: str, pack_size: float | None = None) -> tuple[Decimal | None, str]:
    """Convert the line into the product's stock unit, or say why it can't."""
    unit = stock_unit.lower()

    if item.size_qty is not None and item.size_unit:
        size = item.size_qty * item.qty
        if item.size_unit in MASS and unit in {"gram", "g"}:
            return size * MASS[item.size_unit], ""
        if item.size_unit in MASS and unit in {"kilogram", "kg"}:
            return (size * MASS[item.size_unit]) / Decimal("1000"), ""
        if item.size_unit in VOLUME and unit in {"ml", "millilitre", "milliliter"}:
            return size * VOLUME[item.size_unit], ""
        if item.size_unit in VOLUME and unit in {"l", "litre", "liter"}:
            return (size * VOLUME[item.size_unit]) / Decimal("1000"), ""
        return None, f"line is {item.size}, stock unit is {stock_unit}"

    if pack_size is not None and unit in {"gram", "g"}:
        return item.qty * Decimal(str(pack_size)), ""

    if unit in {"piece", "pack", "pc", "unit"}:
        return item.qty, ""

    return None, f"stock unit is {stock_unit} but the line has no pack size"


def resolve(
    item: Item,
    products: list[Product],
    aliases: dict[str, str],
    packs: dict[str, float] | None = None,
) -> Match:
    packs = packs or {}
    needle = normalize(item.name)
    ordered = sorted(products, key=lambda p: len(p.name), reverse=True)

    for product in ordered:
        if normalize(product.name) and normalize(product.name) in needle:
            quantity, note = quantity_for(item, product.stock_unit, packs.get(product.name))
            return Match(item, product, quantity, "name", note)

    for alias, target in aliases.items():
        if re.search(rf"\b{re.escape(alias)}\b", needle):
            hit = next((p for p in products if p.name.lower() == target.lower()), None)
            if hit:
                quantity, note = quantity_for(item, hit.stock_unit, packs.get(hit.name))
                return Match(item, hit, quantity, "alias", note)

    best: tuple[float, Product | None] = (0.0, None)
    tokens = set(needle.split())
    for product in products:
        candidate = normalize(product.name)
        if not candidate:
            continue
        score = SequenceMatcher(None, needle, candidate).ratio()
        if tokens and set(candidate.split()).issubset(tokens):
            score = max(score, 0.8)
        if score > best[0]:
            best = (score, product)

    if best[1] is not None and best[0] >= 0.72:
        quantity, note = quantity_for(item, best[1].stock_unit, packs.get(best[1].name))
        return Match(item, best[1], quantity, f"fuzzy {best[0]:.2f}", note)

    return Match(item, None, None, "none", "no matching Grocy product")


def load_aliases(text: str) -> dict[str, str]:
    return dict(json.loads(text))
