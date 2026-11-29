"""Synthetic IS SQLite fixtures in the real Phase-4 sealed format (synthetic only)."""
from __future__ import annotations

import json
import math
import sqlite3
from fractions import Fraction
from pathlib import Path

SCHEMA_SQL = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE sessions(date TEXT PRIMARY KEY, phase TEXT NOT NULL, ordinal INTEGER NOT NULL);
CREATE TABLE prices(symbol TEXT, date TEXT, open INTEGER, high INTEGER, low INTEGER,
                    close INTEGER, PRIMARY KEY(symbol, date));
CREATE TABLE actions(symbol TEXT, ex_date TEXT, kind TEXT, cash_per_share TEXT,
                     share_ratio TEXT, gbbq_category INTEGER,
                     PRIMARY KEY(symbol, ex_date));
CREATE TABLE factors(symbol TEXT, date TEXT, num TEXT, den TEXT, PRIMARY KEY(symbol, date));
"""


def make_database(path: Path, sessions=None, symbols=None, trend=True, partition='IS',
                  last=None, broken_factor=False, extra_symbol=None, mode='plain',
                  events=None, bad_price=False, missing_factor=False,
                  extra_actions=None) -> Path:
    sessions = sessions or [f'2025-01-{d:02d}' for d in range(1, 21)]
    symbols = symbols or [f'sh.{600000 + i}' for i in range(6)]
    events = events or []
    path = Path(path)
    path.unlink(missing_ok=True)
    db = sqlite3.connect(path)
    try:
        db.executescript(SCHEMA_SQL)
        last_date = last or sessions[-1]
        meta = {'phase': partition, 'first': sessions[0], 'last': last_date,
                'sessions': len(sessions), 'symbols': symbols}
        for key, value in meta.items():
            db.execute('INSERT INTO meta VALUES (?,?)', (key, json.dumps(value)))
        for i, day in enumerate(sessions):
            db.execute('INSERT INTO sessions VALUES (?,?,?)', (day, 'is', i))
        closes = {symbol: 10000 + 500 * j for j, symbol in enumerate(symbols)}
        gaps = {symbol: 0.0 for symbol in symbols}
        by_date_events = {}
        for event in events:
            by_date_events.setdefault(event['ex_date'], []).append(event)
        factors = {symbol: Fraction(1) for symbol in symbols}
        for i, day in enumerate(sessions):
            for j, symbol in enumerate(symbols):
                prior_close = closes[symbol]
                ret = (0.0005 * j + 0.0002 * math.cos(i + j)) if trend else 0.0
                if i > 0:
                    closes[symbol] = int(closes[symbol] * (1 + ret))
                close = closes[symbol]
                if mode == 'intraday':
                    gaps[symbol] = 0.8 * gaps[symbol] + 0.002 * math.sin(i * 0.37 + j * 1.1)
                    open_ = max(1, int(close / (1 + gaps[symbol])))
                else:
                    open_ = max(1, int(close * (1 + 0.0001 * math.sin(i + j))))
                for event in by_date_events.get(day, []):
                    if event['symbol'] != symbol:
                        continue
                    if event['kind'] == 'cash_dividend':
                        prior = Fraction(prior_close, 1000)
                        cash = Fraction(event['cash_per_share'])
                        factors[symbol] *= prior / (prior - cash)
                    else:
                        factors[symbol] *= Fraction(event['share_ratio'])
                factor = factors[symbol]
                db.execute('INSERT INTO prices VALUES (?,?,?,?,?,?)',
                           (symbol, day, open_, close + 200, max(1, close - 200), close))
                num, den = factor.numerator, factor.denominator
                if broken_factor and i == 0:
                    num, den = num + 1, den
                db.execute('INSERT INTO factors VALUES (?,?,?,?)', (symbol, day, str(num), str(den)))
        for event in events:
            db.execute('INSERT INTO actions VALUES (?,?,?,?,?,?)',
                       (event['symbol'], event['ex_date'], event['kind'],
                        str(event.get('cash_per_share', '0')),
                        str(event.get('share_ratio', '1')), 1))
        for row in extra_actions or []:
            db.execute('INSERT INTO actions VALUES (?,?,?,?,?,?)', row)
        if extra_symbol:
            db.execute('INSERT INTO prices VALUES (?,?,?,?,?,?)',
                       (extra_symbol, sessions[0], 10000, 10100, 9900, 10000))
        if bad_price:
            db.execute('UPDATE prices SET close=0 WHERE symbol=? AND date=?',
                       (symbols[0], sessions[0]))
        if missing_factor:
            db.execute('DELETE FROM factors WHERE symbol=? AND date=?', (symbols[0], sessions[0]))
        db.commit()
    finally:
        db.close()
    return path
