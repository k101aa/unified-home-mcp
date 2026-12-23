from __future__ import annotations

import asyncio
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from fastmcp import FastMCP
from mcp_firefly.client import FireflyClient
from mcp_grocy.client import GrocyClient
from unified_home_core.reconciliation import (
    ReconciliationError, matches_payment, scan_payments, unique_payment,
)

from .match import Match, Product, resolve
from .parser import Order, parse, validate_order
from .state import InvoiceState


def _f(value: Decimal | str | None) -> str:
    try:
        return f"{Decimal(str(value)):,.2f}"
    except Exception:  # noqa: BLE001
        return str(value)


async def _catalogue(grocy: GrocyClient) -> list[Product]:
    products = await grocy.list_products()
    units = {u["id"]: u["name"] for u in await grocy.list_quantity_units()}
    locations = {l["id"]: l["name"] for l in await grocy.list_locations()}
    groups = {g["id"]: g["name"] for g in await grocy.list_product_groups()}
    return [
        Product(
            id=product["id"],
            name=product["name"],
            stock_unit=units.get(product.get("qu_id_stock"), "?"),
            location=locations.get(product.get("location_id"), "?"),
            group=groups.get(product.get("product_group_id"), "?"),
        )
        for product in products
    ]


async def _firefly_candidates(
    firefly: FireflyClient, order: Order, config: dict
) -> list[tuple[str, Decimal, str, str]]:
    validate_order(order)
    accounts = await firefly.list_accounts(account_type="asset")
    accounts = [a for a in accounts if a.get("attributes", {}).get("name") == config["source_account"]]
    if len(accounts) != 1:
        raise ReconciliationError("Configure one unambiguous source_account before reconciling the invoice")
    source_id = str(accounts[0]["id"])
    currency = config.get("currency_code", "INR")
    if str(accounts[0]["attributes"].get("currency_code") or "").upper() != currency.upper():
        raise ReconciliationError("Invoice currency differs from the source account currency")
    days = int(config.get("match_days", 2))
    if not 0 <= days <= 31:
        raise ReconciliationError("match_days must be between 0 and 31")
    start = (order.date - timedelta(days=days)).isoformat()
    end = (order.date + timedelta(days=days)).isoformat()
    payments = await scan_payments(firefly, start, end)
    reference = f"blinkit:{order.order_id}"
    exact = [p for p in payments if p.get("external_id") == reference]
    eligible = [p for p in payments if matches_payment(
        p, account_id=source_id, amount=order.total, currency=currency,
        when=order.date.isoformat(), days=days,
    )]
    if exact and (len(exact) != 1 or exact[0] not in eligible):
        raise ReconciliationError("Existing Blinkit order reference conflicts with invoice/account/amount/date/currency")
    # Never adopt another order's invoice just because its price/date match.
    eligible = [p for p in eligible if not str(p.get("external_id") or "").startswith("blinkit:")
                or p.get("external_id") == reference]
    match = unique_payment(exact or eligible)
    if match is None:
        return []
    return [(str(match.get("date"))[:10], Decimal(str(match["amount"])),
             match.get("description") or "", match["group_id"])]


