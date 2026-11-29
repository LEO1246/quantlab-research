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

from etf_is_research import admission, closed_loop, recover_is  # noqa: E402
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


class FractionBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_causal_factor_is_exact_rational_at_non_whole_yuan(self):
        from fractions import Fraction
        pool = sorted(admission.APPROVED)
        sessions = days(3)
        events = [{'symbol': pool[0], 'ex_date': sessions[1], 'kind': 'cash_dividend',
                   'cash_per_share': '0.1'}]
        db = make_database(self.folder / 'frac.db', sessions=sessions, symbols=pool,
                           events=events)
        connection = sqlite3.connect(db)
        try:
            connection.execute('UPDATE prices SET close=12345, open=12344, high=12346, '
                               'low=12343 WHERE symbol=? AND date=?', (pool[0], sessions[0]))
            prior = Fraction(12345, 1000)
            factor = prior / (prior - Fraction(1, 10))
            for day in sessions[1:]:
                connection.execute('DELETE FROM factors WHERE symbol=? AND date=?',
                                   (pool[0], day))
                connection.execute('INSERT INTO factors VALUES (?,?,?,?)',
                                   (pool[0], day, str(factor.numerator),
                                    str(factor.denominator)))
            connection.commit()
        finally:
            connection.close()
        admission.admit(db, mode='synthetic')
        connection = sqlite3.connect(db)
        try:
            connection.execute('UPDATE factors SET den=? WHERE symbol=? AND date=?',
                               (str(factor.denominator + 1), pool[0], sessions[1]))
            connection.commit()
        finally:
            connection.close()
        with self.assertRaises(admission.AdmissionError) as caught:
            admission.admit(db, mode='synthetic')
        self.assertEqual(caught.exception.reason, 'factor_not_causal_cumulative')


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_segments_too_short_is_a_safe_refusal_receipt(self):
        db = make_database(self.folder / 'short.db', sessions=days(24), mode='intraday')
        code = closed_loop.main(['--database', str(db), '--out', str(self.folder / 'out'),
                                 '--mode', 'synthetic'])
        self.assertEqual(code, 3)
        failure = json.loads((self.folder / 'out' / 'failure.json').read_text(encoding='utf-8'))
        self.assertEqual(failure['reason'], 'segments_too_short')

    def test_two_clean_runs_agree_on_diagnostics_signal_and_digest(self):
        db = make_database(self.folder / 'ok.db', sessions=days(45), mode='intraday')
        import shutil
        first = closed_loop.run(db, self.folder / 'one', mode='synthetic')
        second = closed_loop.run(db, self.folder / 'two', mode='synthetic')
        self.assertEqual(first['diagnostics_sha256'], second['diagnostics_sha256'])
        self.assertEqual(first['signal_sha256'], second['signal_sha256'])
        # digest embeds the configured input paths, so compare a clean rerun at the
        # same logical path instead of pretending cross-directory digests match
        shutil.rmtree(self.folder / 'one')
        repeat = closed_loop.run(db, self.folder / 'one', mode='synthetic')
        self.assertEqual(first['pipeline']['digest'], repeat['pipeline']['digest'])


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


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_recovers_a_clean_copy_excluding_only_post_cap_actions(self):
        pool = sorted(admission.APPROVED)
        sessions = days(12)
        extra = [(pool[0], '2026-01-19', 'cash_dividend', '0.1', '1', 1),
                 (pool[1], '2026-02-02', 'share_change', '0', '2', 11)]
        source = make_database(self.folder / 'source.db', sessions=sessions,
                               symbols=pool, extra_actions=extra)
        before = admission.sha(source)
        result = recover_is.recover(source, self.folder / 'recovery')
        self.assertEqual(result['excluded']['count'], 2)
        self.assertEqual(result['copy']['pool_size'], 20)
        self.assertEqual(admission.sha(source), before)
        receipt = admission.admit(self.folder / 'recovery' / 'is_dataset.sqlite3', mode='real')
        self.assertEqual(receipt['sessions'], 12)
        self.assertEqual(receipt['rows']['actions'], 0)
        self.assertTrue((self.folder / 'recovery' / 'recovery_receipt.json').is_file())

    def test_off_axis_kept_action_is_refused_without_a_copy(self):
        pool = sorted(admission.APPROVED)
        source = make_database(self.folder / 'source.db', sessions=days(12), symbols=pool,
                               extra_actions=[(pool[0], '2025-01-02', 'cash_dividend', '0.1', '1', 1)])
        with self.assertRaises(recover_is.RecoveryError) as caught:
            recover_is.recover(source, self.folder / 'recovery')
        self.assertEqual(caught.exception.reason, 'action_outside_axis')
        self.assertFalse((self.folder / 'recovery' / 'is_dataset.sqlite3').exists())
        code = recover_is.main(['--source', str(source), '--out', str(self.folder / 'r2')])
        self.assertEqual(code, 3)
        self.assertTrue((self.folder / 'r2' / 'refusal_receipt.json').is_file())
        self.assertFalse((self.folder / 'r2' / 'is_dataset.sqlite3').exists())

    def test_source_session_anomalies_are_refused_not_normalised(self):
        pool = sorted(admission.APPROVED)
        source = make_database(self.folder / 'phase.db', sessions=days(6), symbols=pool)
        connection = sqlite3.connect(source)
        try:
            connection.execute("UPDATE sessions SET phase='oos' WHERE ordinal=1")
            connection.commit()
        finally:
            connection.close()
        with self.assertRaises(recover_is.RecoveryError) as caught:
            recover_is.recover(source, self.folder / 'r1')
        self.assertEqual(caught.exception.reason, 'source_sessions_phase')
        self.assertFalse((self.folder / 'r1' / 'is_dataset.sqlite3').exists())
        ordinal = make_database(self.folder / 'ord.db', sessions=days(6), symbols=pool)
        connection = sqlite3.connect(ordinal)
        try:
            connection.execute('UPDATE sessions SET ordinal=6 WHERE ordinal=5')
            connection.commit()
        finally:
            connection.close()
        with self.assertRaises(recover_is.RecoveryError) as caught:
            recover_is.recover(ordinal, self.folder / 'r2')
        self.assertEqual(caught.exception.reason, 'source_sessions_ordinal')

    def test_out_of_range_rows_are_counted_not_selected(self):
        pool = sorted(admission.APPROVED)
        extra = [(pool[0], '2026-01-19', 'not_a_kind', '-5', '-1', 99)]
        source = make_database(self.folder / 'garbage.db', sessions=days(6), symbols=pool,
                               extra_actions=extra)
        result = recover_is.recover(source, self.folder / 'recovery')
        self.assertEqual(result['excluded']['count'], 1)
        self.assertEqual(result['copy']['actions_kept'], 0)

    def test_failure_leaves_no_published_copy_or_temp_directory(self):
        pool = sorted(admission.APPROVED)
        source = make_database(self.folder / 'broken.db', sessions=days(6), symbols=pool,
                               broken_factor=True)
        before = set(Path(tempfile.gettempdir()).glob('is-recovery-*'))
        code = recover_is.main(['--source', str(source), '--out', str(self.folder / 'r3')])
        self.assertEqual(code, 3)
        self.assertFalse((self.folder / 'r3' / 'is_dataset.sqlite3').exists())
        self.assertTrue((self.folder / 'r3' / 'refusal_receipt.json').is_file())
        after = set(Path(tempfile.gettempdir()).glob('is-recovery-*'))
        self.assertEqual(before, after)

    def test_receipt_failure_publishes_nothing(self):
        from unittest import mock
        pool = sorted(admission.APPROVED)
        source = make_database(self.folder / 'ok.db', sessions=days(6), symbols=pool)
        out = self.folder / 'out'
        with mock.patch.object(Path, 'write_text', side_effect=OSError('disk full')):
            with self.assertRaises(recover_is.RecoveryError) as caught:
                recover_is.recover(source, out)
        self.assertEqual(caught.exception.reason, 'receipt_write_failed')
        self.assertFalse((out / 'is_dataset.sqlite3').exists())
        self.assertFalse((out / 'recovery_receipt.json').exists())
        self.assertEqual(list(self.folder.glob('.out.staging-*')), [])

    def test_publish_failure_cleans_receipt_and_staging(self):
        from unittest import mock
        pool = sorted(admission.APPROVED)
        source = make_database(self.folder / 'ok.db', sessions=days(6), symbols=pool)
        out = self.folder / 'out'
        with mock.patch.object(recover_is, '_publish_file',
                               side_effect=OSError('cross volume')):
            with self.assertRaises(recover_is.RecoveryError) as caught:
                recover_is.recover(source, out)
        self.assertEqual(caught.exception.reason, 'publish_failed')
        self.assertFalse((out / 'is_dataset.sqlite3').exists())
        self.assertFalse((out / 'recovery_receipt.json').exists())
        self.assertEqual(list(self.folder.glob('.out.staging-*')), [])

    def test_race_created_final_file_is_never_unlinked_or_overwritten(self):
        from unittest import mock
        pool = sorted(admission.APPROVED)
        source = make_database(self.folder / 'ok.db', sessions=days(6), symbols=pool)
        out = self.folder / 'out'
        foreign = b'foreign-database-bytes'

        def racing(staged, final):
            final.write_bytes(foreign)
            raise OSError('exists')

        with mock.patch.object(recover_is, '_publish_file', side_effect=racing):
            with self.assertRaises(recover_is.RecoveryError) as caught:
                recover_is.recover(source, out)
        self.assertEqual(caught.exception.reason, 'publish_failed')
        self.assertEqual((out / 'is_dataset.sqlite3').read_bytes(), foreign)
        self.assertFalse((out / 'recovery_receipt.json').exists())

    def test_existing_empty_output_directory_is_refused(self):
        pool = sorted(admission.APPROVED)
        source = make_database(self.folder / 'ok.db', sessions=days(6), symbols=pool)
        out = self.folder / 'existing'
        out.mkdir()
        with self.assertRaises(recover_is.RecoveryError) as caught:
            recover_is.recover(source, out)
        self.assertEqual(caught.exception.reason, 'output_not_fresh')
        self.assertEqual(list(out.iterdir()), [])

    def test_unsafe_or_non_empty_output_writes_nothing(self):
        pool = sorted(admission.APPROVED)
        source = make_database(self.folder / 'source.db', sessions=days(12), symbols=pool)
        out = self.folder / 'busy'
        out.mkdir()
        (out / 'keep.txt').write_text('keep', encoding='utf-8')
        with self.assertRaises(recover_is.RecoveryError) as caught:
            recover_is.recover(source, out)
        self.assertEqual(caught.exception.reason, 'output_not_fresh')
        self.assertEqual(sorted(p.name for p in out.iterdir()), ['keep.txt'])

    def test_sidecar_is_refused(self):
        pool = sorted(admission.APPROVED)
        source = make_database(self.folder / 'source.db', sessions=days(6), symbols=pool)
        Path(str(source) + '-wal').write_bytes(b'x')
        with self.assertRaises(recover_is.RecoveryError) as caught:
            recover_is.recover(source, self.folder / 'recovery')
        self.assertEqual(caught.exception.reason, 'unsafe_sidecar')


if __name__ == '__main__':
    unittest.main(verbosity=2)
