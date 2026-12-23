"""Federal Bank statement parser.

Federal prints the column header once, on page 1, and continues the table on
later pages without repeating it. ``pdfplumber.extract_tables()`` treats each
page as its own table, so a header-keyed parser finds nothing after page 1.
This parser learns the column map from whichever page has a header and reuses
it for headerless pages.

Layout it was written against (openhtmltopdf output, Oct 2026):

    Date | Value Date | Particulars | Tran Type | Tran ID | Cheque Details |
    Withdrawals | Deposits | Balance | DR/CR

Amounts live in separate withdrawal/deposit columns; DR/CR only qualifies the
running balance.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pdfplumber

DATE_FORMATS = ("%d-%b-%Y", "%d/%m/%Y", "%d-%m-%Y", "%d/%b/%Y")

HEADER_KEYS: dict[str, tuple[str, ...]] = {
    "date": ("date",),
    "value_date": ("value date",),
    "particulars": ("particulars", "narration", "description", "details"),
    "tran_type": ("tran type", "transaction type"),
    "tran_id": ("tran id", "transaction id", "ref no", "reference"),
    "cheque": ("cheque details", "cheque", "chq"),
    "withdrawal": ("withdrawals", "withdrawal", "debit"),
    "deposit": ("deposits", "deposit", "credit"),
    "balance": ("balance",),
    "drcr": ("dr/cr", "cr/dr", "dr / cr", "cr / dr"),
}

_AMOUNT = re.compile(r"-?\d[\d,]*\.?\d*")
TOLERANCE = Decimal("0.01")


class PasswordError(RuntimeError):
    """The PDF is encrypted and the supplied password did not open it."""


def normalize(cell: str | None) -> str:
    """Collapse the newlines pdfplumber leaves inside wrapped cells."""
    return re.sub(r"\s+", " ", (cell or "")).strip()


def parse_amount(cell: str | None) -> Decimal:
    text = normalize(cell).replace(",", "")
    text = re.sub(r"(?i)\b(cr|dr)\b", "", text).strip()
    text = text.replace("\u20b9", "").strip()
    if not text or text in {"-", "--"}:
        return Decimal("0")
    if text.startswith("(") and text.endswith(")"):
        text = text[1:-1]
    try:
        amount = abs(Decimal(text))
    except InvalidOperation as exc:
        raise ValueError(f"Unparseable statement amount: {cell!r}") from exc
    if not amount.is_finite():
        raise ValueError("Statement amount must be finite")
    return amount


def parse_date(cell: str | None) -> date | None:
    text = normalize(cell)
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def match_column(cells: list[str], keywords: tuple[str, ...]) -> int | None:
    """Exact match wins, so 'value date' never steals the 'date' column."""
    for keyword in keywords:
        if keyword in cells:
            return cells.index(keyword)
    for index, cell in enumerate(cells):
        if any(keyword in cell for keyword in keywords):
            return index
    return None


def find_header(row: list[str | None]) -> dict[str, int] | None:
    cells = [normalize(c).lower() for c in row]
    col_map: dict[str, int] = {}
    for name, keywords in HEADER_KEYS.items():
        index = match_column(cells, keywords)
        if index is not None:
            col_map[name] = index
    if "date" in col_map and ("particulars" in col_map or "withdrawal" in col_map):
        return col_map
    return None


@dataclass
class Txn:
    date: date
    value_date: date | None
    particulars: str
    tran_type: str
    tran_id: str
    withdrawal: Decimal
    deposit: Decimal
    balance: Decimal | None


@dataclass
class PageStat:
    page: int
    tables: int
    header: bool
    kept: int
    skipped: int


@dataclass
class Result:
    opening: Decimal | None = None
    txns: list[Txn] = field(default_factory=list)
    pages: list[PageStat] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    last_page_text: str = ""

    @property
    def credits(self) -> Decimal:
        return sum((t.deposit for t in self.txns), Decimal("0"))

    @property
    def debits(self) -> Decimal:
        return sum((t.withdrawal for t in self.txns), Decimal("0"))

    @property
    def closing(self) -> Decimal | None:
        return self.txns[-1].balance if self.txns else None

    def chain_breaks(self) -> list[tuple[Txn, Decimal]]:
        """Rows whose balance does not follow from the previous row."""
        breaks: list[tuple[Txn, Decimal]] = []
        running = self.opening
        for txn in self.txns:
            if running is None or txn.balance is None:
                running = txn.balance if txn.balance is not None else running
                continue
            expected = running - txn.withdrawal + txn.deposit
            if abs(expected - txn.balance) > TOLERANCE:
                breaks.append((txn, expected))
            running = txn.balance
        return breaks

    def reconciliation(self) -> dict:
        """Independent arithmetic checks against the statement's own figures."""
        expected = None
        if self.opening is not None:
            expected = self.opening + self.credits - self.debits
        breaks = self.chain_breaks()
        arithmetic_ok = (
            expected is not None
            and self.closing is not None
            and abs(expected - self.closing) <= TOLERANCE
        )
        return {
            "rows": len(self.txns),
            "opening": str(self.opening) if self.opening is not None else None,
            "credits": f"{self.credits:.2f}",
            "debits": f"{self.debits:.2f}",
            "closing": f"{self.closing:.2f}" if self.closing is not None else None,
            "expected": f"{expected:.2f}" if expected is not None else None,
            "arithmetic_ok": arithmetic_ok,
            "chain_breaks": len(breaks),
            "reconciled": arithmetic_ok and not breaks and bool(self.txns)
            and all(t.balance is not None for t in self.txns) and not self.warnings,
            "period": (
                f"{self.txns[0].date.isoformat()}..{self.txns[-1].date.isoformat()}"
                if self.txns
                else None
            ),
        }


