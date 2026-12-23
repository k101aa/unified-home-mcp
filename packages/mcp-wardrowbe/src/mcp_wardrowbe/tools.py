from __future__ import annotations

import json
from typing import Any

from fastmcp import FastMCP

from .client import WardrowbeClient
from .report import format_money, parse_price


def _json(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, default=str)


def _currency(client: WardrowbeClient) -> str:
    return client.settings.wardrowbe_currency or "INR"


def _item_line(item: dict[str, Any], currency: str) -> str:
    price = parse_price(item.get("purchase_price"))
    parts = [
        f"- {item.get('name') or item.get('subtype') or item.get('type') or '(unnamed)'}",
        f"(id={item.get('id')}",
        f"type={item.get('type')}",
    ]
    if item.get("brand"):
        parts.append(f"brand={item.get('brand')}")
    if price is not None:
        parts.append(f"price={format_money(price, currency)}")
    parts.append(f"wears={int(item.get('wear_count') or 0)}")
    if item.get("status"):
        parts.append(f"status={item.get('status')}")
    return ", ".join(parts) + ")"


def register(mcp: FastMCP, wardrowbe: WardrowbeClient) -> None:
    """Register wardrowbe tools on the given FastMCP instance."""

    @mcp.tool()
    async def wardrowbe_connection_check() -> str:
        """Verify the wardrowbe URL, auth mode, and token.

        Safe to run first: it reads the public health/config endpoints, then
        the authenticated profile and item count. A failure names the step so a
        wrong URL, missing token, or non-dev instance is obvious.
        """
        base = wardrowbe.http.base_url or "(not configured)"
        lines = [f"Wardrowbe: {base}"]

        try:
            health = await wardrowbe.get_health()
            lines.append(f"  health: OK ({health})")
        except Exception as exc:  # noqa: BLE001
            lines.append(f"  health: FAILED - {exc}")

        try:
            config = await wardrowbe.get_auth_config()
            mode = (
                "dev"
                if config.get("dev_mode")
                else "oidc"
                if config.get("oidc", {}).get("enabled")
                else "forward-auth"
                if config.get("forward_auth")
                else "unknown"
            )
            lines.append(f"  auth mode: {mode}")
        except Exception as exc:  # noqa: BLE001
            lines.append(f"  auth mode: FAILED - {exc}")

        try:
            me = await wardrowbe.get_me()
            lines.append(
                f"  signed in: {me.get('display_name') or me.get('email')} "
                f"(id={me.get('id')})"
            )
        except Exception as exc:  # noqa: BLE001
            lines.append(f"  signed in: FAILED - {exc}")

        try:
            page = await wardrowbe.list_items(page_size=1)
            lines.append(f"  items: {page.get('total', 0)} visible")
        except Exception as exc:  # noqa: BLE001
            lines.append(f"  items: FAILED - {exc}")

        return "\n".join(lines)

    @mcp.tool()
    async def wardrowbe_list_items(
        item_type: str | None = None,
        status: str | None = None,
        search: str | None = None,
        favorite: bool | None = None,
        needs_wash: bool | None = None,
        is_archived: bool = False,
        sort_by: str | None = None,
        sort_order: str | None = None,
        page: int = 1,
        page_size: int = 25,
    ) -> str:
        """List wardrobe items with price, wear count, and status.

        ``item_type`` narrows by wardrobe type (top, bottom, shoes, ...).
        ``search`` matches name/brand. ``page_size`` is capped at 100.
        """
        data = await wardrowbe.list_items(
            item_type=item_type,
            status=status,
            search=search,
            favorite=favorite,
            needs_wash=needs_wash,
            is_archived=is_archived,
            sort_by=sort_by,
            sort_order=sort_order,
            page=max(1, page),
            page_size=max(1, min(page_size, 100)),
        )
        items = data.get("items", []) if isinstance(data, dict) else []
        if not items:
            return "(no items)"
        currency = _currency(wardrowbe)
        lines = [_item_line(item, currency) for item in items]
        total = data.get("total", len(items))
        start = (data.get("page", page) - 1) * data.get("page_size", page_size) + 1
        end = start + len(items) - 1
        lines.append(
            f"\nShowing {start}-{end} of {total} "
            f"(page {data.get('page', page)}"
            f"{', more' if data.get('has_more') else ''})"
        )
        return "\n".join(lines)

    @mcp.tool()
    async def wardrowbe_get_item(item_id: str) -> str:
        """Get one wardrobe item: price, purchase date, wears, and wash state."""
        item = await wardrowbe.get_item(item_id)
        currency = _currency(wardrowbe)
        price = parse_price(item.get("purchase_price"))
        lines = [
            f"{item.get('name') or '(unnamed)'} (id={item.get('id')})",
            f"  type       {item.get('type') or '-'}"
            + (f" / {item.get('subtype')}" if item.get("subtype") else ""),
            f"  brand      {item.get('brand') or '-'}",
            f"  colors     {', '.join(item.get('colors') or []) or '-'}",
            f"  price      {format_money(price, currency)}",
            f"  purchased  {item.get('purchase_date') or '-'}",
            f"  wears      {int(item.get('wear_count') or 0)}"
            + (
                f" (last {item.get('last_worn_at')[:10]})"
                if item.get("last_worn_at")
                else ""
            ),
            f"  wash       {item.get('wears_since_wash', 0)} since wash"
            + (", needs wash" if item.get("needs_wash") else ""),
            f"  status     {item.get('status') or '-'}"
            + (", archived" if item.get("is_archived") else ""),
            f"  tagging    {item.get('tagging_status') or '-'}",
        ]
        if item.get("notes"):
            lines.append(f"  notes      {item.get('notes')}")
        return "\n".join(lines)

    @mcp.tool()
    async def wardrowbe_wear_stats(item_id: str) -> str:
        """Get the wear history/statistics for one wardrobe item."""
        return _json(await wardrowbe.get_wear_stats(item_id))

    @mcp.tool()
    async def wardrowbe_list_item_types() -> str:
        """List the wardrobe item types the instance accepts."""
        types = await wardrowbe.get_item_types()
        if not types:
            return "(no types)"
        if isinstance(types, dict):
            types = [types]
        lines: list[str] = []
        for entry in types:
            if isinstance(entry, dict):
                name = entry.get("name") or entry.get("value") or entry.get("id")
                detail = entry.get("subtypes") or entry.get("subtype")
                lines.append(f"- {name}" + (f" ({detail})" if detail else ""))
            else:
                lines.append(f"- {entry}")
        return "\n".join(lines)

    @mcp.tool()
    async def wardrowbe_analytics(days: int = 365) -> str:
        """Summarise wardrobe size, wear activity, most/least worn, and insights."""
        data = await wardrowbe.get_analytics(days=max(1, days))
        stats = data.get("wardrobe", {}) if isinstance(data, dict) else {}
        lines = [
            f"Wardrobe: {stats.get('total_items', 0)} items, "
            f"{stats.get('total_outfits', 0)} outfits "
            f"({stats.get('outfits_this_week', 0)} this week)",
            f"Wears: {stats.get('total_wears', 0)}"
            + (
                f", acceptance {stats.get('acceptance_rate'):.0%}"
                if isinstance(stats.get("acceptance_rate"), (int, float))
                else ""
            )
            + (
                f", average rating {stats.get('average_rating'):.1f}"
                if isinstance(stats.get("average_rating"), (int, float))
                else ""
            ),
        ]

        def names(key: str) -> str:
            rows = data.get(key) or []
            labels = [
                row.get("name") or row.get("type") or str(row.get("id"))[:8]
                for row in rows
            ]
            return ", ".join(labels) if labels else "-"

        lines.append(f"Most worn: {names('most_worn')}")
        lines.append(f"Least worn: {names('least_worn')}")
        lines.append(f"Never worn: {names('never_worn')}")
        insights = data.get("insights") or []
        if insights:
            lines.append("Insights:")
            for insight in insights[:10]:
                if isinstance(insight, dict):
                    lines.append(f"- {insight.get('message') or insight.get('text') or insight}")
                else:
                    lines.append(f"- {insight}")
        return "\n".join(lines)
