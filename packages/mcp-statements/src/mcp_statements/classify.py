"""Turn a bank row into an action, a merchant and a category.

Deterministic and auditable: an MCC table for what the network told us, and a
rule table for what it did not. Nothing here guesses at an amount.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path

DATA_DIR = Path(__file__).parent / "data"

MCC_RE = re.compile(r"/(\d{4})\s*$")
VPA_RE = re.compile(r"([A-Za-z0-9._\-]{3,}@[A-Za-z]{2,})")

# Material rows with no identifiable counterparty are worth a human look.
REVIEW_AMOUNT = Decimal("1000")
REVIEW_AMBIGUOUS_AMOUNT = Decimal("500")

DATA_FILES = ("mcc_map.json", "rules.json", "accounts.json")


def defaults() -> tuple[dict, dict]:
    mcc_map = json.loads((DATA_DIR / "mcc_map.json").read_text(encoding="utf-8"))
    rules = json.loads((DATA_DIR / "rules.json").read_text(encoding="utf-8"))
    return mcc_map, rules


def extract_mcc(particulars: str) -> str | None:
    match = MCC_RE.search(particulars)
    return match.group(1) if match else None


def extract_vpa(particulars: str) -> str | None:
    match = VPA_RE.search(particulars)
    return match.group(1).lower() if match else None


def find_merchant(particulars: str, vpa: str | None, merchants: list[dict]) -> str | None:
    haystack = f"{particulars} {vpa or ''}".lower()
    for entry in merchants:
        if entry["match"].lower() in haystack:
            return entry["name"]
    return None


def match_rule(particulars: str, vpa: str | None, rules: list[dict]) -> dict | None:
    lowered = particulars.lower()
    for rule in rules:
        if "vpa" in rule and (vpa or "") != rule["vpa"].lower():
            continue
        if rule["match"].lower() in lowered:
            return rule
    return None


def classify(
    particulars: str,
    withdrawal: Decimal,
    deposit: Decimal,
    *,
    mcc_map: dict,
    config: dict,
) -> dict:
    amount = withdrawal or deposit
    mcc = extract_mcc(particulars)
    vpa = extract_vpa(particulars)
    categories = mcc_map.get("categories", {})
    ambiguous = set(mcc_map.get("ambiguous", []))

    rule = match_rule(particulars, vpa, config.get("rules", []))
    brand = find_merchant(particulars, vpa, config.get("merchants", []))

    if rule:
        action = rule.get("action") or ("withdrawal" if withdrawal else "deposit")
        merchant = rule.get("merchant") or brand
        category = rule.get("category", "")
        counterparty = rule.get("counterparty")
        source = f"rule:{rule['id']}"
        status = "needs_review" if rule.get("confirm") else "proposed"
        note = rule.get("note", "")
    else:
        action = "withdrawal" if withdrawal else "deposit"
        merchant = brand
        category = categories.get(mcc or "", "")
        counterparty = None
        source = "mcc" if mcc in categories else "default"
        status = "proposed"
        note = ""

    if not merchant:
        merchant = vpa or None
    merchant_kind = "brand" if brand else ("person" if vpa else "unknown")
    if not category and action == "withdrawal":
        category = "Uncategorised"

    if status == "proposed":
        unnamed = merchant is None or merchant == vpa
        if amount >= REVIEW_AMOUNT and unnamed:
            status = "needs_review"
        elif mcc in ambiguous and amount >= REVIEW_AMBIGUOUS_AMOUNT:
            status = "needs_review"

    return {
        "mcc": mcc,
        "vpa": vpa,
        "merchant": merchant,
        "merchant_kind": merchant_kind,
        "category": category,
        "action": action,
        "counterparty": counterparty,
        "rule_source": source,
        "status": status,
        "note": note,
    }
