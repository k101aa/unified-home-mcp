"""Blinkit tax invoice parser.

A Blinkit order arrives as several invoices merged into one PDF - one per
seller (Zomato Hyperpure for produce, Blink Commerce for packed goods) - all
sharing an order id. Each invoice repeats the same 14-column table:

    Sr | UPC | Item Description | MRP | Discount | Qty | Taxable Value |
    CGST% | CGST | SGST% | SGST | Cess% | Additional Cess | Total

Two things matter for accounting. The ``Total`` column is what was actually
paid for the line, tax included. And every item is followed by a
``Delivery and other charges`` row: fees are not goods, so they are kept
separate from the item price.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from unified_home_core.reconciliation import ReconciliationError, decimal_amount

import pdfplumber

ZERO = Decimal("0")
TIME_TOLERANCE = Decimal("0.01")

HSN_RE = re.compile(r"\(\s*HSN[\s-]*(\d+)\s*\)", re.I)
SIZE_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(kg|kgs|g|gm|gms|gram|grams|ml|l|ltr|litre|litres|pcs|pc|piece|pieces)\b",
    re.I,
)
# Packaging words that describe how it was sold, not what it is.
UNIT_TAG_RE = re.compile(
    r"\s*\((?:pack|packet|carton|punnet|bunch|cut|combo|bottle|can|jar|tray|box)\)\s*",
    re.I,
)

UNIT_ALIASES = {
    "kg": "kg", "kgs": "kg",
    "g": "g", "gm": "g", "gms": "g", "gram": "g", "grams": "g",
    "ml": "ml",
    "l": "l", "ltr": "l", "litre": "l", "litres": "l",
    "pc": "pc", "pcs": "pc", "piece": "pc", "pieces": "pc",
}


def money(value: str | None) -> Decimal:
    if value is None:
        return ZERO
    text = str(value).replace(",", "").strip()
    if text in {"", "-", "--"}:
        return ZERO
    try:
        amount = Decimal(text)
    except InvalidOperation as exc:
        raise ReconciliationError(f"Unparseable invoice amount: {value!r}") from exc
    if not amount.is_finite():
        raise ReconciliationError("Invoice amount must be finite")
    return amount


def flat(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


@dataclass
class Item:
    sr: str
    upc: str | None
    description: str
    name: str
    hsn: str | None
    size_qty: Decimal | None
    size_unit: str | None
    mrp: Decimal
    discount: Decimal
    qty: Decimal
    total: Decimal
    fee: Decimal = ZERO

    @property
    def size(self) -> str | None:
        if self.size_qty is None:
            return None
        return f"{self.size_qty.normalize():f} {self.size_unit}"


@dataclass
class Invoice:
    number: str
    seller: str
    order_id: str
    date: date | None
    items: list[Item] = field(default_factory=list)
    fees: Decimal = ZERO
    total: Decimal = ZERO
    tax: Decimal = ZERO

    @property
    def goods_total(self) -> Decimal:
        return sum((i.total for i in self.items), ZERO)

    @property
    def reconciles(self) -> bool:
        return abs(self.goods_total + self.fees - self.total) <= TIME_TOLERANCE


@dataclass
class Order:
    order_id: str
    date: date | None
    invoices: list[Invoice]
    source: str

    @property
    def items(self) -> list[Item]:
        return [item for invoice in self.invoices for item in invoice.items]

    @property
    def goods(self) -> Decimal:
        return sum((i.goods_total for i in self.invoices), ZERO)

    @property
    def fees(self) -> Decimal:
        return sum((i.fees for i in self.invoices), ZERO)

    @property
    def total(self) -> Decimal:
        return sum((i.total for i in self.invoices), ZERO)

    @property
    def reconciles(self) -> bool:
        return (
            all(i.reconciles for i in self.invoices)
            and abs(self.goods + self.fees - self.total) <= TIME_TOLERANCE
        )


def validate_order(order: Order) -> None:
    """Fail closed on missing identity, duplicate invoices or invalid totals."""
    if not order.order_id.strip() or order.date is None or not order.invoices:
        raise ReconciliationError("Invoice needs an order ID, date and invoice tables")
    numbers: set[str] = set()
    for invoice in order.invoices:
        if (invoice.order_id != order.order_id or invoice.date != order.date
                or not invoice.number or invoice.number in numbers):
            raise ReconciliationError("Mixed orders/dates or missing/duplicate invoice numbers")
        numbers.add(invoice.number)
        if not invoice.items:
            raise ReconciliationError("Invoice has no line items")
        for value in (invoice.total, invoice.fees, *(item.total for item in invoice.items)):
            if decimal_amount(value) < 0:
                raise ReconciliationError("Invoice amounts must be finite and non-negative")
        if invoice.total <= 0 or any(decimal_amount(item.qty) <= 0 for item in invoice.items):
            raise ReconciliationError("Invoice total and quantities must be positive")
        if not invoice.reconciles:
            raise ReconciliationError(
                f"Invoice {invoice.number} does not reconcile: goods {invoice.goods_total} "
                f"+ fees {invoice.fees} != total {invoice.total}"
            )
    if not order.reconciles:
        raise ReconciliationError("Order goods + fees do not equal the invoice totals")


def clean_name(description: str) -> str:
    """Drop the HSN code and packaging tag, keep brand, variant and pack size."""
    name = HSN_RE.sub(" ", description)
    name = UNIT_TAG_RE.sub(" ", name)
    name = re.sub(
        r"\s*[-–]?\s*(packet|pack|punnet|carton|bunch|combo)\s*$", "", name, flags=re.I
    )
    name = re.sub(r"\s+", " ", name).strip(" ,-")
    return name


def find_size(description: str) -> tuple[Decimal | None, str | None]:
    for match in SIZE_RE.finditer(description):
        unit = UNIT_ALIASES.get(match.group(2).lower())
        if unit:
            return Decimal(match.group(1)), unit
    return None, None


def _header_index(headers: list[str], *names: str) -> int | None:
    for index, header in enumerate(headers):
        for name in names:
            if header.startswith(name):
                return index
    return None


def _parse_table(table: list[list[str | None]]) -> Invoice | None:
    header_row = None
    columns: dict[str, int | None] = {}
    for index, row in enumerate(table):
        cells = [flat(c).lower() for c in row]
        if any(c == "item description" for c in cells):
            header_row = index
            columns = {
                "sr": _header_index(cells, "sr"),
                "upc": _header_index(cells, "upc"),
                "desc": _header_index(cells, "item description"),
                "mrp": _header_index(cells, "mrp"),
                "discount": _header_index(cells, "discou"),
                "qty": _header_index(cells, "qty"),
                "total": _header_index(cells, "total"),
            }
            break

    if header_row is None or columns["desc"] is None or columns["total"] is None:
        return None

    def cell(row: list[str | None], key: str) -> str:
        index = columns.get(key)
        if index is None or index >= len(row):
            return ""
        return flat(row[index])

    # Invoice metadata lives above the header, scattered across cells.
    seller = number = order_id = ""
    invoice_date: date | None = None
    for row in table[:header_row]:
        for raw in row:
            text = raw or ""
            if "Sold By / Seller" in text:
                lines = [l.strip() for l in text.splitlines() if l.strip()]
                if len(lines) > 1:
                    seller = lines[1]
            for pattern, target in (
                (r"Invoice Number\s*:\s*(\S+)", "number"),
                (r"Order Id\s*:\s*(\S+)", "order"),
                (r"Invoice Date\s*:\s*(\d{4}-\d{2}-\d{2})", "date"),
            ):
                found = re.search(pattern, text)
                if not found:
                    continue
                if target == "number":
                    number = found.group(1)
                elif target == "order":
                    order_id = found.group(1)
                else:
                    invoice_date = datetime.strptime(found.group(1), "%Y-%m-%d").date()

    invoice = Invoice(
        number=number,
        seller=seller,
        order_id=order_id,
        date=invoice_date,
    )
    previous: Item | None = None

    found_total = False
    for row in table[header_row + 1 :]:
        first = cell(row, "sr")
        description = cell(row, "desc")
        lowered = first.lower()

        if lowered.startswith("total"):
            invoice.total = money(cell(row, "total"))
            found_total = True
            break
        if not description:
            continue

        if lowered == "-" or description.lower().startswith("delivery and other charges"):
            fee = money(cell(row, "total"))
            invoice.fees += fee
            if previous is not None:
                previous.fee += fee
            continue

        if not first.isdigit():
            continue

        size_qty, size_unit = find_size(description)
        item = Item(
            sr=first,
            upc=cell(row, "upc").replace(" ", "") or None,
            description=description,
            name=clean_name(description),
            hsn=(HSN_RE.search(description).group(1) if HSN_RE.search(description) else None),
            size_qty=size_qty,
            size_unit=size_unit,
            mrp=money(cell(row, "mrp")),
            discount=money(cell(row, "discount")),
            qty=money(cell(row, "qty")),
            total=money(cell(row, "total")),
        )
        invoice.items.append(item)
        previous = item

    if not invoice.items:
        return None
    if not found_total:
        raise ReconciliationError("Invoice table has no printed total; cannot verify reconciliation")
    return invoice


def parse(path: str | Path) -> Order:
    source = Path(path)
    invoices: list[Invoice] = []

    with pdfplumber.open(str(source)) as pdf:
        for page in pdf.pages:
            for table in page.extract_tables():
                invoice = _parse_table(table)
                if invoice is not None:
                    invoices.append(invoice)

    if not invoices:
        raise ValueError(
            "no Blinkit invoice table found; this parser expects the 14-column "
            "Sr/UPC/Item Description/MRP/.../Total layout"
        )

    order_id = next((i.order_id for i in invoices if i.order_id), "")
    order_date = next((i.date for i in invoices if i.date), None)
    return Order(order_id=order_id, date=order_date, invoices=invoices, source=str(source))
