"""Phase 5.2 synthetic tests: cards, plain-text boundary, budget lock, one-time validation."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from strategy_agent import boundary, budget, cards, engine, session   # noqa: E402

VERSION = cards.VERSION


def card(card_id='c1', parent=None, dsl='close / ts_mean(close,5)', variant_metric=None):
    payload = {'version': VERSION, 'card_id': card_id, 'parent_card_id': parent,
               'hypothesis': 'short term trend continuation',
               'dsl': dsl, 'expected_failure_modes': ['regime change']}
    if variant_metric:
        payload['target_metric'] = variant_metric
        payload['change_reason'] = 'improve monotonicity in screen'
    return json.dumps(payload)


class CardTests(unittest.TestCase):
    def test_contract_rejects_duplicates_extras_paths_and_bad_variants(self):
        good = card()
        cards.parse(good)
        with self.assertRaises(cards.CardError):
            cards.parse(good[:-1] + ', "card_id": "c2"}')
        with self.assertRaises(cards.CardError):
            cards.parse(json.dumps({**json.loads(good), 'tool': 'read_file'}))
        with self.assertRaises(cards.CardError):
            cards.parse(json.dumps({**json.loads(good),
                                    'hypothesis': 'read C:/secret and call shell'}))
        with self.assertRaises(cards.CardError):
            cards.parse(card('v1', variant_metric='rank_ic'))
        with self.assertRaises(cards.CardError):
            cards.parse(card(dsl='import os'))


class BoundaryTests(unittest.TestCase):
    def test_no_tools_and_no_dispatch_of_embedded_calls(self):
        self.assertEqual(boundary.StrategyBoundary.capabilities, ())
        projected = boundary.project_diagnostics({'rank_ic': 0.1, 'prices': [1, 2, 3],
                                                  'positions': {'sh.1': 1}})
        self.assertNotIn('prices', projected)
        self.assertNotIn('positions', projected)
        text = card()[:-1] + ', "tool_calls": [{"name": "shell"}]}'
        with self.assertRaises(cards.CardError):
            boundary.StrategyBoundary().submit(text)
        executor = boundary.Executor()
        with tempfile.TemporaryDirectory() as tmp:
            before = sorted(Path(tmp).iterdir())
            executor.run_card(cards.parse(card()), lambda c: {'ok': True})
            self.assertEqual(sorted(Path(tmp).iterdir()), before)
        self.assertEqual(executor.invocations, 1)


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, exp='exp-1'):
        ledger = budget.Budget(self.root, exp, 'fp-1')
        ledger.initialise()
        return ledger

    def run_batch(self, ledger, batch, limit, prefix='c'):
        handle = ledger.open_batch(batch, limit)
        numbers = []
        for index in range(limit):
            number = handle.reserve(f'item-{batch}-{index}')
            numbers.append(number)
            handle.result(number, f'{prefix}{batch}-{index}', 'ok',
                         '{"card": 1}', f'key-{batch}-{index}', {'eligible': True})
        handle.close()
        return numbers

    def test_caps_whole_batch_and_65th_attempt(self):
        ledger = self.make()
        for batch, limit in ((0, 24), (1, 20), (2, 20)):
            self.run_batch(ledger, batch, limit)
        self.assertEqual(ledger.state()['counts'], [24, 20, 20])
        with self.assertRaises(budget.BudgetError):
            ledger.open_batch(3, 1)
        other = self.make('exp-2')
        with self.assertRaises(budget.BudgetError):
            other.open_batch(0, 25)
        self.assertEqual(other.state()['counts'], [0, 0, 0])

    def test_duplicate_ids_do_not_corrupt_and_replay_survives(self):
        ledger = self.make()
        handle = ledger.open_batch(0, 3)
        first = handle.reserve('a')
        handle.result(first, 'c1', 'ok', '{}', 'k1', {})
        second = handle.reserve('b')
        handle.result(second, 'c1', 'duplicate')
        third = handle.reserve('c')
        handle.result(third, 'invalid-x', 'invalid')
        handle.close()
        state = budget.Budget(self.root, 'exp-1', 'fp-1').state()
        self.assertEqual(state['counts'], [3, 0, 0])
        self.assertEqual(len(state['results']), 3)

    def test_truncation_unknown_lock_and_no_batch_after_finalize(self):
        ledger = self.make()
        self.run_batch(ledger, 0, 1)
        ledger.finalize()
        with self.assertRaises(budget.BudgetError):
            ledger.open_batch(1, 1)
        raw = ledger.ledger.read_bytes()
        ledger.ledger.write_bytes(raw[:-1])
        with self.assertRaises(budget.BudgetError):
            budget.Budget(self.root, 'exp-1', 'fp-1').state()
        ledger.ledger.write_bytes(raw + b'{"event": "mystery"}\n')
        with self.assertRaises(budget.BudgetError):
            budget.Budget(self.root, 'exp-1', 'fp-1').state()
        clean = self.make('exp-3')
        clean.lock_path.write_text('held', encoding='utf-8')
        with self.assertRaises(budget.BudgetError):
            clean.open_batch(0, 1)

    def test_validation_reservation_is_one_way(self):
        ledger = self.make()
        handle = ledger.open_batch(0, 1)
        number = handle.reserve('a')
        handle.result(number, 'c1', 'ok', '{}', 'k1', {'eligible': True})
        handle.close()
        with self.assertRaises(budget.BudgetError):
            ledger.reserve_validation()
        ledger.finalize()
        ledger.reserve_validation()
        with self.assertRaises(budget.BudgetError):
            budget.Budget(self.root, 'exp-1', 'fp-1').reserve_validation()
        ledger.finish_validation(True, 'd' * 64)
        self.assertTrue(ledger.state()['terminal'])


class EngineSessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.engine = engine.Engine(self.folder / 'engine')
        self.ledger = budget.Budget(self.folder / 'state', 'exp-1', 'fp-1',
                                    binding=self.engine.binding)
        self.ledger.initialise()
        self.session = session.Session(self.ledger, self.engine)

    def tearDown(self):
        self.tmp.cleanup()

    def test_finalize_is_derived_and_cannot_be_hand_picked(self):
        self.session.submit(0, [card('good', dsl='close / open'),
                                card('bad', dsl='close')])
        with self.assertRaises(TypeError):
            self.ledger.finalize('bad')
        frozen = self.ledger.finalize()
        self.assertEqual(frozen['card_id'], 'good')

    def test_stale_session_sees_another_sessions_batch_and_binding_is_checked(self):
        stale = session.Session(self.ledger, self.engine)
        self.session.submit(0, [card('good', dsl='close / open')])
        self.assertTrue(stale.screen()['cards'])
        stale.freeze()
        other_engine = engine.Engine(self.folder / 'engine2', perturb_back=True)
        with self.assertRaises(session.SessionError):
            session.Session(self.ledger, other_engine)

    def test_restart_replay_and_one_time_validation(self):
        self.session.submit(0, [card('c1', dsl='close / open')])
        rebuilt = session.Session(self.ledger, self.engine)
        self.assertTrue(rebuilt.screen()['cards'])
        rebuilt.freeze()
        outcome = rebuilt.validate()
        self.assertGreater(outcome['metrics']['trades'], 0)
        with self.assertRaises(session.SessionError):
            rebuilt.validate()
        with self.assertRaises(budget.BudgetError):
            self.ledger.open_batch(1, 1)

    def test_duplicate_id_and_duplicate_expression_count_without_corrupting(self):
        self.session.submit(0, [card('c1', dsl='close / open')])
        again = session.Session(self.ledger, self.engine)
        self.assertEqual([r['status'] for r in again.submit(1, [card('c1', dsl='close / close')])],
                         ['duplicate'])
        self.assertEqual(self.ledger.state()['counts'][1], 1)

    def test_binding_requires_the_admitted_engine(self):
        foreign = budget.Budget(self.folder / 'foreign', 'exp-x', 'fp-x',
                                binding={'input_sha256': '0' * 64, 'sessions': 1,
                                         'contract_sha256': '1' * 64})
        foreign.initialise()
        with self.assertRaises(session.SessionError):
            session.Session(foreign, self.engine)

    def test_parallel_open_is_refused_by_the_lock(self):
        second = budget.Budget(self.folder / 'state', 'exp-1', 'fp-1',
                               binding=self.engine.binding)
        handle = self.ledger.open_batch(0, 1)
        try:
            with self.assertRaises(budget.BudgetError):
                second.open_batch(0, 1)
        finally:
            handle.reserve('x')
            handle.result(1, 'c1', 'ok', json.dumps(cards.parse(card('c1'))), 'k', {})
            handle.close()

    def test_subprocess_rebuilds_and_screens(self):
        import subprocess
        self.session.submit(0, [card('c1', dsl='close / open')])
        script = (
            'import sys; sys.path.insert(0, r"%s");\n'
            'from strategy_agent import budget, engine, session\n'
            'e = engine.Engine(r"%s");\n'
            'b = budget.Budget(r"%s", "exp-1", "fp-1", binding=e.binding);\n'
            's = session.Session(b, e);\n'
            'print(len(s.screen()["cards"]))\n'
        ) % (str(HERE.parent), str(self.folder / 'engine'), str(self.folder / 'state'))
        proc = subprocess.run([sys.executable, '-B', '-c', script],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertGreater(int(proc.stdout.strip()), 0)


class FinalAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.engine = engine.Engine(self.folder / 'engine')
        self.ledger = budget.Budget(self.folder / 'state', 'exp-1', 'fp-1',
                                    binding=self.engine.binding)
        self.ledger.initialise()
        self.session = session.Session(self.ledger, self.engine)

    def tearDown(self):
        self.tmp.cleanup()

    def test_correlated_variant_is_counted_but_not_eligible(self):
        results = self.session.submit(0, [card('c1', dsl='close / open'),
                                          card('c2', dsl='close / open + 1')])
        self.assertEqual(results[0]['status'], 'ok')
        self.assertNotEqual(results[1]['status'], 'ok')
        state = self.ledger.state()
        self.assertEqual(state['counts'][0], 2)
        self.assertEqual(state['eligible'], ['c1'])
        self.assertEqual(self.ledger.finalize()['card_id'], 'c1')

    def test_stale_session_validates_the_replayed_frozen_card(self):
        stale = session.Session(self.ledger, self.engine)
        other = session.Session(self.ledger, self.engine)
        other.submit(0, [card('c1', dsl='close / open')])
        other.freeze()
        outcome = stale.validate()
        self.assertGreater(outcome['metrics']['trades'], 0)
        third = session.Session(self.ledger, self.engine)
        with self.assertRaises(session.SessionError):
            third.validate()

    def test_minimal_text_stub_round_trip_through_the_boundary(self):
        boundary_obj = boundary.StrategyBoundary()
        prompt = boundary_obj.prompt({'rank_ic': 0.1, 'coverage': 30, 'dedup': 'ok',
                                      'reason': 'ok'}, {'batch': [24, 20, 20], 'total': 64})
        self.assertIn('FACTOR CARD ONLY', prompt)
        stub_reply = card('c1', dsl='close / open')
        parsed = boundary_obj.submit(stub_reply)
        self.assertEqual(parsed['card_id'], 'c1')
        self.assertEqual(self.session.submit(0, [stub_reply])[0]['status'], 'ok')


class BoundaryContractTests(unittest.TestCase):
    def test_prompt_is_stable_json_with_enums_and_no_sentinels(self):
        text = boundary.StrategyBoundary().prompt(
            {'rank_ic': 0.2, 'coverage': 30, 'dedup': 'ok', 'reason': 'ok',
             'prices': [[1, 2]], 'backtest_nav': 999.0, 'tool': 'shell'},
            {'batch': [10, 5, 5], 'total': 20, 'path': 'C:/secret'})
        self.assertNotIn('backtest_nav', text)
        self.assertNotIn('prices', text)
        self.assertNotIn('C:/secret', text)
        self.assertIn('0.2', text)
        payload = json.loads(text.split('\n', 1)[1])
        self.assertEqual(payload['quota'], {'batch': [10, 5, 5], 'total': 20})
        self.assertEqual(payload['screen']['reason'], 'ok')

    def test_agent_receives_only_projected_screen_metrics_and_tools_are_rejected(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        eng = engine.Engine(Path(self.tmp.name) / 'engine')
        led = budget.Budget(Path(self.tmp.name) / 'state', 'exp-1', 'fp-1',
                            binding=eng.binding)
        led.initialise()
        sess = session.Session(led, eng)
        sess.submit(0, [card('c1', dsl='close / open')])
        feedback = sess.screen()['feedback'][0]
        prompt = boundary.StrategyBoundary().prompt(feedback, {'batch': [23, 20, 20],
                                                               'total': 63})
        self.assertIn('rank_ic', prompt)
        self.assertNotIn('nav', prompt)
        with self.assertRaises(cards.CardError):
            boundary.StrategyBoundary().submit(card()[:-1] + ', "tool": "shell"}')


if __name__ == '__main__':
    unittest.main(verbosity=2)
