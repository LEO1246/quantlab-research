"""Derive the back-adjustment factor track from the action store plus raw closes.

Rules kept identical to the already-audited research convention:
  * cash dividend on ex-date d: multiplier = C(d-1) / (C(d-1) - cash)   (old anchor kept)
  * share change on ex-date d : multiplier = announced ratio
  * the multiplier applies to d and later sessions only; d-1 and earlier are untouched
  * exact rational arithmetic; no float ever reaches a factor
The factor is only known from the ex-date onward here, because gbbq carries no
announcement timestamp. That is a documented limitation, not a PIT certification.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from fractions import Fraction
from pathlib import Path

STORE = Path('D:/QuantLab/work/active/etf-actions-store-001/corporate_actions.sqlite3')
PANEL = Path('D:/QuantLab/work/active/etf-evidence-long-is-001/panel.json')
OUT = Path('D:/QuantLab/work/active/etf-factors-002')
sha = lambda b: hashlib.sha256(b).hexdigest()


def load_events(store: Path = STORE) -> list[dict]:
    db = sqlite3.connect(store)
    try:
        rows = list(db.execute(
            'SELECT symbol, ex_date, kind, cash_per_share, share_ratio '
            'FROM corporate_actions ORDER BY symbol, ex_date'))
    finally:
        db.close()
    return [{'symbol': s, 'ex_date': d, 'kind': k, 'cash_per_share': c, 'share_ratio': r}
            for s, d, k, c, r in rows]


def load_panel(path: Path = PANEL):
    panel = json.loads(path.read_bytes())
    assert panel['partition'] == 'IS'
    sessions = panel['sessions']
    closes = {(r['symbol'], r['session']): r['raw_ohlc'][3] for r in panel['rows']}
    return panel['symbols'], sessions, closes


def build(events: list[dict], symbols, sessions, closes) -> dict:
    index = {s: i for i, s in enumerate(sessions)}
    per_event = []
    for e in events:
        symbol, day = e['symbol'], e['ex_date']
        position = index[day]
        if position == 0:
            raise ValueError(f'no previous session for the first session {day} ({symbol})')
        previous = sessions[position - 1]
        prior = Fraction(closes[symbol, previous], 1000)
        if e['kind'] == 'cash_dividend':
            cash = Fraction(e['cash_per_share'])
            if not (0 < cash < prior):
                raise ValueError(f'cash {cash} not economic against prior close {prior} for {symbol} {day}')
            factor = prior / (prior - cash)
        else:
            factor = Fraction(e['share_ratio'])
        per_event.append({**e, 'prior_session': previous, 'prior_close': str(prior),
                          'factor_ratio': [factor.numerator, factor.denominator],
                          'factor': str(float(factor))})
    series = {}
    for symbol in symbols:
        cumulative = Fraction(1)
        row = {}
        by_day = {e['ex_date']: e for e in per_event if e['symbol'] == symbol}
        for day in sessions:
            if day in by_day:
                cumulative *= Fraction(*by_day[day]['factor_ratio'])
            row[day] = [cumulative.numerator, cumulative.denominator]
        series[symbol] = row
    return {'per_event': per_event, 'cumulative': series}


def adjusted(symbol, sessions, closes, cumulative, start, end) -> dict:
    out = {}
    for day in sessions:
        if not (start <= day <= end):
            continue
        factor = Fraction(*cumulative[symbol][day])
        out[day] = str(Fraction(closes[symbol, day], 1000) * factor)
    return out


def run(out: Path = OUT) -> dict:
    events = load_events()
    symbols, sessions, closes = load_panel()
    built = build(events, symbols, sessions, closes)
    receipt = {
        'schema': 'quantlab/adjustment-factors/v2',
        'store_sha256': sha(STORE.read_bytes()),
        'panel_sha256': sha(PANEL.read_bytes()),
        'events': len(built['per_event']),
        'cash_events': sum(1 for e in built['per_event'] if e['kind'] == 'cash_dividend'),
        'share_events': sum(1 for e in built['per_event'] if e['kind'] == 'share_change'),
        'pit_status': 'ex-date onward only; gbbq has no announcement timestamp',
        'arithmetic': 'exact rational; float only for display',
    }
    out.mkdir(parents=True, exist_ok=True)
    payload = {'meta': receipt, **built}
    (out / 'factors.json').write_text(json.dumps(payload, ensure_ascii=False) + '\n', encoding='utf-8')
    receipt['factors_sha256'] = sha((out / 'factors.json').read_bytes())
    (out / 'receipt.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + '\n',
                                      encoding='utf-8')
    return receipt, built


if __name__ == '__main__':
    receipt, built = run()
    probe = next(e for e in built['per_event'] if e['symbol'] == 'sh.510300' and e['ex_date'] == '2026-01-19')
    print(json.dumps({**receipt, 'probe_510300_20260119': {'prior_close': probe['prior_close'],
                                                           'factor_ratio': probe['factor_ratio']}},
                     ensure_ascii=False))