def _report(order: Order, matches: list[Match], candidates, posted) -> str:
    lines = [
        f"order {order.order_id}   {order.date}   reconciled "
        f"{'yes' if order.reconciles else 'NO'}",
        f"  goods {_f(order.goods)}  fees {_f(order.fees)}  total {_f(order.total)}",
        f"  invoices {len(order.invoices)}: "
        + ", ".join(i.seller or i.number for i in order.invoices),
        "",
        "items",
        f"  {'#':<3}{'item':<34}{'qty':>4}{'total':>9}  {'grocy product':<18}{'stock':>8}",
    ]
    for match in matches:
        item = match.item
        product = match.product.name if match.product else "-"
        stock = (
            f"{match.quantity.normalize():f} {match.product.stock_unit}"
            if match.product and match.quantity is not None
            else "-"
        )
        lines.append(
            f"  {item.sr:<3}{item.name[:33]:<34}{item.qty:>4}{_f(item.total):>9}  "
            f"{product[:17]:<18}{stock:>8}"
        )

    unmatched = [m for m in matches if m.product is None]
    unquantified = [m for m in matches if m.product is not None and m.quantity is None]

    lines.append("")
    if unmatched:
        lines.append(f"needs a new Grocy product ({len(unmatched)}):")
        for m in unmatched:
            lines.append(f"  {m.item.name}  - {_f(m.item.total)}")
    if unquantified:
        lines.append(f"needs a pack size before stock can be added ({len(unquantified)}):")
        for m in unquantified:
            lines.append(
                f"  {m.item.name} -> {m.product.name} ({m.product.stock_unit}): {m.note}"
            )
    if not unmatched and not unquantified:
        lines.append("all items map to a product and a stock quantity")

    lines.append("")
    if posted:
        lines.append(f"already posted on {posted['posted_at']} - re-running is a no-op")
    elif candidates:
        lines.append("firefly: a matching payment already exists, so none would be created")
        for when, amount, description, tx_id in candidates:
            lines.append(f"  {when} {_f(amount):>9}  {description[:44]}  (id={tx_id})")
    else:
        lines.append("firefly: no matching payment found; posting would create one")
        lines.append(
            f"  {order.date}  {_f(order.total)}  Blinkit / Groceries  "
            f"external_id=blinkit:{order.order_id}"
        )
    return "\n".join(lines)


