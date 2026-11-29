"""Phase 5.0 DSL oracle tests (synthetic only; no real ETF/gbbq/OOS access)."""
from __future__ import annotations

import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import factor_dsl.candidates as candidates
import factor_dsl.diagnostics as diagnostics
import factor_dsl.dsl as dsl
import factor_dsl.signal as signal

SESSIONS = ['2025-01-06', '2025-01-07', '2025-01-08', '2025-01-09', '2025-01-10', '2025-01-13']
SYMBOLS = ['sh.510300', 'sh.510500', 'sh.510880', 'sh.512800', 'sh.512880']


def panel_from_scores(scores):
    """scores[session][symbol] gives the close rank; next open-to-close follows it."""
    panel = {symbol: [] for symbol in SYMBOLS}
    for index, session in enumerate(SESSIONS):
        for symbol in SYMBOLS:
            panel[symbol].append({'session': session, 'open': 100.0,
                                  'high': 101.0, 'low': 99.0,
                                  'close': 100.0 + scores[session][symbol],
                                  'volume': 1000.0})
    return panel


def oracle_panel():
    scores = {session: {symbol: rank + 1 for rank, symbol in enumerate(SYMBOLS)}
              for session in SESSIONS}
    panel = panel_from_scores(scores)
    # label for day i comes from day i+1 open->close; reverse only the last label day
    for symbol in SYMBOLS:
        panel[symbol][5]['close'] = 100.0 - scores[SESSIONS[4]][symbol]
    return panel


class DslTests(unittest.TestCase):
    def test_whitelist_and_limits(self):
        for good in ('close', 'rank(close)', 'ts_mean(close,5)', 'clip(close,-1,1)'):
            dsl.parse(good)
        for bad in ('import os', 'close[0]', 'ts_mean(close,7)', 'clip(close,2,1)',
                    'rank(ts_mean(ts_mean(close,60),60))', 'close ** 2'):
            with self.assertRaises(dsl.DSLError):
                dsl.parse(bad)

    def test_lookback_and_depth_limits(self):
        with self.assertRaises(dsl.DSLError):
            dsl.parse('ts_mean(ts_mean(ts_mean(ts_mean(close,5),5),5),5)')
        node = dsl.parse('ts_mean(close,60)')
        self.assertEqual(dsl.lookback(node), 59)

    def test_missing_values_do_not_propagate(self):
        panel = {symbol: [{'session': s, 'open': 1.0, 'high': 1.0, 'low': 1.0,
                           'close': None if symbol == SYMBOLS[0] else 1.0,
                           'volume': 1.0} for s in SESSIONS] for symbol in SYMBOLS}
        matrix = dsl.Evaluator(panel).matrix(dsl.parse('close'))
        self.assertIsNone(matrix[SESSIONS[0]][SYMBOLS[0]])
        self.assertEqual(matrix[SESSIONS[0]][SYMBOLS[1]], 1.0)


