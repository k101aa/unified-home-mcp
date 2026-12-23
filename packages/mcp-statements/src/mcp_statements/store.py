"""SQLite staging for statements.

One database for every statement, in a data directory the server owns, so that
"what did I import in October" has an answer independent of where the PDF was
saved. Rows carry their own status; a rebuild never overwrites a decision.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

from .classify import DATA_FILES, DATA_DIR
from .settings import StatementSettings

SCHEMA = """
CREATE TABLE IF NOT EXISTS statement (
    id            TEXT PRIMARY KEY,
    source        TEXT NOT NULL,
    account       TEXT NOT NULL,
    account_number TEXT,
    period_start  TEXT,
    period_end    TEXT,
    opening       TEXT,
    closing       TEXT,
    credits       TEXT,
    debits        TEXT,
    reconciled    INTEGER NOT NULL DEFAULT 0,
    imported_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS txn (
    external_id   TEXT PRIMARY KEY,
    statement_id  TEXT NOT NULL,
    seq           INTEGER NOT NULL,
    date          TEXT NOT NULL,
    value_date    TEXT,
    particulars   TEXT NOT NULL,
    tran_type     TEXT,
    tran_id       TEXT,
    withdrawal    TEXT NOT NULL DEFAULT '0',
    deposit       TEXT NOT NULL DEFAULT '0',
    balance       TEXT,
    mcc           TEXT,
    vpa           TEXT,
    merchant      TEXT,
    merchant_kind TEXT,
    category      TEXT,
    action        TEXT NOT NULL,
    counterparty  TEXT,
    rule_source   TEXT,
    status        TEXT NOT NULL DEFAULT 'proposed',
    firefly_id    TEXT,
    committed_at  TEXT,
    adopted       INTEGER NOT NULL DEFAULT 0,
    note          TEXT
);

CREATE INDEX IF NOT EXISTS txn_statement ON txn(statement_id);
CREATE INDEX IF NOT EXISTS txn_status ON txn(status);
"""


def money(value: Any) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    return Decimal(str(value))


class Store:
    def __init__(self, settings: StatementSettings | None = None) -> None:
        self.settings = settings or StatementSettings()
        self.settings.root.mkdir(parents=True, exist_ok=True)
        self._seed()
        self.conn = sqlite3.connect(self.settings.db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def _seed(self) -> None:
        """Copy the packaged defaults into the data directory once."""
        for name in DATA_FILES:
            target = self.settings.root / name
            if not target.exists():
                shutil.copyfile(DATA_DIR / name, target)

    # -- configuration ------------------------------------------------------

    def mcc_map(self) -> dict:
        return json.loads((self.settings.root / "mcc_map.json").read_text(encoding="utf-8"))

    def rules(self) -> dict:
        return json.loads((self.settings.root / "rules.json").read_text(encoding="utf-8"))

    def accounts(self) -> dict:
        return json.loads((self.settings.root / "accounts.json").read_text(encoding="utf-8"))

    def save_accounts(self, config: dict) -> None:
        (self.settings.root / "accounts.json").write_text(
            json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    def save_rules(self, config: dict) -> None:
        (self.settings.root / "rules.json").write_text(
            json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    # -- statements ---------------------------------------------------------

    def save_statement(self, statement: dict) -> None:
        self.conn.execute(
            """
            INSERT INTO statement
                (id, source, account, account_number, period_start, period_end,
                 opening, closing, credits, debits, reconciled, imported_at)
            VALUES
                (:id, :source, :account, :account_number, :period_start, :period_end,
                 :opening, :closing, :credits, :debits, :reconciled, datetime('now'))
            ON CONFLICT(id) DO UPDATE SET
                source = excluded.source,
                opening = excluded.opening,
                closing = excluded.closing,
                credits = excluded.credits,
                debits = excluded.debits,
                reconciled = excluded.reconciled
            """,
            statement,
        )
        self.conn.commit()

    def statement(self, statement_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM statement WHERE id = ?", (statement_id,)
        ).fetchone()

    def statements(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM statement ORDER BY period_start DESC"
        ).fetchall()

    # -- rows ---------------------------------------------------------------

    def _external_id(
        self, base: str, statement_id: str, account_number: str | None
    ) -> str:
        """Keep the bank reference, but never let two accounts share one.

        Federal's tran_id is unique inside an account, not globally, and
        Firefly's external_id is global. Only qualify when the bare reference
        is already taken by a different statement.
        """
        existing = self.conn.execute(
            "SELECT statement_id FROM txn WHERE external_id = ?", (base,)
        ).fetchone()
        if existing is None or existing["statement_id"] == statement_id:
            return base
        prefix = account_number or statement_id
        return f"{prefix}:{base}"

    def upsert_rows(
        self,
        statement_id: str,
        account_number: str | None,
        rows: Iterable[dict],
    ) -> dict[str, int]:
        inserted = updated = kept = 0
        for row in rows:
            base = row.get("tran_id") or f"{row['date']}-{row['seq']:03d}"
            external_id = self._external_id(base, statement_id, account_number)

            existing = self.conn.execute(
                "SELECT status FROM txn WHERE external_id = ?", (external_id,)
            ).fetchone()
            if existing and existing["status"] in {"resolved", "committed", "skipped"}:
                kept += 1
                continue

            values = {
                "external_id": external_id,
                "statement_id": statement_id,
                **row,
            }
            if existing:
                columns = ", ".join(f"{k} = :{k}" for k in values if k != "external_id")
                self.conn.execute(
                    f"UPDATE txn SET {columns} WHERE external_id = :external_id", values
                )
                updated += 1
            else:
                columns = ", ".join(values)
                placeholders = ", ".join(f":{k}" for k in values)
                self.conn.execute(
                    f"INSERT INTO txn ({columns}) VALUES ({placeholders})", values
                )
                inserted += 1
        self.conn.commit()
        return {"inserted": inserted, "updated": updated, "kept": kept}

    def row(self, external_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM txn WHERE external_id = ?", (external_id,)
        ).fetchone()

    def rows(self, statement_id: str | None = None, status: str | None = None) -> list[sqlite3.Row]:
        clauses, params = [], []
        if statement_id:
            clauses.append("statement_id = ?")
            params.append(statement_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return self.conn.execute(
            f"SELECT * FROM txn {where} ORDER BY seq", params
        ).fetchall()

    def pending(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM txn WHERE status IN ('proposed', 'resolved') "
            "AND action != 'skip' ORDER BY seq"
        ).fetchall()

    def review(self, statement_id: str | None = None, limit: int = 25) -> list[sqlite3.Row]:
        params: list[Any] = []
        clause = "status = 'needs_review'"
        if statement_id:
            clause += " AND statement_id = ?"
            params.append(statement_id)
        return self.conn.execute(
            f"SELECT * FROM txn WHERE {clause} ORDER BY seq LIMIT ?", (*params, limit)
        ).fetchall()

    def update(self, external_id: str, **fields: Any) -> sqlite3.Row:
        if not fields:
            raise ValueError("nothing to update")
        assignments = ", ".join(f"{k} = :{k}" for k in fields)
        self.conn.execute(
            f"UPDATE txn SET {assignments} WHERE external_id = :external_id",
            {**fields, "external_id": external_id},
        )
        self.conn.commit()
        row = self.row(external_id)
        assert row is not None
        return row

    def mark_committed(self, external_id: str, firefly_id: str, adopted: bool = False) -> None:
        self.conn.execute(
            "UPDATE txn SET status = 'committed', firefly_id = ?, adopted = ?, "
            "committed_at = datetime('now') WHERE external_id = ?",
            (firefly_id, 1 if adopted else 0, external_id),
        )
        self.conn.commit()

    def clear_committed(self, external_id: str) -> None:
        self.conn.execute(
            "UPDATE txn SET status = 'proposed', firefly_id = NULL, "
            "committed_at = NULL, adopted = 0 WHERE external_id = ?",
            (external_id,),
        )
        self.conn.commit()

    # -- reporting ----------------------------------------------------------

    def summary(self, statement_id: str | None = None) -> dict:
        rows = self.rows(statement_id)
        spend: dict[str, Decimal] = {}
        transfers: dict[str, Decimal] = {}
        income: dict[str, Decimal] = {}
        statuses: dict[str, int] = {}
        actions: dict[str, int] = {}
        debits = credits = Decimal("0")

        for row in rows:
            amount = money(row["withdrawal"]) or money(row["deposit"])
            debits += money(row["withdrawal"])
            credits += money(row["deposit"])
            statuses[row["status"]] = statuses.get(row["status"], 0) + 1
            actions[row["action"]] = actions.get(row["action"], 0) + 1
            name = row["merchant"] or row["vpa"] or "(unnamed)"
            if row["action"] == "transfer":
                transfers[name] = transfers.get(name, Decimal("0")) + amount
            elif row["action"] == "deposit":
                income[name] = income.get(name, Decimal("0")) + amount
            else:
                key = row["category"] or "Uncategorised"
                spend[key] = spend.get(key, Decimal("0")) + amount

        return {
            "rows": len(rows),
            "debits": debits,
            "credits": credits,
            "statuses": statuses,
            "actions": actions,
            "spend": spend,
            "transfers": transfers,
            "income": income,
            "committed": statuses.get("committed", 0),
        }
