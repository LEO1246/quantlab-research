"""Tests for the Phase 4 OOS seal: split correctness, encryption, meta hygiene, audit log."""
from __future__ import annotations

import json
import os
import subprocess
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
        with oos_seal.open_oos(enc, 'pw-2', meta['crypto'], self.audit,
                               meta['seal_id']) as path:
            self.assertEqual(oos_seal.sha(path.read_bytes()), meta['oos']['plaintext_sha256'])
        with self.assertRaises(ValueError):
            oos_seal._decrypt(enc.read_bytes(), 'wrong', meta['crypto'])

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
        enc = self.out / 'oos_dataset.sqlite3.enc'
        with oos_seal.open_oos(enc, 'pw-4', meta['crypto'], self.audit,
                               meta['seal_id']) as target:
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

    def test_is_db_does_not_carry_future_actions_or_factors(self):
        payload = sample_payload(SESSIONS)
        payload['actions'].append(('sh.510300', '2025-01-07', 'cash_dividend', '1.0', '0', 1))
        payload['factors'][('sh.510300', '2025-01-07')] = ('3', '2')
        meta = oos_seal.build(payload, self.out, 'pw-7', is_last='2025-01-05', warmup=2,
                              audit_path=self.audit)
        is_db = oos_seal.read_db(self.out / 'is_dataset.sqlite3')
        self.assertFalse([a for a in is_db['actions'] if a[1] > '2025-01-05'])
        self.assertFalse([k for k in is_db['factors'] if k[1] > '2025-01-05'])

    def test_open_oos_writes_audit_and_removes_plaintext_on_success_and_failure(self):
        meta = oos_seal.build(self.payload, self.out, 'pw-8', is_last='2025-01-05', warmup=2,
                              audit_path=self.audit)
        enc = self.out / 'oos_dataset.sqlite3.enc'
        with oos_seal.open_oos(enc, 'pw-8', meta['crypto'], self.audit, meta['seal_id']) as path:
            self.assertTrue(path.exists())
            opened_path = path
        self.assertFalse(opened_path.exists())
        lines = [json.loads(x) for x in self.audit.read_text(encoding='utf-8').splitlines()]
        self.assertEqual([x['action'] for x in lines].count('SEAL_OPENED'), 1)
        with self.assertRaises(ValueError):
            with oos_seal.open_oos(enc, 'wrong', meta['crypto'], self.audit, 'bad'):
                pass
        leftovers = list(Path(self.tmp.name).glob('oos-open-*'))
        self.assertEqual(leftovers, [])

    def test_warmup_sessions_are_metric_only(self):
        meta = oos_seal.build(self.payload, self.out, 'pw-9', is_last='2025-01-05', warmup=2,
                              audit_path=self.audit)
        window = oos_seal.OosWindow({'2025-01-04': 'warmup', '2025-01-05': 'warmup',
                                     '2025-01-06': 'oos'}, '2025-01-06')
        self.assertTrue(window.metric_only('2025-01-04'))
        with self.assertRaises(PermissionError):
            window.require_tradeable('2025-01-04')
        window.require_tradeable('2025-01-06')

    def test_password_is_never_written_to_the_workspace(self):
        with self.assertRaises(RuntimeError):
            oos_seal.password_from_env_or_file(None)

    def test_cli_fails_without_env_or_explicit_owner_path(self):
        env = {k: v for k, v in os.environ.items() if k != 'OOS_PASSWORD'}
        proc = subprocess.run(
            [sys.executable, '-B', str(HERE.parent / 'oos_seal.py')],
            capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn('OOS_PASSWORD', proc.stderr)
        self.assertFalse((HERE.parent.parent / 'oos-password-001.txt').exists())

    def test_password_file_inside_the_workspace_is_refused(self):
        path = Path(self.tmp.name) / 'inside.txt'
        path.write_text('secret', encoding='utf-8')
        original = oos_seal.FORBIDDEN_PASSWORD_ROOTS
        oos_seal.FORBIDDEN_PASSWORD_ROOTS = (Path(self.tmp.name),)
        try:
            with self.assertRaises(RuntimeError):
                oos_seal.password_from_env_or_file(path)
        finally:
            oos_seal.FORBIDDEN_PASSWORD_ROOTS = original

    def test_explicit_owner_file_is_read_when_outside_the_forbidden_roots(self):
        path = Path(self.tmp.name) / 'owner.pwd'
        path.write_text('owner-secret', encoding='utf-8')
        os.environ.pop('OOS_PASSWORD', None)
        original = oos_seal.FORBIDDEN_PASSWORD_ROOTS
        oos_seal.FORBIDDEN_PASSWORD_ROOTS = ()
        try:
            self.assertEqual(oos_seal.password_from_env_or_file(path), 'owner-secret')
        finally:
            oos_seal.FORBIDDEN_PASSWORD_ROOTS = original

    def test_empty_oos_is_refused(self):
        with self.assertRaises(ValueError):
            oos_seal.build(self.payload, self.out, 'pw-6', is_last='2025-01-08', warmup=2,
                           audit_path=self.audit)


if __name__ == '__main__':
    unittest.main()
