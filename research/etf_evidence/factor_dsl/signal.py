"""Versioned after-close factor signal matrix and its strict axis validation."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

SCHEMA = 'phase5.0-factor-signal/v1'


def _no_duplicate_keys(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(f'duplicate JSON key: {key}')
        data[key] = value
    return data


def load(path: Path) -> dict:
    """Parse a signal file, rejecting duplicate keys and missing required fields."""
    try:
        payload = json.loads(Path(path).read_text(encoding='utf-8'),
                             object_pairs_hook=_no_duplicate_keys)
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f'cannot read signal: {exc}')
    if not isinstance(payload, dict):
        raise ValueError('signal root must be a JSON object')
    for field in ('schema', 'version', 'candidate_id', 'availability', 'sessions',
                  'symbols', 'values', 'input_fingerprint', 'signal_fingerprint'):
        if field not in payload:
            raise ValueError(f'signal is missing {field}')
    if not isinstance(payload['version'], str) or not payload['version']:
        raise ValueError('signal version must be a non-empty string')
    if not isinstance(payload['candidate_id'], str) or not payload['candidate_id']:
        raise ValueError('signal candidate_id must be a non-empty string')
    for field in ('input_fingerprint', 'signal_fingerprint'):
        value = payload[field]
        if not isinstance(value, str) or len(value) != 64 or \
                any(ch not in '0123456789abcdef' for ch in value):
            raise ValueError(f'{field} must be a 64-char lowercase hex digest')
    return validate(payload)


def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return False
    return math.isfinite(number)


def _fingerprint(values):
    blob = json.dumps(values, sort_keys=True, default=str).encode()
    return hashlib.sha256(blob).hexdigest()


def canonical_matrix(sessions, symbols, matrix) -> dict:
    """One normalisation for both diagnostics and the exported signal (float or None)."""
    values = {}
    for session in sessions:
        row = matrix.get(session, {})
        values[session] = {symbol: (None if row.get(symbol) is None else float(row[symbol]))
                           for symbol in symbols}
    return values


def fingerprint(values: dict) -> str:
    return _fingerprint(values)


def build(candidate_id: str, sessions, symbols, matrix, input_fingerprint: str) -> dict:
    sessions = list(sessions)
    symbols = list(symbols)
    values = canonical_matrix(sessions, symbols, matrix)
    return {'schema': SCHEMA, 'version': 'phase5.0/v1', 'candidate_id': candidate_id,
            'availability': 'after_close', 'sessions': sessions, 'symbols': symbols,
            'values': values, 'input_fingerprint': input_fingerprint,
            'signal_fingerprint': _fingerprint(values)}


def validate(payload, sessions=None, symbols=None):
    """Reject wrong axes, duplicate rows/symbols, missing rows and non-finite values."""
    if payload.get('schema') != SCHEMA:
        raise ValueError('signal schema mismatch')
    if payload.get('availability') != 'after_close':
        raise ValueError('signal must be after_close')
    days = payload.get('sessions')
    names = payload.get('symbols')
    if not isinstance(days, list) or not days or not all(
            isinstance(item, str) and item for item in days):
        raise ValueError('sessions must be a non-empty list of strings')
    if days != sorted(days) or len(set(days)) != len(days):
        raise ValueError('sessions must be ascending and unique')
    if not isinstance(names, list) or not names or not all(
            isinstance(item, str) and item for item in names):
        raise ValueError('symbols must be a non-empty list of strings')
    if len(set(names)) != len(names):
        raise ValueError('symbols must be unique')
    if any(not str(s).startswith(('sh.', 'sz.')) for s in names):
        raise ValueError('symbol keys must use sh./sz. prefixes')
    if sessions is not None and list(sessions) != days:
        raise ValueError('signal sessions do not match the pipeline calendar')
    if symbols is not None and list(symbols) != names:
        raise ValueError('signal symbols do not match the pool')
    values = payload.get('values')
    if not isinstance(values, dict):
        raise ValueError('values must be an object keyed by session')
    if set(values) != set(days):
        raise ValueError('values must have exactly one row per session')
    for day in days:
        row = values[day]
        if not isinstance(row, dict):
            raise ValueError(f'row {day} must be an object of symbol -> value')
        if set(row) != set(names):
            raise ValueError(f'row {day} does not carry exactly the declared symbols')
        for symbol, value in row.items():
            if value is None:
                continue
            if not _finite_number(value):
                raise ValueError(f'{day}/{symbol} is not a finite number or null')
    if payload.get('signal_fingerprint') != _fingerprint(values):
        raise ValueError('signal fingerprint does not match the values')
    return payload
