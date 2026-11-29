"""Real synthetic financial engine: 5.1 admission + 5.0 diagnostics + 4.1 pipeline."""
from __future__ import annotations

import datetime
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVIDENCE = HERE.parent
if str(EVIDENCE) not in sys.path:
    sys.path.insert(0, str(EVIDENCE))

import pipeline.run as pipe                                  # noqa: E402
from etf_is_research import admission, closed_loop           # noqa: E402
from etf_is_research.fixtures import make_database           # noqa: E402
from factor_dsl import diagnostics, dsl, signal              # noqa: E402


def weekday_sessions(count):
    start = datetime.date(2024, 1, 1)
    out, cursor = [], start
    while len(out) < count:
        if cursor.weekday() < 5:
            out.append(cursor.isoformat())
        cursor += datetime.timedelta(days=1)
    return out


class Engine:
    """One synthetic 20-symbol IS library admitted through the real 5.1 contract."""

    def __init__(self, root: Path, sessions: int = 45, perturb_back: bool = False):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.sessions = weekday_sessions(sessions)
        self.pool = sorted(admission.APPROVED)
        self.db = make_database(self.root / 'synthetic_is.sqlite3', sessions=self.sessions,
                                symbols=self.pool, mode='intraday')
        if perturb_back:
            import sqlite3
            connection = sqlite3.connect(self.db)
            try:
                connection.execute('UPDATE prices SET close = close + 12345, '
                                   'open = open + 12345 WHERE date >= ?',
                                   (self.sessions[len(self.sessions) * 2 // 3],))
                connection.commit()
            finally:
                connection.close()
        self.snapshot = admission.load_snapshot(self.db, mode='synthetic')
        self.receipt = self.snapshot['receipt']
        self.screen_days, self.validation_days = closed_loop.split_sessions(self.sessions)
        self.screen_panel = closed_loop.panel_from_snapshot(
            self.snapshot, self.screen_days, self.pool)
        self.library = closed_loop.build_library(self.screen_panel, self.screen_days)
        contract = {'pool': self.pool,
                    'segments': [self.screen_days[0], self.screen_days[-1],
                                 self.validation_days[0], self.validation_days[-1]],
                    'fee_rate': '0.0003', 'slippage_bps': 0,
                    'initial_cash': '100000', 'portfolio_budget': '10000',
                    'per_symbol_budget': '5000', 'reference': list(closed_loop.REFERENCE_EXPRESSIONS)}
        import hashlib
        contract_sha = hashlib.sha256(json.dumps(contract, sort_keys=True).encode()).hexdigest()
        self.binding = {'input_sha256': self.receipt['sha256'],
                        'sessions': len(self.sessions), 'contract_sha256': contract_sha}

    @classmethod
    def from_database(cls, database: Path, mode: str = 'real', root: Path | None = None):
        """Use an explicitly supplied, already-admitted IS SQLite file."""
        self = cls.__new__(cls)
        self.root = Path(root or Path(database).parent)
        self.db = Path(database)
        self.snapshot = admission.load_snapshot(self.db, mode=mode)
        self.receipt = self.snapshot['receipt']
        self.pool = list(self.receipt['pool'])
        self.sessions = list(self.snapshot['sessions'])
        self.screen_days, self.validation_days = closed_loop.split_sessions(self.sessions)
        self.screen_panel = closed_loop.panel_from_snapshot(
            self.snapshot, self.screen_days, self.pool)
        self.library = closed_loop.build_library(self.screen_panel, self.screen_days)
        import hashlib
        if len(self.screen_days) < 20 or len(self.validation_days) < 5:
            raise admission.AdmissionError('segments_too_short',
                                           f'{len(self.screen_days)}/{len(self.validation_days)}')
        contract = {'pool': self.pool,
                    'segments': [self.screen_days[0], self.screen_days[-1],
                                 self.validation_days[0], self.validation_days[-1]],
                    'reference': list(closed_loop.REFERENCE_EXPRESSIONS),
                    'initial_cash': '100000', 'portfolio_budget': '10000',
                    'per_symbol_budget': '5000', 'fee_rate': '0.0003',
                    'slippage_bps': 0}
        contract_sha = hashlib.sha256(json.dumps(contract, sort_keys=True).encode()).hexdigest()
        self.binding = {'input_sha256': self.receipt['sha256'],
                        'sessions': len(self.sessions), 'contract_sha256': contract_sha}
        return self

    def _factor_matrix(self, expression):
        return dsl.Evaluator(self.screen_panel).matrix(dsl.parse(expression))

    def evaluate(self, card: dict, prior_cards=()) -> dict:
        """Reference library + already-eligible cards (incl. same batch) on screen only."""
        library = dict(self.library)
        for prior in prior_cards:
            card_id, expression = prior['card_id'], prior['dsl']
            matrix = self._factor_matrix(expression)
            library[f'prior-{card_id}'] = {day: matrix[day] for day in self.screen_days}
        record = diagnostics.evaluate({'id': card['card_id'], 'expression': card['dsl']},
                                      self.screen_panel, library)
        return record

    def qualifies(self, record: dict) -> bool:
        return (record['status'] == 'ok'
                and record['ic']['mean'] is not None and record['ic']['mean'] > 0
                and record['groups']['monotonicity'] is not None
                and record['groups']['monotonicity'] > 0
                and record['ic']['icir'] is not None
                and record['turnover']['mean'] is not None)

    def validate(self, card: dict, out: Path) -> dict:
        full_panel = closed_loop.panel_from_snapshot(self.snapshot, self.sessions, self.pool)
        matrix = dsl.Evaluator(full_panel).matrix(dsl.parse(card['dsl']))
        payload = signal.build(card['card_id'], self.validation_days, self.pool, matrix,
                               self.receipt['sha256'])
        signal.validate(payload, sessions=self.validation_days, symbols=self.pool)
        out = Path(out)
        out.mkdir(parents=True, exist_ok=True)
        signal_path = out / 'factor_signal.json'
        signal_path.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        rows, factors = [], {}
        for (symbol, date), ohlc in self.snapshot['prices'].items():
            if date in set(self.validation_days) and symbol in set(self.pool):
                rows.append({'symbol': symbol, 'session': date, 'raw_ohlc': list(ohlc),
                             'bar_proxy_allowed': True, 'state': 'BAR_OPEN_PROXY'})
        for (symbol, date), (num, den) in self.snapshot['factors'].items():
            factors.setdefault(symbol, {})[date] = [num, den]
        panel_path = out / 'panel.json'
        panel_path.write_text(json.dumps({'partition': 'IS',
                                          'sessions': self.validation_days,
                                          'symbols': self.pool, 'rows': rows}), encoding='utf-8')
        factors_path = out / 'factors.json'
        factors_path.write_text(json.dumps({'cumulative': factors}), encoding='utf-8')
        actions_path = out / 'actions.sqlite3'
        import sqlite3
        db = sqlite3.connect(actions_path)
        try:
            db.execute('CREATE TABLE corporate_actions(symbol TEXT, ex_date TEXT, kind TEXT, '
                       'cash_per_share TEXT, share_ratio TEXT)')
            for action in self.snapshot['actions']:
                if action['ex_date'] in set(self.validation_days):
                    db.execute('INSERT INTO corporate_actions VALUES (?,?,?,?,?)',
                               (action['symbol'], action['ex_date'], action['kind'],
                                action['cash_per_share'], action['share_ratio']))
            db.commit()
        finally:
            db.close()
        config = {'schema': pipe.VERSION,
                  'inputs': {'panel': str(panel_path), 'factors': str(factors_path),
                             'actions_db': str(actions_path)},
                  'run': {'gbbq_ingest': False}, 'pool': self.pool,
                  'window': {'first': self.validation_days[0],
                             'last': self.validation_days[-1]},
                  'initial_cash': '100000', 'portfolio_budget': '10000',
                  'per_symbol_budget': '5000', 'fee_rate': '0.0003', 'slippage_bps': 0,
                  'strategy': {'type': 'external_signal', 'signal_path': str(signal_path)}}
        config_path = out / 'config.json'
        config_path.write_text(json.dumps(config, ensure_ascii=False), encoding='utf-8')
        summary = pipe.run_pipeline(config_path, out / 'pipeline')
        return {'digest': summary['digest'], 'metrics': summary['metrics'],
                'signal_sha256': pipe.sha(signal_path)}
