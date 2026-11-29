"""Tests for the gbbq -> action store -> factor track pipeline.

The gbbq reader and the gbbq file itself are external; tests that need them skip cleanly
when unavailable so the rest of the suite stays runnable elsewhere.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
FEED_DIR = HERE.parent / 'structured_feed'
sys.path.insert(0, str(FEED_DIR))

import build_factors  # noqa: E402
import ingest_gbbq  # noqa: E402

HAVE = ingest_gbbq.GBBQ.is_file()


def _reader_available() -> bool:
    try:
        import tdxgbbqckz  # noqa: F401
        return True
    except Exception:
        return False


class StoreTests(unittest.TestCase):
    @unittest.skipUnless(HAVE and _reader_available(), 'gbbq or reader unavailable')
    def test_store_matches_crosschecked_events(self):
        events = ingest_gbbq.parse_gbbq()
        self.assertEqual(len(events), 24)
        kinds = {}
        for e in events:
            kinds[e['kind']] = kinds.get(e['kind'], 0) + 1
        self.assertEqual(kinds, {'cash_dividend': 21, 'share_change': 3})
        keys = {(e['symbol'], e['ex_date']) for e in events}
        self.assertEqual(len(keys), len(events))

    @unittest.skipUnless(HAVE and _reader_available(), 'gbbq or reader unavailable')
    def test_known_reference_values(self):
        found = {(e['symbol'], e['ex_date']): e for e in ingest_gbbq.parse_gbbq()}
        self.assertEqual(Decimal(found['sh.510300', '2026-01-19']['cash_per_share']), Decimal('0.123'))
        self.assertEqual(Decimal(found['sh.512480', '2026-07-03']['share_ratio']), Decimal(2))
        self.assertEqual(Decimal(found['sh.512800', '2025-07-07']['share_ratio']), Decimal(2))
        delta = abs(Fraction(found['sh.516160', '2024-09-18']['share_ratio']) - Fraction(30912005, 100000000))
        self.assertLess(delta, Fraction(1, 10 ** 6))

    @unittest.skipUnless(HAVE and _reader_available(), 'gbbq or reader unavailable')
    def test_crosscheck_finds_no_differences(self):
        events = ingest_gbbq.parse_gbbq()
        check = ingest_gbbq.crosscheck(events, ingest_gbbq.load_feed())
        self.assertEqual(check['matched'], 24)
        self.assertEqual(check['differences'], [])
        self.assertEqual(check['only_in_gbbq'], [])
        self.assertEqual(check['only_in_feed'], [])

    @unittest.skipUnless(HAVE and _reader_available(), 'gbbq or reader unavailable')
    def test_rewriting_the_store_is_idempotent(self):
        events = ingest_gbbq.parse_gbbq()
        meta = {'gbbq_sha256': 'x', 'window': list(ingest_gbbq.WINDOW)}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'store.sqlite3'
            for _ in range(2):
                ingest_gbbq.write_store(events, path, meta)
                self.assertEqual(ingest_gbbq.read_store(path), ingest_gbbq.read_store(path))
            db = sqlite3.connect(path)
            try:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM corporate_actions').fetchone()[0], 24)
            finally:
                db.close()


class FactorMathTests(unittest.TestCase):
    def test_share_change_keeps_old_anchor(self):
        events = [{'symbol': 'SYN.A', 'ex_date': '2025-01-08', 'kind': 'share_change',
                   'cash_per_share': '0', 'share_ratio': '2'}]
        closes = {('SYN.A', '2025-01-06'): 10000, ('SYN.A', '2025-01-07'): 10000,
                  ('SYN.A', '2025-01-08'): 5000}
        built = build_factors.build(events, ['SYN.A'], ['2025-01-06', '2025-01-07', '2025-01-08'], closes)
        cumulative = built['cumulative']['SYN.A']
        self.assertEqual(Fraction(*cumulative['2025-01-07']), Fraction(1))
        self.assertEqual(Fraction(*cumulative['2025-01-08']), Fraction(2))
        adjusted = build_factors.adjusted('SYN.A', ['2025-01-06', '2025-01-07', '2025-01-08'],
                                          closes, built['cumulative'], '2025-01-06', '2025-01-08')
        self.assertEqual(Fraction(adjusted['2025-01-07']), Fraction(10))
        self.assertEqual(Fraction(adjusted['2025-01-08']), Fraction(10))

    def test_cash_dividend_factor_and_guard(self):
        events = [{'symbol': 'SYN.A', 'ex_date': '2025-01-08', 'kind': 'cash_dividend',
                   'cash_per_share': '1', 'share_ratio': '1'}]
        closes = {('SYN.A', '2025-01-07'): 10000, ('SYN.A', '2025-01-08'): 9000}
        built = build_factors.build(events, ['SYN.A'], ['2025-01-07', '2025-01-08'], closes)
        self.assertEqual(built['per_event'][0]['factor_ratio'], [10, 9])
        bad = [{'symbol': 'SYN.A', 'ex_date': '2025-01-08', 'kind': 'cash_dividend',
                'cash_per_share': '20', 'share_ratio': '1'}]
        with self.assertRaises(ValueError):
            build_factors.build(bad, ['SYN.A'], ['2025-01-07', '2025-01-08'], closes)

    def test_first_session_event_is_refused_instead_of_reading_the_last_day(self):
        events = [{'symbol': 'SYN.A', 'ex_date': '2025-01-06', 'kind': 'share_change',
                   'cash_per_share': '0', 'share_ratio': '2'}]
        sessions = ['2025-01-06', '2025-01-07']
        closes = {('SYN.A', s): 10000 for s in sessions}
        with self.assertRaises(ValueError):
            build_factors.build(events, ['SYN.A'], sessions, closes)

    def test_factor_only_applies_from_ex_date(self):
        events = [{'symbol': 'SYN.A', 'ex_date': '2025-01-09', 'kind': 'share_change',
                   'cash_per_share': '0', 'share_ratio': '2'}]
        sessions = ['2025-01-06', '2025-01-07', '2025-01-08', '2025-01-09']
        closes = {('SYN.A', s): 10000 for s in sessions}
        built = build_factors.build(events, ['SYN.A'], sessions, closes)
        cumulative = built['cumulative']['SYN.A']
        for day in sessions[:-1]:
            self.assertEqual(Fraction(*cumulative[day]), Fraction(1))
        self.assertEqual(Fraction(*cumulative[sessions[-1]]), Fraction(2))


if __name__ == '__main__':
    unittest.main()