def register(
    mcp: FastMCP,
    state: InvoiceState,
    grocy: GrocyClient,
    firefly: FireflyClient,
) -> None:
    """Register invoice ingestion tools."""

    @mcp.tool()
    async def invoice_preview(path: str) -> str:
        """Parse a Blinkit invoice and show what would happen, without writing.

        Reports the line items, the goods-versus-fees split, which Grocy
        product each line maps to, the stock quantity that would be added, and
        whether the payment already exists in Firefly.

        Anything it cannot map is listed rather than guessed.
        """
        source = Path(path).expanduser()
        if not source.exists():
            return f"no such file: {source}"
        try:
            order = await asyncio.to_thread(parse, source)
            validate_order(order)
        except Exception as exc:  # noqa: BLE001
            return f"parse failed: {type(exc).__name__}: {exc}"

        config = state.config()
        products = await _catalogue(grocy)
        aliases = state.aliases()
        packs = state.packs()
        matches = [resolve(item, products, aliases, packs) for item in order.items]
        candidates = await _firefly_candidates(firefly, order, config)
        posted = state.posted(order.order_id)
        if posted and Decimal(posted["total"]) != order.total:
            return "cannot reconcile: this order ID was already posted with a different total"
        if state.in_progress(order.order_id):
            return _report(order, matches, candidates, posted) + "\nBLOCKED: prior attempt is in progress/uncertain; inspect services before retrying."
        return _report(order, matches, candidates, posted)

    @mcp.tool()
    async def invoice_post(path: str, confirm: bool = False) -> str:
        """Add an invoice's items to Grocy stock and settle it in Firefly.

        Refuses while any line is unmapped or lacks a stock quantity: adding
        the wrong amount to stock is worse than not adding it.

        Firefly is only written when no matching payment exists. If the bank
        statement already booked the payment, posting would double-count it,
        so the existing transaction is left alone.

        The order id is recorded, so re-running an invoice is a no-op.
        """
        source = Path(path).expanduser()
        if not source.exists():
            return f"no such file: {source}"

        order = await asyncio.to_thread(parse, source)
        validate_order(order)
        posted = state.posted(order.order_id)
        if posted and Decimal(posted["total"]) != order.total:
            return "cannot reconcile: this order ID was already posted with a different total"
        if posted:
            return f"order {order.order_id} was already posted; nothing to do"
        if state.in_progress(order.order_id):
            return "cannot post: invoice has an in-progress/uncertain prior attempt; inspect Grocy and Firefly before retrying"

        config = state.config()
        products = await _catalogue(grocy)
        aliases = state.aliases()
        packs = state.packs()
        matches = [resolve(item, products, aliases, packs) for item in order.items]
        blocked = [m for m in matches if not m.ready
                   or not m.quantity.is_finite() or m.quantity <= 0]
        if blocked:
            lines = [f"cannot post: {len(blocked)} of {len(matches)} line(s) unresolved"]
            for m in blocked:
                reason = (
                    "no product"
                    if m.product is None
                    else f"no stock quantity ({m.note})"
                )
                lines.append(f"  {m.item.name}: {reason}")
            return "\n".join(lines)

        candidates = await _firefly_candidates(firefly, order, config)
        if candidates:
            claimed = state.conn.execute(
                "SELECT order_id FROM posted WHERE firefly_id=? AND order_id!=?",
                (candidates[0][3], order.order_id),
            ).fetchone()
            if claimed:
                return "cannot post: matching payment is already linked to another invoice order"
        if not confirm:
            return _report(order, matches, candidates, None) + "\n\ndry run: nothing written."

        # Resolve the source account before touching stock, not afterwards.
        accounts = await firefly.list_accounts(account_type="asset")
        account = next((a for a in accounts if a["attributes"]["name"] == config["source_account"]), None)
        if account is None:
            raise ReconciliationError("Configured source account disappeared; nothing written")
        state.claim(order.order_id, candidates[0][3] if candidates else None)

        grocy_lines = 0
        for m in matches:
            await grocy.add_stock(
                m.product.id,
                float(m.quantity),
                best_before_date=None,
                price=float(m.item.total),
                purchased_date=order.date.isoformat() if order.date else None,
            )
            grocy_lines += 1

        firefly_id = None
        if candidates:
            firefly_id = candidates[0][3]
            firefly_note = f"matched existing transaction {firefly_id}"
        else:
            created = await firefly.create_withdrawal(
                source_account_id=str(account["id"]),
                amount=float(order.total),
                description=config["merchant"],
                category_name=config["category"],
                currency_code=config.get("currency_code", "INR"),
                date=order.date.isoformat() if order.date else None,
                external_id=f"blinkit:{order.order_id}",
                tags=[config.get("tag", "blinkit-invoice")],
                notes=f"order {order.order_id}; goods {order.goods}; fees {order.fees}",
            )
            firefly_id = str(created.get("id"))
            firefly_note = f"created transaction {firefly_id}"

        state.mark_posted(order.order_id, firefly_id, grocy_lines, str(order.total))
        return (
            f"order {order.order_id}: added {grocy_lines} Grocy line(s), "
            f"{firefly_note}, total {_f(order.total)}"
        )

    @mcp.tool()
    async def invoice_packs(
        action: str = "list",
        product: str | None = None,
        grams: float | None = None,
    ) -> str:
        """How many grams one pack of a product contains.

        Grocy stocks produce in grams, but Blinkit sells it by pack and the
        invoice does not print a weight. Set it once per product and later
        invoices convert the quantity automatically.
        """
        packs = state.packs()
        if action == "list":
            if not packs:
                return "no pack sizes set"
            return "\n".join(
                f"{name}: {size:g} g" for name, size in sorted(packs.items())
            )
        if action == "set":
            if not product or grams is None:
                return "set needs product and grams"
            packs[product] = grams
            state.save_packs(packs)
            return f"{product}: 1 pack = {grams:g} g"
        if action == "remove":
            if not product:
                return "remove needs product"
            packs.pop(product, None)
            state.save_packs(packs)
            return f"removed {product}"
        return f"unknown action {action!r}; use list, set or remove"

    @mcp.tool()
    async def invoice_aliases(action: str = "list", alias: str | None = None, product: str | None = None) -> str:
        """List or add invoice-term to Grocy-product aliases.

        Add one when an invoice keeps using a name Grocy spells differently,
        for example ``soya chunks`` -> ``Soya Chunks``.
        """
        aliases = state.aliases()
        if action == "list":
            return "\n".join(f"{k} -> {v}" for k, v in sorted(aliases.items()))
        if action == "add":
            if not alias or not product:
                return "add needs alias and product"
            aliases[alias.lower()] = product
            state.save_aliases(aliases)
            return f"alias added: {alias} -> {product}"
        return f"unknown action {action!r}; use list or add"