class OracleDiagnosticsTests(unittest.TestCase):
    def test_rank_ic_icir_matches_the_frozen_oracle(self):
        panel = oracle_panel()
        record = diagnostics.evaluate({'id': 'c00', 'expression': 'rank(close)'}, panel)
        self.assertEqual(record['ic']['days'], 5)
        self.assertAlmostEqual(record['ic']['mean'], 0.6, places=12)
        self.assertAlmostEqual(record['ic']['icir'], 0.6 / math.sqrt(0.8), places=12)
        self.assertAlmostEqual(record['groups']['monotonicity'], 0.6, places=12)
        self.assertIsNotNone(record['signal_fingerprint'])

    def test_opposite_library_factor_is_a_duplicate(self):
        panel = oracle_panel()
        signal_matrix = dsl.Evaluator(panel).matrix(dsl.parse('rank(close)'))
        library = {'opposite': {s: {sym: -signal_matrix[s][sym] for sym in SYMBOLS}
                                for s in SESSIONS}}
        record = diagnostics.evaluate({'id': 'c00', 'expression': 'rank(close)'},
                                      panel, library)
        self.assertTrue(record['correlation']['duplicate'])
        self.assertEqual(record['correlation']['status'], 'ok')
        self.assertEqual(record['status'], 'duplicate')

    def test_insufficient_overlap_is_not_a_pass(self):
        panel = oracle_panel()
        library = {'old': {s: {sym: 1.0 for sym in SYMBOLS} for s in SESSIONS[:4]}}
        record = diagnostics.evaluate({'id': 'c00', 'expression': 'rank(close)'},
                                      panel, library)
        self.assertEqual(record['correlation']['status'], 'insufficient_overlap')
        self.assertNotEqual(record['status'], 'ok')

    def test_constant_signal_is_named(self):
        panel = {symbol: [{'session': s, 'open': 1.0, 'high': 1.0, 'low': 1.0,
                           'close': 1.0, 'volume': 1.0} for s in SESSIONS]
                 for symbol in SYMBOLS}
        record = diagnostics.evaluate({'id': 'c00', 'expression': 'close'}, panel)
        self.assertEqual(record['status'], 'constant')

    def test_turnover_oracle_is_half_l1(self):
        day_one = {s: (1.0 if s == SYMBOLS[4] else 0.0) for s in SYMBOLS}
        day_two = dict(day_one)
        day_three = {s: (1.0 if s == SYMBOLS[0] else 0.0) for s in SYMBOLS}
        w1 = diagnostics.top_weights(SYMBOLS, day_one)
        w2 = diagnostics.top_weights(SYMBOLS, day_two)
        w3 = diagnostics.top_weights(SYMBOLS, day_three)
        self.assertEqual(diagnostics.half_l1(w1, w2), 0.0)
        self.assertEqual(diagnostics.half_l1(w2, w3), 1.0)
        self.assertEqual((diagnostics.half_l1(w1, w2) + diagnostics.half_l1(w2, w3)) / 2, 0.5)

    def test_candidate_budget_is_fixed_at_64(self):
        expressions = candidates.generate()
        self.assertEqual(len(expressions), 64)
        self.assertEqual(len(set(expressions)), 64)
        report = diagnostics.run(oracle_panel())
        self.assertEqual(report['candidate_set']['attempted'], 64)
        self.assertEqual(len(report['candidates']), 64)

    def test_future_perturbation_keeps_the_prefix(self):
        panel = panel_from_scores({s: {sym: 1.0 for sym in SYMBOLS} for s in SESSIONS})
        prefix = dsl.Evaluator(panel).matrix(dsl.parse('ts_mean(close,5)'))
        for symbol in SYMBOLS:
            panel[symbol][4]['close'] = 999.0
        changed = dsl.Evaluator(panel).matrix(dsl.parse('ts_mean(close,5)'))
        for session in SESSIONS[:4]:
            self.assertEqual(prefix[session], changed[session])


