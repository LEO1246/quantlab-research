"""Validate the public announcement coverage matrix and print a summary.

Re-runnable offline against the checked-in JSON: no network, no local market data.
"""

from __future__ import annotations

import json
import re
import sys
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
MATRIX = HERE / "coverage_matrix.json"
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
DECIMAL = re.compile(r"-?\d+(\.\d+)?")
EXPECTED_FUNDS = 13


def fail(message):
    raise SystemExit(f"coverage matrix invalid: {message}")


def main() -> int:
    data = json.loads(MATRIX.read_text(encoding="utf-8"))
    if data.get("schema") != "etf-evidence/public-coverage/v1":
        fail("schema mismatch")
    window = data.get("window", {})
    if window.get("precision") != "date-only":
        fail("window precision must be date-only")
    for key in ("first", "last"):
        if not DATE.fullmatch(window.get(key, "")):
            fail(f"window.{key} must be a date")
    funds = data.get("funds")
    if not isinstance(funds, list) or len(funds) != EXPECTED_FUNDS:
        fail(f"expected {EXPECTED_FUNDS} funds, got {len(funds) if isinstance(funds, list) else 'none'}")
    seen = set()
    actions = statements = 0
    unknown = []
    for fund in funds:
        code = fund.get("code")
        if not code or code in seen:
            fail(f"duplicate or missing fund code: {code}")
        seen.add(code)
        for field in ("name", "layer", "coverage", "gaps"):
            if field not in fund:
                fail(f"{code} missing {field}")
        if fund["layer"] not in ("dividend", "industry"):
            fail(f"{code} unexpected layer")
        for action in fund.get("actions", []):
            if action.get("type") not in ("cash_dividend", "split"):
                fail(f"{code} bad action type")
            if action.get("time_precision") != "date-only":
                fail(f"{code} action must declare date-only precision")
            if not str(action.get("source_url", "")).startswith("http"):
                fail(f"{code} action missing a public source url")
            if action["type"] == "cash_dividend":
                if not DECIMAL.fullmatch(str(action.get("amount_per_10_units"))):
                    fail(f"{code} dividend amount must be decimal")
                for date_field in ("announce_date", "record_date", "ex_date", "pay_date"):
                    if not DATE.fullmatch(str(action.get(date_field))):
                        fail(f"{code} dividend missing {date_field}")
            else:
                if not re.fullmatch(r"\d+:\d+(\.\d+)?", str(action.get("split_ratio"))):
                    fail(f"{code} split ratio malformed")
            if action.get("version") != 1:
                fail(f"{code} action version must be declared")
            actions += 1
        for statement in fund.get("statements", []):
            if not str(statement.get("source_url", "")).startswith("http"):
                fail(f"{code} statement missing a public source url")
            if statement.get("source_type") != "official_report":
                fail(f"{code} statements must cite official reports")
            statements += 1
        coverage = fund["coverage"]
        for kind in ("cash_dividend", "split"):
            value = coverage.get(kind)
            if value is None:
                fail(f"{code} coverage.{kind} is missing")
            if value in ("unknown",):
                unknown.append(f"{code}:{kind}")
        for gap in fund["gaps"]:
            if not isinstance(gap, str) or not gap.strip():
                fail(f"{code} has an empty gap note")
        for action in fund.get("actions", []):
            if action["type"] == "cash_dividend" and "covered" not in coverage["cash_dividend"] \
                    and "partial" not in coverage["cash_dividend"] \
                    and "hit" not in coverage["cash_dividend"]:
                fail(f"{code} has a cash action but coverage says {coverage['cash_dividend']}")
    print(json.dumps({"funds": len(funds), "actions": actions, "statements": statements,
                      "unknown_fields": len(unknown), "unknown": unknown}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
