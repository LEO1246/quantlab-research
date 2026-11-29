"""Ingest TDX gbbq into the QuantLab corporate-action store.

Primary source : gbbq (category 1 = cash dividend, category 11 = share change)
Cross-check    : structured per-security adjustment feed snapshot (Sina hfq.js parse)

Two tracks are kept separate on purpose:
  * ledger track  -- event facts (ex-date, cash per share, share ratio)
  * factor track  -- derived adjustment multipliers (build_factors.py), which need raw prices
Nothing here fabricates a record/announcement time that the source does not provide.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

GBBQ = Path('D:/QuantLab/data/raw/tdx/gbbq')
FEED = Path('D:/QuantLab/work/active/etf-struct-actions-001/events.json')
PANEL = Path('D:/QuantLab/work/active/etf-evidence-long-is-001/panel.json')
OUT = Path('D:/QuantLab/work/active/etf-actions-store-001')
POOL = ('510050 510300 510500 510880 512010 512100 512170 512480 512660 512690 '
        '512800 512880 512890 515030 515180 515790 516160 588000 159915 159949').split()
WINDOW = ('2023-01-01', '2026-11-23')
CATEGORY = {1: 'cash_dividend', 11: 'share_change'}
QUANT = Decimal('0.000001')
sha = lambda b: hashlib.sha256(b).hexdigest()


def _decimal(value: float) -> Decimal:
    """gbbq is float32; quantise to 1e-6, then drop trailing zeros for stable text."""
    return Decimal(repr(value)).quantize(QUANT).normalize()


def parse_gbbq(path: Path = GBBQ) -> list[dict]:
    from tdxgbbqckz import GbbqReader

    events = []
    for market, code, day, category, f1, f2, f3, f4 in GbbqReader().read_rows(str(path)):
        if code not in POOL or category not in CATEGORY:
            continue
        iso = f'{day // 10000:04d}-{day // 100 % 100:02d}-{day % 100:02d}'
        if not (WINDOW[0] <= iso <= WINDOW[1]):
            continue
        symbol = ('sh.' if market == 1 else 'sz.') + code
        if category == 1:
            cash = _decimal(f1) / 10          # per 10 units -> per unit
            ratio = Decimal(1)
        else:
            cash = Decimal(0)
            ratio = _decimal(f3)              # category 11 stores the ratio itself
        if cash == 0 and ratio == 1:
            continue                          # non-economic row for our purpose
        events.append({'symbol': symbol, 'ex_date': iso, 'kind': CATEGORY[category],
                       'cash_per_share': str(cash), 'share_ratio': str(ratio),
                       'gbbq_category': category,
                       'raw': [market, code, day, category, f1, f2, f3, f4]})
    events.sort(key=lambda e: (e['symbol'], e['ex_date']))
    keys = {(e['symbol'], e['ex_date']) for e in events}
    assert len(keys) == len(events), 'duplicate (symbol, ex_date) in gbbq window'
    return events


def load_feed(path: Path = FEED) -> dict[tuple, dict]:
    feed = json.loads(path.read_bytes())
    return {(e['symbol'], e['date']): e for e in feed['events']}


def crosscheck(events: list[dict], feed: dict[tuple, dict], tol=Fraction(1, 10 ** 6)) -> dict:
    gb = {(e['symbol'], e['ex_date']): e for e in events}
    matched, diffs = [], []
    for key in sorted(set(gb) & set(feed)):
        g, f = gb[key], feed[key]
        gcash, gcand = Fraction(Decimal(g['cash_per_share'])), Fraction(Decimal(g['share_ratio']))
        fcash, fcand = Fraction(f['cash_per_share']), Fraction(*f['share_ratio'])
        if abs(gcash - fcash) > tol or abs(gcand - fcand) > tol or g['kind'] != f['kind']:
            diffs.append({'key': list(key), 'gbbq': [g['kind'], g['cash_per_share'], g['share_ratio']],
                          'feed': [f['kind'], f['cash_per_share'], f['share_ratio']]})
        else:
            matched.append(key)
    return {'matched': len(matched), 'differences': diffs,
            'only_in_gbbq': sorted(f'{a} {b}' for a, b in set(gb) - set(feed)),
            'only_in_feed': sorted(f'{a} {b}' for a, b in set(feed) - set(gb))}


SCHEMA = """
CREATE TABLE corporate_actions(
  symbol TEXT NOT NULL, ex_date TEXT NOT NULL, kind TEXT NOT NULL,
  cash_per_share TEXT NOT NULL, share_ratio TEXT NOT NULL,
  gbbq_category INTEGER NOT NULL, source TEXT NOT NULL, source_sha256 TEXT NOT NULL,
  raw_fields TEXT NOT NULL, PRIMARY KEY(symbol, ex_date));
CREATE TABLE store_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def write_store(events: list[dict], path: Path, meta: dict) -> None:
    path.unlink(missing_ok=True)
    db = sqlite3.connect(path)
    try:
        db.executescript(SCHEMA)
        db.executemany(
            'INSERT INTO corporate_actions VALUES (?,?,?,?,?,?,?,?,?)',
            [(e['symbol'], e['ex_date'], e['kind'], e['cash_per_share'], e['share_ratio'],
              e['gbbq_category'], 'tdx-gbbq', meta['gbbq_sha256'], json.dumps(e['raw']))
             for e in events])
        db.executemany('INSERT INTO store_meta VALUES (?,?)',
                       [(k, json.dumps(v, ensure_ascii=False)) for k, v in meta.items()])
        db.commit()
        rows = db.execute('SELECT COUNT(*) FROM corporate_actions').fetchone()[0]
        assert rows == len(events), (rows, len(events))
    finally:
        db.close()


def read_store(path: Path) -> list[dict]:
    db = sqlite3.connect(path)
    try:
        rows = list(db.execute('SELECT symbol, ex_date, kind, cash_per_share, share_ratio, '
                               'gbbq_category FROM corporate_actions ORDER BY symbol, ex_date'))
    finally:
        db.close()
    return [{'symbol': s, 'ex_date': d, 'kind': k, 'cash_per_share': c, 'share_ratio': r,
             'gbbq_category': cat} for s, d, k, c, r, cat in rows]


def run(out: Path = OUT) -> dict:
    events = parse_gbbq()
    feed = load_feed()
    check = crosscheck(events, feed)
    meta = {'window': list(WINDOW), 'pool_size': len(POOL), 'event_count': len(events),
            'gbbq_sha256': sha(GBBQ.read_bytes()), 'feed_sha256': sha(FEED.read_bytes()),
            'panel_sha256': sha(PANEL.read_bytes()), 'crosscheck': check}
    out.mkdir(parents=True, exist_ok=True)
    store = out / 'corporate_actions.sqlite3'
    write_store(events, store, meta)
    (out / 'events.json').write_text(
        json.dumps({'schema': 'quantlab/corporate-actions/v1', 'meta': meta, 'events': events},
                   ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    meta['store_sha256'] = sha(store.read_bytes())
    (out / 'ingest-receipt.json').write_text(json.dumps(meta, ensure_ascii=False, indent=2) + '\n',
                                             encoding='utf-8')
    return meta


if __name__ == '__main__':
    report = run()
    kinds = {}
    for e in read_store(OUT / 'corporate_actions.sqlite3'):
        kinds[e['kind']] = kinds.get(e['kind'], 0) + 1
    print(json.dumps({'events': report['event_count'], 'kinds': kinds,
                      'crosscheck': report['crosscheck'], 'store': report['store_sha256']},
                     ensure_ascii=False))
