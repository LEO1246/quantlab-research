"""Tests for the Phase 4 OOS seal: split correctness, encryption, meta hygiene, audit log."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import oos_seal  # noqa: E402


def sample_payload(sessions: list[str]) -> dict:
    symbols = ['sh.510300', 'sh.512800']
    prices = {(s, d): [1000 + i, 1010 + i, 990 + i, 1005 + i] for s in symbols
              for i, d in enumerate(sessions)}
    factors = {(s, d): ('1', '1') for s in symbols for d in sessions}
    actions = [('sh.512800', sessions[-1], 'share_change', '0', '2', 11)]
    return {'sessions': sessions, 'symbols': symbols, 'prices': prices,
            'factors': factors, 'actions': actions}


SESSIONS = [f'2025-01-{d:02d}' for d in range(1, 9)]  # 8 sessions


class SealTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / 'custody'
        self.audit = Path(self.tmp.name) / 'oos_audit.jsonl'
        self.payload = sample_payload(SESSIONS)

    def tearDown(self):
        self.tmp.cleanup()

    def test_split_keeps_is_and_oos_disjoint(self):
        meta = oos_seal.build(self.payload, self.out, 'pw-1', is_last='2025-01-05', warmup=2,
                              audit_path=self.audit)
        self.assertEqual((meta['is']['first'], meta['is']['last']), ('2025-01-01', '2025-01-05'))
        self.assertEqual((meta['oos']['first'], meta['oos']['last']), ('2025-01-06', '2025-01-08'))
        self.assertEqual(meta['oos']['warmup_sessions'], 2)
        self.assertEqual((meta['oos']['warmup_first'], meta['oos']['warmup_last']),
                         ('2025-01-04', '2025-01-05'))
        is_db = oos_seal.read_db(self.out / 'is_dataset.sqlite3')
        self.assertTrue(all(d <= '2025-01-05' for d in is_db['sessions']))

    def test_plaintext_oos_is_removed_and_ciphertext_round_trips(self):
        meta = oos_seal.build(self.payload, self.out, 'pw-2', is_last='2025-01-05', warmup=2,
                              audit_path=self.audit)
        self.assertFalse((self.out / 'oos_dataset.sqlite3').exists())
        enc = self.out / 'oos_dataset.sqlite3.enc'
        plain = oos_seal.decrypt(enc.read_bytes(), 'pw-2', meta['crypto'])
        self.assertEqual(oos_seal.sha(plain), meta['oos']['plaintext_sha256'])
        with self.assertRaises(ValueError):
            oos_seal.decrypt(enc.read_bytes(), 'wrong', meta['crypto'])

    def test_meta_contains_no_price_data(self):
        meta = oos_seal.build(self.payload, self.out, 'pw-3', is_last='2025-01-05', warmup=2,
                              audit_path=self.audit)
        text = (self.out / 'oos_meta.json').read_text(encoding='utf-8').lower()
        for token in ('"open"', '"high"', '"low"', '"close"', 'raw_ohlc', '"prices"'):
            self.assertNotIn(token, text)
        self.assertFalse(meta['contains_price_data'])
        self.assertFalse(meta['independent_holdout'])
        self.assertEqual(meta['pool_size'], 2)

    def test_warmup_rows_match_is_values(self):
        meta = oos_seal.build(self.payload, self.out, 'pw-4', is_last='2025-01-05', warmup=2,
                              audit_path=self.audit)
        enc = (self.out / 'oos_dataset.sqlite3.enc').read_bytes()
        plain = oos_seal.decrypt(enc, 'pw-4', meta['crypto'])
        target = Path(self.tmp.name) / 'decrypted.sqlite3'
        target.write_bytes(plain)
        oos = oos_seal.read_db(target)
        is_db = oos_seal.read_db(self.out / 'is_dataset.sqlite3')
        for day in ('2025-01-04', '2025-01-05'):
            for symbol in self.payload['symbols']:
                self.assertEqual(oos['prices'][symbol, day], is_db['prices'][symbol, day])
        self.assertEqual(oos['phases']['2025-01-04'], 'warmup')
        self.assertEqual(oos['phases']['2025-01-06'], 'oos')

    def test_audit_log_is_append_only(self):
        for i in range(2):
            oos_seal.build(self.payload, self.out, 'pw-5', is_last='2025-01-05', warmup=2,
                           audit_path=self.audit, seal_id=f'seal-{i}')
        lines = [json.loads(x) for x in self.audit.read_text(encoding='utf-8').splitlines()]
        self.assertEqual([x['seal_id'] for x in lines], ['seal-0', 'seal-1'])
        self.assertTrue(all(x['action'] == 'SEAL_CREATED' for x in lines))

    def test_empty_oos_is_refused(self):
        with self.assertRaises(ValueError):
            oos_seal.build(self.payload, self.out, 'pw-6', is_last='2025-01-08', warmup=2,
                           audit_path=self.audit)


if __name__ == '__main__':
    unittest.main()