def parse_pdf(path: str | Path, password: str | None = None) -> Result:
    result = Result()
    col_map: dict[str, int] = {}
    previous: Txn | None = None

    try:
        pdf = pdfplumber.open(str(path), password=password or "")
    except Exception as exc:  # noqa: BLE001
        if _is_password_error(exc):
            raise PasswordError("the PDF is encrypted and the password did not open it") from exc
        raise

    with pdf:
        for page_no, page in enumerate(pdf.pages, start=1):
            tables = page.extract_tables()
            stat = PageStat(page=page_no, tables=len(tables), header=False, kept=0, skipped=0)

            for table in tables:
                for row in table:
                    if not row or not any(cell for cell in row):
                        continue

                    header = find_header(row)
                    if header is not None:
                        col_map = header
                        stat.header = True
                        continue

                    if not col_map:
                        stat.skipped += 1
                        continue

                    cells = [normalize(c) for c in row]

                    def cell(name: str, _cells=cells, _map=col_map) -> str:
                        index = _map.get(name)
                        return _cells[index] if index is not None and index < len(_cells) else ""

                    date_text = cell("date")
                    particulars = cell("particulars")
                    withdrawal = parse_amount(cell("withdrawal"))
                    deposit = parse_amount(cell("deposit"))
                    balance = parse_amount(cell("balance")) if cell("balance") else None
                    if balance is not None and cell("drcr").lower().startswith("dr"):
                        balance = -balance

                    if not date_text:
                        lowered = particulars.lower()
                        if "opening balance" in lowered and balance is not None:
                            result.opening = balance
                        elif particulars and previous is not None and not withdrawal and not deposit:
                            previous.particulars = f"{previous.particulars} {particulars}".strip()
                        else:
                            stat.skipped += 1
                        continue

                    txn_date = parse_date(date_text)
                    if txn_date is None:
                        stat.skipped += 1
                        if len(result.warnings) < 5:
                            result.warnings.append(f"page {page_no}: unparsed date {date_text!r}")
                        continue

                    if not withdrawal and not deposit:
                        stat.skipped += 1
                        if len(result.warnings) < 5:
                            result.warnings.append(
                                f"page {page_no}: row with no amount {cells[:3]}"
                            )
                        continue

                    txn = Txn(
                        date=txn_date,
                        value_date=parse_date(cell("value_date")),
                        particulars=particulars,
                        tran_type=cell("tran_type"),
                        tran_id=cell("tran_id"),
                        withdrawal=withdrawal,
                        deposit=deposit,
                        balance=balance,
                    )
                    result.txns.append(txn)
                    previous = txn
                    stat.kept += 1

            result.pages.append(stat)

        # Trailing summary block, if the statement prints one, read before the
        # document closes.
        result.last_page_text = (pdf.pages[-1].extract_text() or "").strip()

    return result


def _is_password_error(exc: BaseException, depth: int = 0) -> bool:
    """pdfminer's PDFPasswordIncorrect carries no message, so match by type."""
    if depth > 5:
        return False
    if type(exc).__name__ in {"PDFPasswordIncorrect", "PasswordIncorrect"}:
        return True
    for arg in getattr(exc, "args", ()):  # some wrappers nest the real error
        if isinstance(arg, BaseException) and _is_password_error(arg, depth + 1):
            return True
    cause = getattr(exc, "__cause__", None) or getattr(exc, "__context__", None)
    if isinstance(cause, BaseException):
        return _is_password_error(cause, depth + 1)
    return False