class BlockReviewCounterexamples(unittest.TestCase):
    def _panel(self):
        scores = {s: {sym: 1.0 + j for j, sym in enumerate(SYMBOLS)} for s in SESSIONS}
        return panel_from_scores(scores)

    def test_panel_axis_mismatch_and_future_row_are_rejected(self):
        panel = self._panel()
        broken = json.loads(json.dumps(panel))
        broken[SYMBOLS[4]].insert(0, {'session': '2099-01-01', 'open': 1.0, 'high': 2.0,
                                      'low': 1.0, 'close': 900.0, 'volume': 1.0})
        with self.assertRaises(dsl.DSLError):
            diagnostics.evaluate({'id': 'c00', 'expression': 'close'}, broken)
        broken = json.loads(json.dumps(panel))
        broken[SYMBOLS[0]].pop()
        with self.assertRaises(dsl.DSLError):
            dsl.Evaluator(broken)
        broken = json.loads(json.dumps(panel))
        broken[SYMBOLS[1]][0], broken[SYMBOLS[1]][1] = broken[SYMBOLS[1]][1], broken[SYMBOLS[1]][0]
        with self.assertRaises(dsl.DSLError):
            dsl.Evaluator(broken)

    def test_label_perturbation_changes_diagnostics_but_not_the_exported_signal(self):
        import factor_dsl.run_demo as demo
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            panel = self._panel()
            first = folder / 'p1.json'
            first.write_text(json.dumps(panel), encoding='utf-8')
            out_one = folder / 'o1'
            demo.run(first, out_one, 'c00')
            payload_one = json.loads((out_one / 'factor_signal.json').read_text(encoding='utf-8'))
            diag_one = json.loads((out_one / 'factor_diagnostics.json').read_text(encoding='utf-8'))
            changed = json.loads(json.dumps(panel))
            for symbol in SYMBOLS:
                changed[symbol][5]['open'] = 100.0 + 7.0 * SYMBOLS.index(symbol)
            second = folder / 'p2.json'
            second.write_text(json.dumps(changed), encoding='utf-8')
            out_two = folder / 'o2'
            demo.run(second, out_two, 'c00')
            payload_two = json.loads((out_two / 'factor_signal.json').read_text(encoding='utf-8'))
            diag_two = json.loads((out_two / 'factor_diagnostics.json').read_text(encoding='utf-8'))
            self.assertEqual(payload_one['candidate_id'], payload_two['candidate_id'])
            self.assertEqual(payload_one['values'], payload_two['values'])
            self.assertNotEqual(diag_one['candidates'][0]['ic']['daily'],
                                diag_two['candidates'][0]['ic']['daily'])

    def test_dedup_is_per_old_factor_with_its_own_minimum_days(self):
        panel = self._panel()
        matrix = dsl.Evaluator(panel).matrix(dsl.parse('rank(close)'))
        library = {}
        for name, offset in (('short-a', 0), ('short-b', 1)):
            library[name] = {s: {sym: -matrix[s][sym] + 0.01 * offset for sym in SYMBOLS}
                             for s in SESSIONS[:3]}
        record = diagnostics.evaluate({'id': 'c00', 'expression': 'rank(close)'},
                                      panel, library)
        self.assertFalse(record['correlation']['duplicate'])
        self.assertEqual(record['correlation']['status'], 'insufficient_overlap')
        self.assertNotEqual(record['status'], 'ok')
        self.assertEqual({d['factor']: d['days'] for d in record['correlation']['factors']},
                         {'short-a': 3, 'short-b': 3})
        full = {'old': {s: {sym: -matrix[s][sym] for sym in SYMBOLS} for s in SESSIONS}}
        record = diagnostics.evaluate({'id': 'c00', 'expression': 'rank(close)'},
                                      panel, full)
        self.assertTrue(record['correlation']['duplicate'])
        self.assertEqual(record['correlation']['factors'][0]['median_abs_spearman'], 1.0)

    def test_ic_aggregates_are_null_when_fewer_than_five_days(self):
        panel = {sym: [bar for bar in bars[:5]] for sym, bars in self._panel().items()}
        record = diagnostics.evaluate({'id': 'c00', 'expression': 'rank(close)'}, panel)
        self.assertEqual(record['status'], 'insufficient_coverage')
        self.assertIsNone(record['ic']['mean'])
        self.assertEqual(record['ic']['days'], 4)

    def test_turnover_does_not_need_labels_and_uses_the_same_top_group(self):
        day_one = {s: float(i) for i, s in enumerate(SYMBOLS + ['sh.600000'])}
        day_two = dict(day_one)
        day_three = {s: -float(i) for i, s in enumerate(SYMBOLS + ['sh.600000'])}
        w1 = diagnostics.top_weights(list(day_one), day_one)
        w2 = diagnostics.top_weights(list(day_two), day_two)
        w3 = diagnostics.top_weights(list(day_three), day_three)
        self.assertEqual(len(w1), 1)
        self.assertEqual(diagnostics.half_l1(w1, w2), 0.0)
        self.assertEqual(diagnostics.half_l1(w2, w3), 1.0)
        panel = self._panel()
        record = diagnostics.evaluate({'id': 'c00', 'expression': 'rank(close)'}, panel)
        self.assertGreater(len(record['turnover']['daily']), 0)

    def test_all_tied_signals_use_one_shared_grouping(self):
        signals = {s: 1.0 for s in SYMBOLS}
        groups = diagnostics.assign_groups(SYMBOLS, signals)
        weights = diagnostics.top_weights(SYMBOLS, signals)
        self.assertEqual(list(weights), groups[-1])
        labels = {s: 0.01 for s in SYMBOLS}
        report = diagnostics.quintiles(SYMBOLS, signals, labels)
        self.assertEqual(report['group_symbols'][-1], groups[-1])

    def test_ties_across_a_group_boundary_keep_the_frozen_key_order(self):
        symbols = [f'sh.{i:06d}' for i in range(1, 10)]
        signals = {s: (1.0 if i < 4 else 2.0) for i, s in enumerate(symbols)}
        groups = diagnostics.assign_groups(symbols, signals)
        self.assertEqual(groups[1], symbols[2:4])
        self.assertEqual(groups[-1], [symbols[-1]])
        weights = diagnostics.top_weights(symbols, signals)
        self.assertEqual(list(weights), groups[-1])

    def test_diagnostics_and_signal_share_one_fingerprint(self):
        panel = self._panel()
        record = diagnostics.evaluate({'id': 'c00', 'expression': 'close'}, panel)
        matrix = dsl.Evaluator(panel).matrix(dsl.parse('close'))
        payload = signal.build('c00', SESSIONS, SYMBOLS, matrix, 'a' * 64)
        self.assertEqual(record['signal_fingerprint'], payload['signal_fingerprint'])
        self.assertEqual(payload['values'][SESSIONS[0]][SYMBOLS[0]],
                         float(panel[SYMBOLS[0]][0]['close']))

    def test_budget_limit_is_enforced_without_truncation(self):
        self.assertEqual(len(candidates.generate(64)), 64)
        for bad in (65, -1, True, 1.5, '64'):
            with self.assertRaises(ValueError):
                candidates.generate(bad)
        panel = self._panel()
        with self.assertRaises(ValueError):
            diagnostics.run(panel, limit=65)
        report = diagnostics.run(panel, limit=64)
        self.assertEqual(report['candidate_set']['attempted'], 64)
        self.assertEqual(len(report['candidates']), 64)

    def test_non_finite_labels_are_dropped(self):
        panel = self._panel()
        panel[SYMBOLS[0]][5]['close'] = float('inf')
        panel[SYMBOLS[1]][5]['open'] = float('nan')
        rows = diagnostics.labels(panel)
        self.assertNotIn((SYMBOLS[0], SESSIONS[4]), rows)
        self.assertNotIn((SYMBOLS[1], SESSIONS[4]), rows)
        self.assertIn((SYMBOLS[2], SESSIONS[4]), rows)
        record = diagnostics.evaluate({'id': 'c00', 'expression': 'rank(close)'}, panel)
        self.assertIsNotNone(record['signal_fingerprint'])
        # two non-finite labels leave only three usable names on that day
        self.assertEqual(record['ic']['days'], 4)
        self.assertEqual(record['status'], 'insufficient_coverage')
        self.assertIsNone(record['ic']['mean'])

    def test_huge_json_integers_are_treated_as_missing_not_crashes(self):
        panel = self._panel()
        panel[SYMBOLS[0]][5]['close'] = 10 ** 400
        panel[SYMBOLS[1]][1]['open'] = 10 ** 400
        rows = diagnostics.labels(panel)
        self.assertNotIn((SYMBOLS[0], SESSIONS[4]), rows)
        self.assertNotIn((SYMBOLS[1], SESSIONS[0]), rows)
        self.assertIsNone(dsl.Evaluator(panel).matrix(dsl.parse('close'))[SESSIONS[5]][SYMBOLS[0]])
        report = diagnostics.run(panel)
        self.assertEqual(len(report['candidates']), 64)
        record = report['candidates'][0]
        self.assertEqual(record['ic']['days'], 3)
        self.assertEqual(record['status'], 'insufficient_coverage')

    def test_signal_structure_errors_are_value_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 's.json'
            good = signal.build('c00', SESSIONS, SYMBOLS,
                                {s: {sym: 1.0 for sym in SYMBOLS} for s in SESSIONS},
                                'a' * 64)
            path.write_text('null', encoding='utf-8')
            with self.assertRaises(ValueError):
                signal.load(path)
            broken = json.loads(json.dumps(good))
            broken['values'][SESSIONS[0]] = 1
            path.write_text(json.dumps(broken), encoding='utf-8')
            with self.assertRaises(ValueError):
                signal.load(path)
            broken = json.loads(json.dumps(good))
            broken['sessions'][0] = [['sh.1']]
            path.write_text(json.dumps(broken), encoding='utf-8')
            with self.assertRaises(ValueError):
                signal.load(path)
            broken = json.loads(json.dumps(good))
            broken['values'][SESSIONS[0]][SYMBOLS[0]] = 10 ** 400
            path.write_text(json.dumps(broken), encoding='utf-8')
            with self.assertRaises(ValueError):
                signal.load(path)

    def test_duplicate_json_keys_and_missing_fields_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            good = signal.build('c00', SESSIONS, SYMBOLS,
                                {s: {sym: 1.0 for sym in SYMBOLS} for s in SESSIONS},
                                'a' * 64)
            path = folder / 's.json'
            path.write_text(json.dumps(good), encoding='utf-8')
            signal.load(path)
            duplicated = json.dumps(good)[:-1] + ', "values": {}}'
            path.write_text(duplicated, encoding='utf-8')
            with self.assertRaises(ValueError):
                signal.load(path)
            for field in ('version', 'candidate_id', 'input_fingerprint'):
                broken = json.loads(json.dumps(good))
                broken.pop(field)
                path.write_text(json.dumps(broken), encoding='utf-8')
                with self.assertRaises(ValueError):
                    signal.load(path)

    def test_positive_literal_and_overflow_are_handled(self):
        node = dsl.parse('clip(close,+5,10)')
        self.assertEqual(node.lo, 5.0)
        panel = {symbol: [{'session': s, 'open': 1.0, 'high': 1.0, 'low': 1.0,
                           'close': 1e308 if symbol == SYMBOLS[0] else 1.0,
                           'volume': 1.0} for s in SESSIONS] for symbol in SYMBOLS}
        matrix = dsl.Evaluator(panel).matrix(dsl.parse('ts_std(close,5)'))
        self.assertIsNone(matrix[SESSIONS[-1]][SYMBOLS[0]])


