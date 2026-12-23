"""Photo-backed clothing purchases, with durable progress and safe retries.

The ledger is not a distributed transaction. A pending create whose response
was lost deliberately blocks retries until an operator inspects both services.
Keep the same ledger for every process using a given pair of backends.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastmcp import FastMCP
from mcp_firefly.client import FireflyClient
from mcp_wardrowbe.client import WardrowbeClient


def image_file(path: str) -> tuple[str, bytes, str]:
    source = Path(path).expanduser()
    if not source.is_file():
        raise ValueError("image_path must point to a local image file")
    with source.open("rb") as stream:
        image = stream.read(10 * 1024 * 1024 + 1)
    if len(image) > 10 * 1024 * 1024:
        raise ValueError("Image exceeds the 10 MiB upload limit")
    if image.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif image.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif image[:4] == b"RIFF" and image[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        raise ValueError("Image must be PNG, JPEG, or WebP (checked by file header)")
    return source.name, image, mime


class ClothingLedger:
    """Lazy SQLite store; compare-and-set stages prevent concurrent creates."""

    def __init__(self, path: str | Path | None = None) -> None:
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
        self.path = Path(
            path
            or os.environ.get("WARDROWBE_PURCHASE_LEDGER")
            or base / "unified-home" / "clothing.db"
        )

    def connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("""CREATE TABLE IF NOT EXISTS clothing (
            key TEXT PRIMARY KEY, payload TEXT NOT NULL,
            stage TEXT NOT NULL, transaction_id TEXT, journal_id TEXT,
            item_id TEXT, link TEXT UNIQUE, plan TEXT NOT NULL)""")
        conn.commit()
        return conn

    def get(self, key: str) -> dict[str, Any] | None:
        conn = self.connect()
        try:
            row = conn.execute("SELECT * FROM clothing WHERE key=?", (key,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def start(
        self, key: str, payload: str, link: str | None, plan: str
    ) -> dict[str, Any]:
        conn = self.connect()
        try:
            with conn:
                conn.execute(
                    "INSERT OR IGNORE INTO clothing(key,payload,stage,link,plan) VALUES(?,?,'ready',?,?)",
                    (key, payload, link, plan),
                )
                row = conn.execute(
                    "SELECT * FROM clothing WHERE key=?", (key,)
                ).fetchone()
                if row is None:
                    raise ValueError(
                        "This Firefly journal is already linked under another purchase key"
                    )
                if row["payload"] != payload:
                    raise ValueError(
                        "Purchase key already used with different arguments"
                    )
                if row["plan"] != plan:
                    raise ValueError(
                        "Referenced Firefly payment changed since the first attempt; inspect before resuming"
                    )
                return dict(row)
        finally:
            conn.close()

    def move(self, key: str, previous: str, stage: str, **fields: str) -> None:
        if set(fields) - {"transaction_id", "journal_id", "item_id", "link"}:
            raise ValueError("Invalid ledger field")
        conn = self.connect()
        try:
            with conn:
                assignments = ["stage=?"] + [f"{field}=?" for field in fields]
                changed = conn.execute(
                    f"UPDATE clothing SET {','.join(assignments)} WHERE key=? AND stage=?",
                    [stage, *fields.values(), key, previous],
                ).rowcount
                if changed != 1:
                    raise ValueError(
                        "Purchase already in progress; inspect purchase status before retrying"
                    )
        finally:
            conn.close()


def select_split(group: dict[str, Any], journal_id: str | None) -> dict[str, Any]:
    splits = group.get("attributes", {}).get("transactions", [])
    if journal_id:
        splits = [
            s for s in splits if str(s.get("transaction_journal_id")) == journal_id
        ]
    if len(splits) != 1:
        raise ValueError(
            "Select one Firefly split with firefly_journal_id; group is missing or ambiguous"
        )
    split = splits[0]
    if split.get("type") != "withdrawal":
        raise ValueError(
            "Clothing purchase must reference a withdrawal, not a deposit or transfer"
        )
    if not split.get("transaction_journal_id"):
        raise ValueError("Firefly response has no transaction_journal_id")
    return split


def register_clothing(
    mcp: FastMCP,
    wardrobe: WardrowbeClient,
    firefly: FireflyClient,
    ledger: ClothingLedger | None = None,
) -> None:
    ledger = ledger or ClothingLedger()

    def scope(identity: str) -> str:
        # Bind replay keys to backend pair AND wardrobe identity, not credentials.
        return json.dumps(
            [firefly.http.base_url, wardrobe.http.base_url, identity],
            separators=(",", ":"),
        )

    @mcp.tool()
    async def clothing_purchase_status(purchase_key: str) -> dict[str, Any]:
        """Read durable clothing purchase progress. Never returns tokens or image bytes.

        A *_pending stage means a create may have succeeded: do not change the
        key or delete the ledger to retry. Inspect the remote records first.
        """
        me = await wardrobe.get_me()
        row = ledger.get(scope(str(me["id"])) + ":" + purchase_key)
        if not row:
            return {"status": "not_found"}
        return {k: row[k] for k in ("stage", "transaction_id", "journal_id", "item_id")}

    @mcp.tool()
    async def log_clothing_purchase(
        purchase_key: str,
        image_path: str,
        name: str,
        firefly_transaction_id: str | None = None,
        firefly_journal_id: str | None = None,
        firefly_account_id: str | None = None,
        amount: str | None = None,
        purchase_date: str | None = None,
        currency_code: str | None = None,
        merchant: str | None = None,
        category_name: str = "Clothing",
        item_type: str | None = None,
        brand: str | None = None,
        skip_ai: bool = True,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Preview or log ONE photo-backed clothing purchase (default: preview).

        New purchase: supply account, amount, date, currency and merchant; creates
        a Firefly withdrawal then a wardrobe item. Statement/import path: supply
        firefly_transaction_id (plus journal id for a split group); reads the
        existing payment, NEVER posts it again. One selected split must cover
        exactly one item; do not use a multi-item receipt total as an item price.

        Use a stable purchase_key for retries. Steps are recorded in a local
        ledger; uncertain create outcomes block automatic retries. Metadata
        PATCH failures can be resumed using identical arguments and key. Price
        currency must equal WARDROWBE_CURRENCY, because wardrowbe has no currency
        field. No Grocy stock is changed. Set dry_run=false explicitly to write.
        image_path is on the MCP host, not the Docker host or browser device.
        """
        if not purchase_key.strip() or len(purchase_key) > 200:
            raise ValueError("purchase_key must contain 1-200 characters")
        if not name.strip() or len(name) > 100:
            raise ValueError("name must contain 1-100 characters")
        if item_type is not None and not 1 <= len(item_type) <= 50:
            raise ValueError("item_type must contain 1-50 characters")
        if brand is not None and len(brand) > 100:
            raise ValueError("brand exceeds 100 characters")
        raw = {
            "image_path": str(Path(image_path).expanduser().absolute()),
            "name": name,
            "firefly_transaction_id": firefly_transaction_id,
            "firefly_journal_id": firefly_journal_id,
            "firefly_account_id": firefly_account_id,
            "amount": amount,
            "purchase_date": purchase_date,
            "currency_code": currency_code,
            "merchant": merchant,
            "category_name": category_name,
            "item_type": item_type,
            "brand": brand,
            "skip_ai": skip_ai,
        }
        payload = json.dumps(raw, sort_keys=True)
        # Bind durable operations to the actual authenticated user, including
        # static-token deployments where WARDROWBE_EMAIL can be empty.
        identity = str((await wardrobe.get_me())["id"]) if not dry_run else "preview"
        namespace = scope(identity)
        key = namespace + ":" + purchase_key
        prior = ledger.get(key) if not dry_run and ledger.path.exists() else None
        if prior:
            if prior["payload"] != payload:
                raise ValueError("Purchase key already used with different arguments")
            if prior["stage"] == "complete":
                return {
                    "status": "already_complete",
                    **{
                        k: prior[k] for k in ("transaction_id", "journal_id", "item_id")
                    },
                }
            if prior["stage"].endswith("_pending"):
                return {
                    "status": "needs_inspection",
                    "stage": prior["stage"],
                    "message": "Create outcome uncertain/in progress. Inspect services; do not retry with a new key.",
                }

        filename, image, mime = image_file(image_path)
        configured_currency = wardrobe.settings.wardrowbe_currency.upper()
        tx_id = firefly_transaction_id or (prior or {}).get("transaction_id")
        split: dict[str, Any] | None = None
        if firefly_transaction_id:
            if any(
                x is not None
                for x in (
                    amount,
                    purchase_date,
                    currency_code,
                    merchant,
                    firefly_account_id,
                )
            ):
                raise ValueError(
                    "Existing transaction mode derives money/date/merchant; do not override them"
                )
            group = await firefly.get_transaction(
                quote(firefly_transaction_id, safe="")
            )
            split = select_split(group, firefly_journal_id)
            amount = str(split.get("amount", ""))
            purchase_date = str(split.get("date", ""))[:10]
            currency_code = str(split.get("currency_code", ""))
            merchant = split.get("destination_name")
        else:
            if firefly_journal_id:
                raise ValueError("firefly_journal_id requires firefly_transaction_id")
            if not all(
                (firefly_account_id, amount, purchase_date, currency_code, merchant)
            ):
                raise ValueError(
                    "New purchase requires account, amount, purchase_date, currency_code and merchant"
                )
        try:
            price = Decimal(str(amount))
        except InvalidOperation as exc:
            raise ValueError("amount must be a positive decimal string") from exc
        if not price.is_finite() or price <= 0:
            raise ValueError("amount must be positive and finite")
        day = date.fromisoformat(str(purchase_date)).isoformat()
        if str(currency_code).upper() != configured_currency:
            raise ValueError(
                "Purchase currency must equal WARDROWBE_CURRENCY; no FX conversion is performed"
            )
        if dry_run:
            return {
                "status": "preview",
                "writes": False,
                "firefly_action": "reuse"
                if firefly_transaction_id
                else "create_withdrawal",
                "amount": str(price),
                "currency": configured_currency,
                "purchase_date": day,
                "merchant": merchant,
                "name": name,
                "image": filename,
                "skip_ai": skip_ai,
            }

        link = (
            namespace + ":journal:" + str(split["transaction_journal_id"])
            if split
            else None
        )
        plan = json.dumps([str(price), day, str(currency_code).upper(), merchant])
        row = ledger.start(key, payload, link, plan)
        try:
            if row["stage"] == "ready":
                if not split:
                    ledger.move(key, "ready", "firefly_pending")
                    created = await firefly.create_withdrawal(
                        source_account_id=firefly_account_id,
                        amount=str(price),
                        description=name,
                        date=day,
                        currency_code=configured_currency,
                        destination_name=merchant,
                        category_name=category_name,
                        external_id="uhm-clothing:" + purchase_key,
                    )
                    tx_id = str(created["id"])
                    ledger.move(
                        key, "firefly_pending", "firefly_pending", transaction_id=tx_id
                    )
                    split = select_split(created, None)
                    previous = "firefly_pending"
                else:
                    previous = "ready"
                ledger.move(
                    key,
                    previous,
                    "paid",
                    transaction_id=str(tx_id),
                    journal_id=str(split["transaction_journal_id"]),
                    link=namespace + ":journal:" + str(split["transaction_journal_id"]),
                )
                row = ledger.get(key)
            if row["stage"] == "paid":
                ledger.move(key, "paid", "wardrobe_pending")
                marker = f"[uhm:firefly:{row['transaction_id']}:{row['journal_id']}]"
                item = await wardrobe.create_item(
                    filename,
                    image,
                    mime,
                    name=name,
                    type=item_type,
                    brand=brand,
                    notes=marker,
                    skip_ai=skip_ai,
                )
                ledger.move(
                    key, "wardrobe_pending", "metadata", item_id=str(item["id"])
                )
                row = ledger.get(key)
            if row["stage"] == "metadata":
                await wardrobe.update_item(
                    row["item_id"], purchase_price=str(price), purchase_date=day
                )
                ledger.move(key, "metadata", "complete")
            row = ledger.get(key)
            return {
                "status": row["stage"],
                **{k: row[k] for k in ("transaction_id", "journal_id", "item_id")},
            }
        except Exception as exc:  # noqa: BLE001 - report durable partial progress
            row = ledger.get(key)
            return {
                "status": "partial_failure",
                "stage": row["stage"],
                "transaction_id": row["transaction_id"],
                "item_id": row["item_id"],
                "error": str(exc),
                "message": "Use clothing_purchase_status with the same key. No rollback was attempted.",
            }
