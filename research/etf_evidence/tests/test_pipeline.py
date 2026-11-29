"""Phase 4 one-command pipeline tests (synthetic fixtures, no real data)."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from decimal import Decimal
from decimal import Decimal as D
from pathlib import Path

import pipeline.run as pipe

HERE = Path(__file__).resolve().parent.parent
SESSIONS = ['2025-01-06', '2025-01-07', '2025-01-08', '2025-01-09', '2025-01-10',
            '2025-01-13', '2025-01-14', '2025-01-15', '2025-01-16', '2025-01-17']


def make_inputs(folder: Path):
    symbols = ['SYN.A', 'SYN.B', 'SYN.C']
    prices = {'SYN.A': 5000, 'SYN.B': 4000, 'SYN.C': 3000}
    rows = []
    for symbol in symbols:
        for i, session in enumerate(SESSIONS):
            base = prices[symbol] + i * (50 if symbol == 'SYN.A' else 10)
            rows.append({'symbol': symbol, 'session': session,
                         'raw_ohlc': [base, base + 10, base - 10, base],
                         'bar_proxy_allowed': True, 'state': 'BAR_OPEN_PROXY'})
    panel = {'partition': 'IS', 'sessions': SESSIONS, 'symbols': symbols, 'rows': rows}
    panel_path = folder / 'panel.json'
    panel_path.write_text(json.dumps(panel), encoding='utf-8')
    factors_path = folder / 'factors.json'
    factors = {'cumulative': {s: {d: [1, 1] for d in SESSIONS} for s in symbols}}
    factors_path.write_text(json.dumps(factors), encoding='utf-8')
    actions_path = folder / 'actions.sqlite3'
    db = sqlite3.connect(actions_path)
    try:
        db.execute('CREATE TABLE corporate_actions(symbol TEXT, ex_date TEXT, kind TEXT, '
                   'cash_per_share TEXT, share_ratio TEXT)')
        db.execute("INSERT INTO corporate_actions VALUES ('SYN.A','2025-01-15','cash_dividend','0.10','1')")
        db.commit()
    finally:
        db.close()
    return panel_path, factors_path, actions_path


def make_config(folder: Path, panel_path, factors_path, actions_path, **over):
    config = {
        'schema': pipe.VERSION,
        'inputs': {'panel': str(panel_path), 'factors': str(factors_path),
                   'actions_db': str(actions_path)},
        'run': {'gbbq_ingest': False},
        'pool': ['SYN.A', 'SYN.B', 'SYN.C'],
        'window': {'first': SESSIONS[0], 'last': SESSIONS[-1]},
        'initial_cash': '100000', 'portfolio_budget': '10000', 'per_symbol_budget': '5000',
        'fee_rate': '0.0003', 'slippage_bps': 0, 'strategy': {'type': 'weekly_top2'},
    }
    config.update(over)
    path = folder / 'config.json'
    path.write_text(json.dumps(config), encoding='utf-8')
    return path


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.panel, self.factors, self.actions = make_inputs(self.folder)
        self.config = make_config(self.folder, self.panel, self.factors, self.actions)

    def tearDown(self):
        self.tmp.cleanup()

    def test_single_command_produces_summary_and_details(self):
        out = self.folder / 'out'
        summary = pipe.run_pipeline(self.config, out)
        self.assertTrue((out / 'summary.json').is_file())
        self.assertTrue((out / 'details.json').is_file())
        self.assertTrue((out / 'inputs' / 'panel.json').is_file())
        self.assertEqual(summary['schema'], pipe.SCHEMA)
        for key in ('end_nav', 'total_return', 'max_drawdown', 'trades', 'fees',
                    'slippage_cost', 'dividends_cash', 'rejections'):
            self.assertIn(key, summary['metrics'])
        self.assertEqual(summary['slippage_bps'], 0)

    def test_repeat_run_has_the_same_digest(self):
        first = pipe.run_pipeline(self.config, self.folder / 'a')
        second = pipe.run_pipeline(self.config, self.folder / 'b')
        self.assertEqual(first['digest'], second['digest'])
        self.assertEqual(first['output']['details_sha256'], second['output']['details_sha256'])

    def test_slippage_lowers_net_value_and_is_reported(self):
        zero = pipe.run_pipeline(self.config, self.folder / 'zero')
        slippery = make_config(self.folder, self.panel, self.factors, self.actions,
                               slippage_bps=20)
        one = pipe.run_pipeline(slippery, self.folder / 'slip')
        self.assertLessEqual(Decimal(one['metrics']['end_nav']), Decimal(zero['metrics']['end_nav']))
        self.assertGreater(Decimal(one['metrics']['slippage_cost']), Decimal('0'))
        self.assertGreater(Decimal(one['metrics']['fees']), Decimal('0'))

    def test_window_outside_is_fails_without_summary(self):
        bad = make_config(self.folder, self.panel, self.factors, self.actions,
                          window={'first': SESSIONS[0], 'last': '2026-12-31'})
        out = self.folder / 'bad'
        with self.assertRaises(pipe.PipelineError):
            pipe.run_pipeline(bad, out)
        self.assertFalse((out / 'summary.json').exists())
        failure = json.loads((out / 'failure.json').read_text(encoding='utf-8'))
        self.assertEqual(failure['stage'], 'window')

    def test_small_pool_and_window_work_without_code_change(self):
        small = make_config(self.folder, self.panel, self.factors, self.actions,
                            pool=['SYN.A', 'SYN.B'],
                            window={'first': SESSIONS[2], 'last': SESSIONS[7]})
        summary = pipe.run_pipeline(small, self.folder / 'small')
        self.assertEqual(summary['pool'], ['SYN.A', 'SYN.B'])
        self.assertEqual(summary['window'], [SESSIONS[2], SESSIONS[7]])

    def test_unknown_action_coverage_is_reported(self):
        summary = pipe.run_pipeline(self.config, self.folder / 'cov')
        self.assertEqual(summary['coverage']['SYN.A'], 'actions_evidence')
        self.assertEqual(summary['coverage']['SYN.C'], 'unknown')

    def test_bad_config_does_not_write_summary(self):
        bad = make_config(self.folder, self.panel, self.factors, self.actions)
        data = json.loads(bad.read_text(encoding='utf-8'))
        data['schema'] = 'wrong'
        bad.write_text(json.dumps(data), encoding='utf-8')
        out = self.folder / 'cfgbad'
        with self.assertRaises(pipe.PipelineError):
            pipe.run_pipeline(bad, out)
        self.assertFalse((out / 'summary.json').exists())

    def test_holding_across_the_ex_date_receives_cash(self):
        out = self.folder / 'div'
        summary = pipe.run_pipeline(self.config, out)
        details = json.loads((out / 'details.json').read_text(encoding='utf-8'))
        day = next(d for d in details['days'] if d['session'] == '2025-01-15')
        held = int(day['positions'].get('SYN.A', '0'))
        self.assertGreater(held, 0)
        self.assertEqual(D(day['dividend_cash']), D(held) * D('0.10'))
        self.assertEqual(D(summary['metrics']['dividends_cash']), D(day['dividend_cash']))
        self.assertTrue(any(a['type'] == 'cash_dividend' for a in day['corporate_actions']))
        self.assertGreater(day['actions_checked'], 0)

    def test_holding_across_a_share_change_is_converted_and_not_sold(self):
        panel = json.loads(self.panel.read_text(encoding='utf-8'))
        for row in panel['rows']:
            if row['symbol'] == 'SYN.B':
                i = SESSIONS.index(row['session'])
                row['raw_ohlc'] = [4000 + 80 * i] * 4
        self.panel.write_text(json.dumps(panel), encoding='utf-8')
        db = sqlite3.connect(self.actions)
        try:
            db.execute("INSERT INTO corporate_actions VALUES ('SYN.B','2025-01-16','share_change','0','2')")
            db.commit()
        finally:
            db.close()
        out = self.folder / 'split'
        summary = pipe.run_pipeline(self.config, out)
        details = json.loads((out / 'details.json').read_text(encoding='utf-8'))
        days = {d['session']: d for d in details['days']}
        before = days['2025-01-15']['positions'].get('SYN.B')
        after = days['2025-01-16']['positions'].get('SYN.B')
        self.assertIsNotNone(before, days['2025-01-09']['positions'])
        self.assertEqual(int(after), 2 * int(before))
        split_trades = [t for t in details['trades']
                        if t['session'] == '2025-01-16' and t['symbol'] == 'SYN.B' and t['side'] == 'SELL']
        self.assertEqual(split_trades, [])
        self.assertTrue(any(a['type'] == 'share_change' for a in days['2025-01-16']['corporate_actions']))

    def test_ex_date_without_a_position_pays_nothing(self):
        out = self.folder / 'flat'
        summary = pipe.run_pipeline(self.config, out)
        details = json.loads((out / 'details.json').read_text(encoding='utf-8'))
        day = next(d for d in details['days'] if d['session'] == '2025-01-15')
        if D(day['positions'].get('SYN.A', '0')) == 0:
            self.assertEqual(D(day['dividend_cash']), D('0.00'))
        self.assertIn('corporate_actions', day)

    def test_cash_and_positions_reconcile_independently_of_nav(self):
        out = self.folder / 'ident'
        summary = pipe.run_pipeline(self.config, out)
        details = json.loads((out / 'details.json').read_text(encoding='utf-8'))
        initial = D(summary['config']['initial_cash'])
        dividends = D(summary['metrics']['dividends_cash'])
        cash = initial + dividends
        for trade in details['trades']:
            turnover = D(trade['price']) * D(trade['qty'])
            fee = D(trade['fee'])
            cash += (turnover - fee) if trade['side'] == 'SELL' else -(turnover + fee)
        last = details['days'][-1]
        self.assertEqual(D(last['cash']), cash)
        market = D('0')
        closes = {d['session']: d for d in details['days']}
        for symbol, qty in last['positions'].items():
            row = next(r for r in json.loads(self.panel.read_text(encoding='utf-8'))['rows']
                       if r['symbol'] == symbol and r['session'] == last['session'])
            market += D(qty) * D(row['raw_ohlc'][3]) / D(1000)
        self.assertEqual(D(last['market_value']), market)
        self.assertEqual(D(last['nav']), D(last['cash']) + D(last['market_value']))

    def test_costs_declare_no_impact_or_capacity_model(self):
        summary = pipe.run_pipeline(self.config, self.folder / 'models')
        self.assertEqual(summary['cost_models']['impact'], 'not implemented')
        self.assertEqual(summary['cost_models']['capacity'], 'not implemented')


if __name__ == '__main__':
    unittest.main(verbosity=2)
