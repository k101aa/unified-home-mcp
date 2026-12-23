"""Local state for the invoice pipeline: aliases, config, and what was posted.

The ledger exists because Grocy has no external id on a stock entry. Firefly
can tell us whether the payment exists, but not whether the stock was already
added, so the order id is recorded here when an invoice is posted.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from pathlib import Path

DATA_DIR = Path(__file__).parent / "data"
DATA_FILES = ("aliases.json", "invoices.json", "packs.json")

SCHEMA = """
CREATE TABLE IF NOT EXISTS posted (
    order_id    TEXT PRIMARY KEY,
    posted_at   TEXT NOT NULL,
    firefly_id  TEXT,
    grocy_lines INTEGER NOT NULL DEFAULT 0,
    total       TEXT
);
CREATE TABLE IF NOT EXISTS posting (
    order_id TEXT PRIMARY KEY,
    firefly_id TEXT UNIQUE,
    started_at TEXT NOT NULL
);
"""


class InvoiceState:
    def __init__(self, data_dir: str | Path | None = None) -> None:
        if data_dir:
            self.root = Path(data_dir)
        else:
            base = os.environ.get("LOCALAPPDATA") or str(Path.home())
            self.root = Path(base) / "unified-home" / "invoices"
        self.root.mkdir(parents=True, exist_ok=True)
        for name in DATA_FILES:
            target = self.root / name
            if not target.exists():
                shutil.copyfile(DATA_DIR / name, target)
        self.conn = sqlite3.connect(self.root / "invoices.db")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def aliases(self) -> dict[str, str]:
        return json.loads((self.root / "aliases.json").read_text(encoding="utf-8"))

    def save_aliases(self, aliases: dict[str, str]) -> None:
        (self.root / "aliases.json").write_text(
            json.dumps(aliases, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    def config(self) -> dict:
        return json.loads((self.root / "invoices.json").read_text(encoding="utf-8"))

    def packs(self) -> dict[str, float]:
        """How many stock units one pack of a product contains."""
        path = self.root / "packs.json"
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))

    def save_packs(self, packs: dict[str, float]) -> None:
        (self.root / "packs.json").write_text(
            json.dumps(packs, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )

    def posted(self, order_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM posted WHERE order_id = ?", (order_id,)
        ).fetchone()

    def mark_posted(
        self, order_id: str, firefly_id: str | None, grocy_lines: int, total: str
    ) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO posted (order_id, posted_at, firefly_id, grocy_lines, total) "
            "VALUES (?, datetime('now'), ?, ?, ?)",
            (order_id, firefly_id, grocy_lines, total),
        )
        self.conn.execute("DELETE FROM posting WHERE order_id=?", (order_id,))
        self.conn.commit()

    def claim(self, order_id: str, firefly_id: str | None) -> None:
        """Reserve before side effects; failures remain blocked for inspection."""
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            if self.posted(order_id):
                raise ValueError("Order was already posted; refresh the preview")
            if firefly_id and self.conn.execute(
                "SELECT 1 FROM posted WHERE firefly_id=?", (firefly_id,)
            ).fetchone():
                raise ValueError("Matching payment is already linked to another invoice")
            try:
                self.conn.execute(
                    "INSERT INTO posting VALUES (?, ?, datetime('now'))", (order_id, firefly_id)
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("Invoice/payment is already in progress or has an uncertain outcome; inspect before retrying") from exc

    def in_progress(self, order_id: str) -> bool:
        return self.conn.execute("SELECT 1 FROM posting WHERE order_id=?", (order_id,)).fetchone() is not None

    def unmark(self, order_id: str) -> None:
        self.conn.execute("DELETE FROM posted WHERE order_id = ?", (order_id,))
        self.conn.commit()