class SignalTests(unittest.TestCase):
    def _matrix(self):
        return {s: {sym: float(i) for i, sym in enumerate(SYMBOLS)} for s in SESSIONS}

    def test_build_and_validate(self):
        payload = signal.build('c00', SESSIONS, SYMBOLS, self._matrix(), 'a' * 64)
        signal.validate(payload, sessions=SESSIONS, symbols=SYMBOLS)
        self.assertEqual(payload['availability'], 'after_close')
        self.assertEqual(len(payload['signal_fingerprint']), 64)

    def test_wrong_axis_duplicate_row_and_non_finite_are_rejected(self):
        payload = signal.build('c00', SESSIONS, SYMBOLS, self._matrix(), 'a' * 64)
        broken = json.loads(json.dumps(payload))
        broken['sessions'] = list(reversed(SESSIONS))
        with self.assertRaises(ValueError):
            signal.validate(broken)
        broken = json.loads(json.dumps(payload))
        broken['values'][SESSIONS[0]]['sh.510300'] = float('nan')
        with self.assertRaises(ValueError):
            signal.validate(broken)
        broken = json.loads(json.dumps(payload))
        broken['values'][SESSIONS[0]].pop(SYMBOLS[0])
        with self.assertRaises(ValueError):
            signal.validate(broken)
        broken = json.loads(json.dumps(payload))
        broken['signal_fingerprint'] = '0' * 64
        with self.assertRaises(ValueError):
            signal.validate(broken)


