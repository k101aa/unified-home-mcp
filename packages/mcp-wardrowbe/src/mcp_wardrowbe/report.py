from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Iterable

_MONEY_CHARS = re.compile(r"[^0-9.,+\-]")
_TWO_PLACES = Decimal("0.01")


def parse_price(value: Any) -> Decimal | None:
    """Parse a wardrowbe ``purchase_price`` into a non-negative Decimal.

    wardrowbe stores the field as text, so values may arrive as ``"2990.00"``,
    ``"2,990.00"`` or ``"INR 2,990.00"``. Anything unparseable is treated as
    "no price recorded" rather than zero.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        try:
            amount = Decimal(str(value))
        except InvalidOperation:
            return None
    else:
        text = _MONEY_CHARS.sub("", str(value).strip())
        if not text or text in {"-", "+", ".", ","}:
            return None
        if "," in text and "." in text:
            text = text.replace(",", "")
        elif "," in text:
            head, _, tail = text.rpartition(",")
            # "2,990" is thousands; "2990,00" is a decimal comma.
            text = f"{head}.{tail}" if len(tail) == 2 and head else text.replace(",", "")
        try:
            amount = Decimal(text)
        except InvalidOperation:
            return None
    if not amount.is_finite() or amount < 0:
        return None
    return amount


def cost_per_wear(price: Any, wear_count: Any) -> Decimal | None:
    """Return price / wears, or None when the item has not been worn."""
    amount = parse_price(price)
    try:
        wears = int(wear_count or 0)
    except (TypeError, ValueError):
        wears = 0
    if amount is None or wears <= 0:
        return None
    return (amount / Decimal(wears)).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class CostRow:
    item_id: str
    name: str
    item_type: str
    price: Decimal
    wears: int
    last_worn_at: str | None

    @property
    def cost(self) -> Decimal | None:
        return cost_per_wear(self.price, self.wears)


def _item_name(item: dict[str, Any]) -> str:
    for key in ("name", "subtype", "type"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return f"item {str(item.get('id', '?'))[:8]}"


def build_cost_rows(
    items: Iterable[dict[str, Any]],
    *,
    min_price: Decimal = Decimal("0"),
    include_never_worn: bool = True,
) -> list[CostRow]:
    """Build cost-per-wear rows from wardrowbe item payloads.

    Worn items are sorted by cost per wear (highest first), followed by
    never-worn items sorted by price (highest first). Items without a price,
    or below ``min_price``, are skipped.
    """
    rows: list[CostRow] = []
    for item in items:
        price = parse_price(item.get("purchase_price"))
        if price is None or price < min_price:
            continue
        try:
            wears = int(item.get("wear_count") or 0)
        except (TypeError, ValueError):
            wears = 0
        if wears <= 0 and not include_never_worn:
            continue
        rows.append(
            CostRow(
                item_id=str(item.get("id", "")),
                name=_item_name(item),
                item_type=str(item.get("type") or ""),
                price=price,
                wears=wears,
                last_worn_at=item.get("last_worn_at"),
            )
        )

    worn = [row for row in rows if row.wears > 0]
    never = [row for row in rows if row.wears == 0]
    worn.sort(key=lambda row: (row.cost or Decimal("0"), row.price), reverse=True)
    never.sort(key=lambda row: row.price, reverse=True)
    return worn + never


def never_worn_value(rows: Iterable[CostRow]) -> Decimal:
    return sum((row.price for row in rows if row.wears == 0), Decimal("0"))


def format_money(amount: Decimal | None, currency: str) -> str:
    if amount is None:
        return "-"
    return f"{currency} {amount:,.2f}"


def _date_delta(left: Any, right: Any) -> int | None:
    try:
        first = date.fromisoformat(str(left)[:10])
        second = date.fromisoformat(str(right)[:10])
    except (TypeError, ValueError):
        return None
    return abs((first - second).days)


def reconcile_spend(
    items: Iterable[dict[str, Any]],
    spends: Iterable[dict[str, Any]],
    *,
    amount_tolerance: Decimal = Decimal("0.01"),
    date_tolerance_days: int = 3,
) -> dict[str, Any]:
    """Match Firefly withdrawals to wardrobe purchases, one to one.

    A match needs the amount within ``amount_tolerance`` and the dates within
    ``date_tolerance_days``. An item with no ``purchase_date`` can still match
    on amount alone, but is considered after dated candidates. Returns matched
    pairs plus whichever side has no counterpart; nothing is written.
    """
    priced_items = [
        (item, price)
        for item in items
        if (price := parse_price(item.get("purchase_price"))) is not None
    ]
    valued_spends = [
        (spend, amount)
        for spend in spends
        if (amount := parse_price(spend.get("amount"))) is not None
    ]

    used: set[int] = set()
    matched: list[dict[str, Any]] = []
    unmatched_spends: list[dict[str, Any]] = []

    for spend, amount in valued_spends:
        candidates: list[tuple[bool, int, int]] = []
        for index, (item, price) in enumerate(priced_items):
            if index in used:
                continue
            if abs(price - amount) > amount_tolerance:
                continue
            delta = _date_delta(spend.get("date"), item.get("purchase_date"))
            if delta is not None and delta > date_tolerance_days:
                continue
            candidates.append((delta is None, delta or 0, index))
        if not candidates:
            unmatched_spends.append({"spend": spend, "amount": amount})
            continue
        _, _, index = min(candidates)
        item, price = priced_items[index]
        used.add(index)
        matched.append(
            {"spend": spend, "item": item, "amount": amount, "price": price}
        )

    unmatched_items = [
        {"item": item, "price": price}
        for index, (item, price) in enumerate(priced_items)
        if index not in used
    ]

    return {
        "matched": matched,
        "unmatched_spends": unmatched_spends,
        "unmatched_items": unmatched_items,
        "spend_total": sum((amount for _, amount in valued_spends), Decimal("0")),
        "item_total": sum((price for _, price in priced_items), Decimal("0")),
        "matched_total": sum(
            (entry["amount"] for entry in matched), Decimal("0")
        ),
    }
