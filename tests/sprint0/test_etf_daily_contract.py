"""Offline DATA-001 contract examples; no provider SDK or real market data."""

from decimal import Decimal, InvalidOperation
from itertools import product

import pytest

FIELDS = ("open", "high", "low", "close", "volume", "amount")
SYMBOLS = ("SYNTH-SH", "SYNTH-SZ")
SESSIONS = ("2025-01-02", "2025-01-03")


def inspect_sample(rows):
    """Report invalid rows and unobserved expected keys separately."""
    expected = set(product(SYMBOLS, SESSIONS))
    seen = set()
    issues = []
    for row in rows:
        key = (row["code"], row["date"])
        if key not in expected:
            issues.append((key, "outside_sample_calendar"))
            continue
        if key in seen:
            issues.append((key, "duplicate"))
            continue
        seen.add(key)
        if row.get("adjustflag") != "3":
            issues.append((key, "not_unadjusted"))
        try:
            values = [Decimal(row[field]) for field in FIELDS]
        except (InvalidOperation, KeyError, TypeError, ValueError):
            issues.append((key, "invalid_number"))
            continue
        if not all(value.is_finite() for value in values):
            issues.append((key, "invalid_number"))
            continue
        op, hi, lo, cl, volume, amount = values
        if not (0 < lo <= min(op, cl) <= max(op, cl) <= hi):
            issues.append((key, "invalid_ohlc"))
        if volume < 0 or amount < 0:
            issues.append((key, "negative_turnover"))
    return issues, sorted(expected - seen)


@pytest.fixture
def rows():
    return [
        dict(code=code, date=day, open="2", high="3", low="1", close="2.5",
             volume="0", amount="0", adjustflag="3")
        for code, day in product(SYMBOLS, SESSIONS)
    ]


def test_complete_sample_including_zero_activity(rows):
    assert inspect_sample(rows) == ([], [])


def test_missing_key_without_inferred_suspension(rows):
    assert inspect_sample(rows[:-1]) == ([], [(SYMBOLS[-1], SESSIONS[-1])])


def test_duplicate_and_unexpected_date(rows):
    extra = dict(rows[0], date="2025-01-04")
    assert inspect_sample([*rows, rows[0], extra]) == (
        [((SYMBOLS[0], SESSIONS[0]), "duplicate"),
         ((SYMBOLS[0], extra["date"]), "outside_sample_calendar")], []
    )


@pytest.mark.parametrize(("changes", "issue"), [
    ({"adjustflag": "2"}, "not_unadjusted"),
    ({"high": "2"}, "invalid_ohlc"),
    ({"volume": "-1"}, "negative_turnover"),
    ({"amount": "-1"}, "negative_turnover"),
    ({"amount": "NaN"}, "invalid_number"),
    ({"close": ""}, "invalid_number"),
])
def test_bad_rows_are_rejected_not_counted_as_missing(rows, changes, issue):
    rows[0].update(changes)
    assert inspect_sample(rows) == ([((SYMBOLS[0], SESSIONS[0]), issue)], [])
