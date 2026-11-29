"""Phase 5.1 tests: read-only IS admission and the synthetic closed loop."""
from __future__ import annotations

import datetime
import json
from decimal import Decimal
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from etf_is_research import admission, closed_loop          # noqa: E402
from etf_is_research.fixtures import make_database          # noqa: E402


def days(count: int) -> list[str]:
    start = datetime.date(2024, 1, 1)
    return [(start + datetime.timedelta(days=i)).isoformat() for i in range(count)]


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_valid_library_is_admitted_read_only_and_unchanged(self):
        db = make_database(self.folder / 'ok.db', sessions=days(20))
        before = admission.sha(db)
        receipt = admission.admit(db, mode='synthetic')
        self.assertTrue(receipt['read_only'])
        self.assertEqual(receipt['sessions'], 20)
        self.assertEqual(admission.sha(db), before)

    def test_partition_date_and_pool_breaks_are_refused(self):
        cases = {
            'meta_phase_not_is': dict(partition='OOS'),
            'meta_dates_mismatch': dict(last='2026-01-05'),
            'price_matrix_incomplete': dict(extra_symbol='sh.999999'),
            'factor_not_causal_cumulative': dict(broken_factor=True),
        }
        for reason, options in cases.items():
            db = make_database(self.folder / f'{reason}.db', sessions=days(6), **options)
            with self.assertRaises(admission.AdmissionError) as caught:
                admission.admit(db, mode='synthetic')
            self.assertEqual(caught.exception.reason, reason)

    def test_real_mode_requires_the_exact_approved_twenty(self):
        db = make_database(self.folder / 'six.db', sessions=days(6))
        with self.assertRaises(admission.AdmissionError) as caught:
            admission.admit(db, mode='real')
        self.assertEqual(caught.exception.reason, 'pool_not_approved_20')
        approved = sorted(admission.APPROVED)
        good = make_database(self.folder / 'twenty.db', sessions=days(6), symbols=approved)
        receipt = admission.admit(good, mode='real')
        self.assertEqual(set(receipt['pool']), set(approved))
        self.assertEqual(receipt['mode'], 'real')

    def test_matrix_and_factor_breaks_are_refused(self):
        cases = {'price_not_positive_integer': dict(bad_price=True),
                 'factor_matrix_incomplete': dict(missing_factor=True),
                 'price_matrix_incomplete': dict(extra_symbol='sh.999999')}
        for reason, options in cases.items():
            db = make_database(self.folder / f'{reason}.db', sessions=days(6), **options)
            with self.assertRaises(admission.AdmissionError) as caught:
                admission.admit(db, mode='synthetic')
            self.assertEqual(caught.exception.reason, reason)

    def test_meta_uses_the_phase4_json_contract(self):
        db = make_database(self.folder / 'meta.db', sessions=days(6))
        receipt = admission.admit(db, mode='synthetic')
        self.assertEqual(receipt['first'], days(6)[0])
        connection = sqlite3.connect(db)
        try:
            keys = {row[0] for row in connection.execute('SELECT key FROM meta')}
        finally:
            connection.close()
        self.assertEqual(keys, {'phase', 'first', 'last', 'sessions', 'symbols'})

    def test_split_is_floor_two_thirds_and_disjoint(self):
        sessions = days(45)
        screen, validation = closed_loop.split_sessions(sessions)
        self.assertEqual(len(screen), 30)
        self.assertEqual(len(validation), 15)
        self.assertEqual(screen[0], sessions[0])
        self.assertEqual(validation[0], sessions[30])
        self.assertFalse(set(screen) & set(validation))


class FreshnessAndSettlementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_refuses_stale_output_and_input_alias(self):
        db = make_database(self.folder / 'ok.db', sessions=days(45), mode='intraday')
        out = self.folder / 'out'
        closed_loop.run(db, out, mode='synthetic')
        with self.assertRaises(admission.AdmissionError) as caught:
            closed_loop.run(db, out, mode='synthetic')
        self.assertEqual(caught.exception.reason, 'output_not_fresh')
        self.assertTrue((out / 'pipeline' / 'summary.json').is_file())
        alias = self.folder / 'alias'
        alias.mkdir()
        target = alias / 'lib.db'
        make_database(target, sessions=days(45))
        with self.assertRaises(admission.AdmissionError) as caught:
            closed_loop.run(target, alias, mode='synthetic')
        self.assertEqual(caught.exception.reason, 'output_aliases_input')

    def test_snapshot_is_immune_to_later_commits_and_wal_is_refused(self):
        db = make_database(self.folder / 'snap.db', sessions=days(10))
        before = admission.sha(db)
        snapshot = admission.load_snapshot(db, mode='synthetic')
        prices_before = dict(snapshot['prices'])
        connection = sqlite3.connect(db)
        try:
            connection.execute('UPDATE prices SET close = close + 5000')
            connection.commit()
        finally:
            connection.close()
        self.assertNotEqual(admission.sha(db), before)
        self.assertEqual(snapshot['receipt']['sha256'], before)
        self.assertEqual(snapshot['prices'], prices_before)
        wal = Path(str(db) + '-wal')
        wal.write_bytes(b'x')
        with self.assertRaises(admission.AdmissionError) as caught:
            admission.load_snapshot(db, mode='synthetic')
        self.assertEqual(caught.exception.reason, 'wal_sidecar_present')
        wal.unlink()

    def test_default_mode_is_strict_real(self):
        db = make_database(self.folder / 'six.db', sessions=days(30))
        with self.assertRaises(admission.AdmissionError) as caught:
            closed_loop.run(db, self.folder / 'strict')
        self.assertEqual(caught.exception.reason, 'pool_not_approved_20')

    def test_unsafe_output_keeps_user_files_and_writes_nothing(self):
        out = self.folder / 'busy'
        out.mkdir()
        marker = out / 'user-file.txt'
        marker.write_text('keep me', encoding='utf-8')
        db = make_database(self.folder / 'ok.db', sessions=days(45), mode='intraday')
        with self.assertRaises(admission.AdmissionError) as caught:
            closed_loop.run(db, out, mode='synthetic')
        self.assertEqual(caught.exception.reason, 'output_not_fresh')
        self.assertEqual(sorted(p.name for p in out.iterdir()), ['user-file.txt'])
        self.assertEqual(marker.read_text(encoding='utf-8'), 'keep me')
        code = closed_loop.main(['--database', str(db), '--out', str(out),
                                 '--mode', 'synthetic'])
        self.assertEqual(code, 3)
        self.assertEqual(sorted(p.name for p in out.iterdir()), ['user-file.txt'])

    def test_missing_library_writes_a_refusal_receipt(self):
        code = closed_loop.main(['--database', str(self.folder / 'nope.db'),
                                 '--out', str(self.folder / 'out'), '--mode', 'synthetic'])
        self.assertEqual(code, 3)
        failure = json.loads((self.folder / 'out' / 'failure.json').read_text(encoding='utf-8'))
        self.assertEqual(failure['reason'], 'missing_library')

    def test_dividend_and_split_are_settled_from_the_admitted_store(self):
        sessions = days(45)
        pool = ['sh.600000', 'sh.600001', 'sh.600002', 'sh.600003', 'sh.600004', 'sh.600005']
        events = [{'symbol': symbol, 'ex_date': sessions[36], 'kind': 'cash_dividend',
                   'cash_per_share': '0.2'} for symbol in pool]
        events += [{'symbol': symbol, 'ex_date': sessions[39], 'kind': 'share_change',
                    'share_ratio': '2'} for symbol in pool]
        db = make_database(self.folder / 'events.db', sessions=sessions, mode='intraday',
                           events=events)
        result = closed_loop.run(db, self.folder / 'out', mode='synthetic')
        details = json.loads((self.folder / 'out' / 'pipeline' / 'details.json')
                             .read_text(encoding='utf-8'))
        days_by_session = {day['session']: day for day in details['days']}
        dividend_day = days_by_session[sessions[36]]
        self.assertTrue(any(action['type'] == 'cash_dividend'
                            for action in dividend_day['corporate_actions']))
        self.assertGreater(Decimal(dividend_day['dividend_cash']), Decimal('0'))
        split_day = days_by_session[sessions[39]]
        doubled = 0
        for event in split_day['corporate_actions']:
            if event['type'] != 'share_change':
                continue
            before = int(days_by_session[sessions[38]]['positions'].get(event['symbol'], 0))
            after = int(split_day['positions'].get(event['symbol'], 0))
            self.assertEqual(after, 2 * before)
            if before > 0:
                doubled += 1
        self.assertGreater(doubled, 0)
        receipt = json.loads((self.folder / 'out' / 'loop_receipt.json').read_text(encoding='utf-8'))
        self.assertGreaterEqual(receipt['actions']['in_validation'], 1)
        self.assertEqual(result['execution']['price'], 'open proxy (BAR_OPEN_PROXY), disclosed; not a quote')


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_synthetic_loop_advances_and_runs_the_pipeline(self):
        db = make_database(self.folder / 'ok.db', sessions=days(45), mode='intraday')
        before = admission.sha(db)
        result = closed_loop.run(db, self.folder / 'out', mode='synthetic')
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['candidate']['id'], 'c05')
        self.assertEqual(admission.sha(db), before)
        out = self.folder / 'out'
        self.assertTrue((out / 'factor_signal.json').is_file())
        summary = json.loads((out / 'pipeline' / 'summary.json').read_text(encoding='utf-8'))
        self.assertEqual(summary['slippage_bps'], 0)
        self.assertIn('signal', summary['inputs'])
        details = json.loads((out / 'pipeline' / 'details.json').read_text(encoding='utf-8'))
        sessions = details['days']
        self.assertEqual(sessions[0]['session'], result['split']['validation'][0])
        self.assertEqual(sessions[-1]['session'], result['split']['validation'][1])
        self.assertEqual([t for t in details['trades'] if t['session'] == sessions[0]['session']], [])
        self.assertEqual(result['volume']['column'], False)
        self.assertIn(result['reasons']['c04'], ('unrated:no_volume_column',))
        self.assertEqual(result['reference_library']['kind'], 'reference_not_production')

    def test_no_candidate_advances_without_fake_summary(self):
        db = make_database(self.folder / 'flat.db', sessions=days(30), trend=False)
        result = closed_loop.run(db, self.folder / 'out', mode='synthetic')
        self.assertEqual(result['status'], 'not_advanced')
        self.assertIsNone(result['candidate'])
        self.assertTrue((self.folder / 'out' / 'not_advanced.json').is_file())
        self.assertFalse((self.folder / 'out' / 'pipeline' / 'summary.json').exists())

    def test_validation_perturbation_cannot_change_the_screen_choice(self):
        db = make_database(self.folder / 'a.db', sessions=days(45), mode='intraday')
        first = closed_loop.run(db, self.folder / 'one', mode='synthetic')
        copy = self.folder / 'b.db'
        copy_db = make_database(copy, sessions=days(45), mode='intraday')
        connection = sqlite3.connect(copy_db)
        try:
            connection.execute('UPDATE prices SET close = close + 777777, '
                               'open = open + 777777 WHERE date >= ?',
                               (days(45)[30],))
            connection.commit()
        finally:
            connection.close()
        second = closed_loop.run(copy_db, self.folder / 'two', mode='synthetic')
        self.assertEqual(first['candidate']['id'], second['candidate']['id'])
        self.assertEqual(first['diagnostics_sha256'], second['diagnostics_sha256'])
        self.assertNotEqual(first['signal_sha256'], second['signal_sha256'])
        self.assertEqual(first['split']['screen'], second['split']['screen'])

    def test_refusal_writes_failure_receipt_and_exit_three(self):
        db = make_database(self.folder / 'bad.db', sessions=days(6), partition='OOS')
        code = closed_loop.main(['--database', str(db), '--out',
                                 str(self.folder / 'out'), '--mode', 'synthetic'])
        self.assertEqual(code, 3)
        failure = json.loads((self.folder / 'out' / 'failure.json').read_text(encoding='utf-8'))
        self.assertEqual(failure['reason'], 'meta_phase_not_is')


if __name__ == '__main__':
    unittest.main(verbosity=2)
