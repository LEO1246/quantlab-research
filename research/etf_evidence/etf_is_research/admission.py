"""Read-only admission for the sealed Phase-4 IS SQLite library.

Real format (Phase 4 ``write_db``): meta keys phase/first/last/sessions/symbols with every
value stored as JSON text; prices/factors/sessions/actions as in the sealed schema.
Real mode also requires the exact approved 20-symbol key set. Synthetic mode exists only
for the synthetic fixture and never relaxes a real run.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from fractions import Fraction
from pathlib import Path

SCHEMA = 'phase5.1-is-admission/v2'
IS_LAST = '2025-12-31'
META_KEYS = {'phase', 'first', 'last', 'sessions', 'symbols'}
APPROVED = {f'sh.{code}' for code in
            '510050 510300 510500 510880 512010 512100 512170 512480 512660 512690 '
            '512800 512880 512890 515030 515180 515790 516160 588000'.split()} | \
           {'sz.159915', 'sz.159949'}
KINDS = {'cash_dividend', 'share_change'}


class AdmissionError(Exception):
    def __init__(self, reason, detail=None, safe_output=False):
        super().__init__(f'{reason}: {detail}' if detail else reason)
        self.reason = reason
        self.detail = detail
        self.safe_output = safe_output


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def connect_ro(path: Path) -> sqlite3.Connection:
    path = Path(path)
    if not path.is_file():
        raise AdmissionError('missing_library', str(path))
    try:
        return sqlite3.connect(f'file:{path.as_posix()}?mode=ro', uri=True)
    finally:
        pass


def _meta(db):
    try:
        rows = list(db.execute('SELECT key, value FROM meta'))
    except sqlite3.Error as exc:
        raise AdmissionError('missing_meta', str(exc))
    keys = {key for key, _ in rows}
    if keys != META_KEYS:
        raise AdmissionError('meta_keys_mismatch', sorted(keys))
    meta = {}
    for key, value in rows:
        try:
            meta[key] = json.loads(value)
        except (TypeError, json.JSONDecodeError) as exc:
            raise AdmissionError('meta_not_json', f'{key}:{exc}')
    return meta


def _sessions(db, meta):
    try:
        rows = list(db.execute('SELECT date, phase, ordinal FROM sessions ORDER BY ordinal'))
    except sqlite3.Error as exc:
        raise AdmissionError('missing_sessions', str(exc))
    if not rows:
        raise AdmissionError('empty_sessions')
    dates = [row[0] for row in rows]
    if dates != sorted(dates) or len(set(dates)) != len(dates):
        raise AdmissionError('sessions_not_ascending_unique')
    if any(row[1] != 'is' for row in rows):
        raise AdmissionError('non_is_session_phase', sorted({row[1] for row in rows}))
    if [row[2] for row in rows] != list(range(len(rows))):
        raise AdmissionError('sessions_bad_ordinal')
    if meta.get('sessions') != len(dates):
        raise AdmissionError('meta_sessions_mismatch', meta.get('sessions'))
    if str(meta.get('first')) != dates[0] or str(meta.get('last')) != dates[-1]:
        raise AdmissionError('meta_dates_mismatch')
    if str(meta.get('phase')) != 'IS':
        raise AdmissionError('meta_phase_not_is', meta.get('phase'))
    if dates[-1] > IS_LAST:
        raise AdmissionError('date_beyond_is_cap', dates[-1])
    return dates


def _pool(db, meta, mode, pool):
    declared = meta.get('symbols')
    if not isinstance(declared, list) or not declared or \
            any(not isinstance(s, str) or not s for s in declared):
        raise AdmissionError('meta_symbols_invalid')
    if len(set(declared)) != len(declared):
        raise AdmissionError('meta_symbols_duplicate')
    if mode == 'real':
        if len(declared) != 20 or set(declared) != APPROVED:
            raise AdmissionError('pool_not_approved_20', sorted(set(declared) ^ APPROVED))
        chosen = list(declared)
    elif mode == 'synthetic':
        chosen = list(pool or declared)
        if len(chosen) < 5:
            raise AdmissionError('synthetic_pool_too_small', len(chosen))
        if set(chosen) != set(declared):
            raise AdmissionError('pool_not_declared', sorted(set(chosen) ^ set(declared)))
    else:
        raise AdmissionError('unknown_mode', mode)
    return chosen


def _prices_factors(db, sessions, pool):
    price_rows = list(db.execute('SELECT symbol, date, open, high, low, close FROM prices'))
    factor_rows = list(db.execute('SELECT symbol, date, num, den FROM factors'))
    session_set, pool_set = set(sessions), set(pool)
    expected = len(sessions) * len(pool)
    if len(price_rows) != expected:
        raise AdmissionError('price_matrix_incomplete', f'{len(price_rows)}/{expected}')
    if len(factor_rows) != expected:
        raise AdmissionError('factor_matrix_incomplete', f'{len(factor_rows)}/{expected}')
    prices, factors = {}, {}
    for symbol, date, open_, high, low, close in price_rows:
        if symbol not in pool_set or date not in session_set:
            raise AdmissionError('price_outside_scope', f'{symbol}:{date}')
        values = (open_, high, low, close)
        if any(not isinstance(v, int) or isinstance(v, bool) or v <= 0 for v in values):
            raise AdmissionError('price_not_positive_integer', f'{symbol}:{date}')
        prices[(symbol, date)] = values
    for symbol, date, num, den in factor_rows:
        if symbol not in pool_set or date not in session_set:
            raise AdmissionError('factor_outside_scope', f'{symbol}:{date}')
        try:
            n, d = int(num), int(den)
        except (TypeError, ValueError):
            raise AdmissionError('factor_not_integer', f'{symbol}:{date}')
        if n <= 0 or d <= 0:
            raise AdmissionError('factor_not_positive', f'{symbol}:{date}')
        factors[(symbol, date)] = (n, d)
    if len(prices) != expected or len(factors) != expected:
        raise AdmissionError('matrix_duplicate_keys')
    return prices, factors


def _actions(db, sessions, pool):
    try:
        rows = list(db.execute('SELECT symbol, ex_date, kind, cash_per_share, share_ratio '
                               'FROM actions'))
    except sqlite3.Error as exc:
        raise AdmissionError('missing_actions', str(exc))
    actions = []
    for symbol, ex_date, kind, cash, ratio in rows:
        if symbol not in set(pool):
            raise AdmissionError('action_outside_pool', symbol)
        if ex_date not in set(sessions):
            raise AdmissionError('action_outside_dates', ex_date)
        if kind not in KINDS:
            raise AdmissionError('unknown_action_kind', kind)
        try:
            value = Fraction(cash) if kind == 'cash_dividend' else Fraction(ratio)
        except (TypeError, ValueError, ZeroDivisionError):
            raise AdmissionError('action_not_numeric', f'{symbol}:{ex_date}')
        if value <= 0:
            raise AdmissionError('action_not_positive', f'{symbol}:{ex_date}')
        actions.append({'symbol': symbol, 'ex_date': ex_date, 'kind': kind,
                        'cash_per_share': str(cash), 'share_ratio': str(ratio)})
    return actions


def _verify_causal(sessions, prices, factors, actions):
    """One forward pass per symbol: stored factors must equal the causal product."""
    events = {}
    for action in actions:
        events.setdefault(action['symbol'], []).append(action)
    closes = {(symbol, date): close / 1000
              for (symbol, date), (open_, high, low, close) in prices.items()}
    for symbol in {s for s, _ in prices}:
        cumulative = Fraction(1)
        by_date = {}
        for action in events.get(symbol, []):
            by_date.setdefault(action['ex_date'], []).append(action)
        for index, date in enumerate(sessions):
            for action in by_date.get(date, []):
                if action['kind'] == 'cash_dividend':
                    previous = sessions[index - 1] if index else None
                    prior = Fraction(str(closes.get((symbol, previous), 0)))
                    cash = Fraction(action['cash_per_share'])
                    if prior <= 0 or not (0 < cash < prior):
                        raise AdmissionError('factor_not_economic', f'{symbol}:{date}')
                    cumulative *= prior / (prior - cash)
                else:
                    cumulative *= Fraction(action['share_ratio'])
            num, den = factors[(symbol, date)]
            if Fraction(num, den) != cumulative:
                raise AdmissionError('factor_not_causal_cumulative', f'{symbol}:{date}')
    return len(factors)


def _sidecars(path: Path):
    return [suffix for suffix in ('-wal', '-shm')
            if Path(str(path) + suffix).exists()]


def load_snapshot(path: Path, mode='real', pool=None) -> dict:
    """One explicit read-only transaction; immutable verified objects afterwards.

    The source must be a static SQLite file: WAL/sidecar files are refused and the file
    hash is re-checked after the transaction, so a concurrent commit cannot slip in.
    """
    path = Path(path)
    if not path.is_file():
        raise AdmissionError('missing_library', str(path))
    if _sidecars(path):
        raise AdmissionError('wal_sidecar_present', ','.join(_sidecars(path)))
    before = sha(path)
    db = connect_ro(path)
    try:
        db.execute('BEGIN')
        meta = _meta(db)
        sessions = _sessions(db, meta)
        chosen = _pool(db, meta, mode, pool)
        prices, factors = _prices_factors(db, sessions, chosen)
        actions = _actions(db, sessions, chosen)
        factor_count = _verify_causal(sessions, prices, factors, actions)
        db.execute('ROLLBACK')
    finally:
        db.close()
    after = sha(path)
    if before != after:
        raise AdmissionError('source_changed_during_snapshot')
    if _sidecars(path):
        raise AdmissionError('wal_sidecar_present', ','.join(_sidecars(path)))
    receipt = {'schema': SCHEMA, 'path': str(path), 'sha256': before, 'mode': mode,
               'sessions': len(sessions), 'first': sessions[0], 'last': sessions[-1],
               'pool': chosen, 'rows': {'prices': len(prices), 'factors': factor_count,
                                        'actions': len(actions)},
               'read_only': True, 'is_last_cap': IS_LAST}
    return {'receipt': receipt, 'sessions': sessions, 'prices': prices,
            'factors': factors, 'actions': actions}


def verify(db, path: Path, mode='real', pool=None) -> dict:
    session_rows = list(db.execute('SELECT date FROM sessions ORDER BY ordinal'))
    meta = _meta(db)
    sessions = _sessions(db, meta)
    chosen = _pool(db, meta, mode, pool)
    prices, factors = _prices_factors(db, sessions, chosen)
    actions = _actions(db, sessions, chosen)
    factor_count = _verify_causal(sessions, prices, factors, actions)
    return {'schema': SCHEMA, 'path': str(path), 'sha256': sha(path), 'mode': mode,
            'sessions': len(sessions), 'first': sessions[0], 'last': sessions[-1],
            'pool': chosen, 'rows': {'prices': len(prices), 'factors': factor_count,
                                     'actions': len(actions)},
            'read_only': True, 'is_last_cap': IS_LAST}


def admit(path: Path, mode='real', pool=None) -> dict:
    return load_snapshot(path, mode=mode, pool=pool)['receipt']