def _pipeline_fixture(folder, dates, pool):
    import sqlite3
    rows = []
    for j, symbol in enumerate(pool):
        for i, day in enumerate(dates):
            base = 100 + 7 * j + 3 * i
            rows.append({'symbol': symbol, 'session': day,
                         'raw_ohlc': [base, base + 2, base - 2, base + (j - 1) + i],
                         'bar_proxy_allowed': True, 'state': 'BAR_OPEN_PROXY'})
    panel_path = folder / 'panel.json'
    panel_path.write_text(json.dumps({'partition': 'IS', 'sessions': dates,
                                      'symbols': pool, 'rows': rows}), encoding='utf-8')
    factors_path = folder / 'factors.json'
    factors_path.write_text(json.dumps({'cumulative': {
        s: {d: [1, 1] for d in dates} for s in pool}}), encoding='utf-8')
    actions_path = folder / 'actions.sqlite3'
    db = sqlite3.connect(actions_path)
    try:
        db.execute('CREATE TABLE corporate_actions(symbol TEXT, ex_date TEXT, kind TEXT, '
                   'cash_per_share TEXT, share_ratio TEXT)')
        db.commit()
    finally:
        db.close()
    return panel_path, factors_path, actions_path


class PipelineAdapterTests(unittest.TestCase):
    def test_after_close_signal_executes_at_the_next_open(self):
        import sqlite3
        import pipeline.run as pipe
        from test_pipeline import make_config
        pool = ['sh.600000', 'sh.600001', 'sz.000001']
        dates = SESSIONS
        rows = []
        for j, symbol in enumerate(pool):
            for i, day in enumerate(dates):
                base = 100 + 7 * j + 3 * i
                rows.append({'symbol': symbol, 'session': day,
                             'raw_ohlc': [base, base + 2, base - 2, base + (j - 1) + i],
                             'bar_proxy_allowed': True, 'state': 'BAR_OPEN_PROXY'})
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            panel_path = folder / 'panel.json'
            panel_path.write_text(json.dumps({'partition': 'IS', 'sessions': dates,
                                              'symbols': pool, 'rows': rows}), encoding='utf-8')
            factors_path = folder / 'factors.json'
            factors_path.write_text(json.dumps({'cumulative': {
                s: {d: [1, 1] for d in dates} for s in pool}}), encoding='utf-8')
            actions_path = folder / 'actions.sqlite3'
            db = sqlite3.connect(actions_path)
            try:
                db.execute('CREATE TABLE corporate_actions(symbol TEXT, ex_date TEXT, kind TEXT, '
                           'cash_per_share TEXT, share_ratio TEXT)')
                db.commit()
            finally:
                db.close()
            panel_by_symbol = {}
            for symbol in pool:
                bars = [{'session': row['session'], 'open': row['raw_ohlc'][0],
                         'high': row['raw_ohlc'][1], 'low': row['raw_ohlc'][2],
                         'close': row['raw_ohlc'][3], 'volume': 1000.0}
                        for row in rows if row['symbol'] == symbol]
                panel_by_symbol[symbol] = bars
            matrix = dsl.Evaluator(panel_by_symbol).matrix(dsl.parse('close'))
            payload = signal.build('c00', dates, pool, matrix, 'a' * 64)
            signal_path = folder / 'factor_signal.json'
            signal_path.write_text(json.dumps(payload), encoding='utf-8')
            config = make_config(folder, panel_path, factors_path, actions_path, pool=pool,
                                 window={'first': dates[0], 'last': dates[-1]},
                                 strategy={'type': 'external_signal',
                                           'signal_path': str(signal_path)})
            out = folder / 'out'
            summary = pipe.run_pipeline(config, out)
            details = json.loads((out / 'details.json').read_text(encoding='utf-8'))
            for trade in details['trades']:
                index = dates.index(trade['session'])
                previous = dates[index - 1]
                row = payload['values'][previous]
                ranked = [s for s, v in sorted(row.items(), key=lambda kv: (-kv[1], kv[0]))
                          if v is not None][:2]
                self.assertIn(trade['symbol'], ranked)
            self.assertIn('signal', summary['inputs'])

    def test_bad_signal_format_fails_the_signal_stage(self):
        import pipeline.run as pipe
        from test_pipeline import make_config
        pool = ['sh.600000', 'sh.600001', 'sz.000001']
        dates = SESSIONS
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            panel_path, factors_path, actions_path = _pipeline_fixture(folder, dates, pool)
            bad = folder / 'bad.json'
            bad.write_text('{"schema": "phase5.0-factor-signal/v1", "schema": "x"}', encoding='utf-8')
            config = make_config(folder, panel_path, factors_path, actions_path, pool=pool,
                                 window={'first': dates[0], 'last': dates[-1]},
                                 strategy={'type': 'external_signal',
                                           'signal_path': str(bad)})
            out = folder / 'out'
            with self.assertRaises(pipe.PipelineError) as caught:
                pipe.run_pipeline(config, out)
            self.assertEqual(caught.exception.stage, 'signal')
            self.assertFalse((out / 'summary.json').exists())
            failure = json.loads((out / 'failure.json').read_text(encoding='utf-8'))
            self.assertEqual(failure['stage'], 'signal')
            code = pipe.main(['--config', str(config), '--out', str(folder / 'out2')])
            self.assertEqual(code, 2)
            self.assertFalse((folder / 'out2' / 'summary.json').exists())

    def test_cli_reports_signal_stage_for_structural_and_numeric_breaks(self):
        import pipeline.run as pipe
        from test_pipeline import make_config
        pool = ['sh.600000', 'sh.600001', 'sz.000001']
        dates = SESSIONS
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            panel_path, factors_path, actions_path = _pipeline_fixture(folder, dates, pool)
            cases = {'root-null': 'null',
                     'scalar-row': json.dumps({'schema': 'phase5.0-factor-signal/v1',
                                               'version': 'phase5.0/v1',
                                               'candidate_id': 'c00',
                                               'availability': 'after_close',
                                               'sessions': dates, 'symbols': pool,
                                               'values': {dates[0]: 1},
                                               'input_fingerprint': 'a' * 64,
                                               'signal_fingerprint': 'b' * 64}),
                     'huge-score': None}
            for name, text in cases.items():
                if text is None:
                    payload = signal.build('c00', dates, pool,
                                           {d: {s: 1.0 for s in pool} for d in dates},
                                           'a' * 64)
                    payload['values'][dates[0]][pool[0]] = 10 ** 400
                    text = json.dumps(payload)
                path = folder / f'{name}.json'
                path.write_text(text, encoding='utf-8')
                config = make_config(folder, panel_path, factors_path, actions_path, pool=pool,
                                     window={'first': dates[0], 'last': dates[-1]},
                                     strategy={'type': 'external_signal',
                                               'signal_path': str(path)})
                out = folder / f'out-{name}'
                code = pipe.main(['--config', str(config), '--out', str(out)])
                self.assertEqual(code, 2, name)
                self.assertFalse((out / 'summary.json').exists(), name)
                failure = json.loads((out / 'failure.json').read_text(encoding='utf-8'))
                self.assertEqual(failure['stage'], 'signal', name)

    def test_pipeline_freezes_execution_time_ranking_and_past_trades(self):
        import pipeline.run as pipe
        from test_pipeline import make_config
        pool = ['sh.600000', 'sh.600001', 'sz.000001']
        dates = SESSIONS
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            panel_path, factors_path, actions_path = _pipeline_fixture(folder, dates, pool)
            panel_by_symbol = {}
            for symbol in pool:
                index = pool.index(symbol)
                panel_by_symbol[symbol] = [{'session': d, 'open': 100.0, 'high': 101.0,
                                            'low': 99.0, 'close': 100.0 + 5 * index,
                                            'volume': 1000.0}
                                           for d in dates]
            base_matrix = dsl.Evaluator(panel_by_symbol).matrix(dsl.parse('close'))

            def run_variant(name, matrix):
                payload = signal.build('c00', dates, pool, matrix, 'b' * 64)
                path = folder / f'{name}.json'
                path.write_text(json.dumps(payload), encoding='utf-8')
                config = make_config(folder, panel_path, factors_path, actions_path, pool=pool,
                                     window={'first': dates[0], 'last': dates[-1]},
                                     strategy={'type': 'external_signal',
                                               'signal_path': str(path)})
                out = folder / f'out-{name}'
                pipe.run_pipeline(config, out)
                details = json.loads((out / 'details.json').read_text(encoding='utf-8'))
                return payload, details

            payload_a, details_a = run_variant('a', base_matrix)
            decisions = sorted(pipe.week_decision_days(dates))
            decision = decisions[0]
            execution = dates[dates.index(decision) + 1]
            first_row = payload_a['values'][decision]
            ranked_first = [s for s, v in sorted(first_row.items(), key=lambda kv: (-kv[1], kv[0]))][:2]
            first_trades = [t for t in details_a['trades'] if t['session'] == execution]
            self.assertTrue(first_trades)
            self.assertEqual({t['symbol'] for t in first_trades if t['side'] == 'BUY'},
                             set(ranked_first))
            self.assertEqual([t for t in details_a['trades'] if t['session'] == decision], [])

            flipped = json.loads(json.dumps(base_matrix))
            flipped[decision][pool[0]], flipped[decision][pool[-1]] = \
                flipped[decision][pool[-1]], flipped[decision][pool[0]]
            _, details_b = run_variant('b', flipped)
            second_trades = [t for t in details_b['trades'] if t['session'] == execution]
            self.assertNotEqual({t['symbol'] for t in first_trades},
                                {t['symbol'] for t in second_trades})

            future_changed = json.loads(json.dumps(base_matrix))
            future_changed[dates[-1]][pool[0]] = 999.0
            _, details_c = run_variant('c', future_changed)
            past_a = [t for t in details_a['trades'] if t['session'] < dates[-1]]
            past_c = [t for t in details_c['trades'] if t['session'] < dates[-1]]
            self.assertEqual(past_a, past_c)


if __name__ == '__main__':
    unittest.main(verbosity=2)
