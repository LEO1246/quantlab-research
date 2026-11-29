"""Parse TDX gbbq and cross-check it against the structured corporate-action feed.

gbbq layout (per user documentation and the tdxgbbqckz reader):
  market (0=SZ, 1=SH), code, date(YYYYMMDD = ex-date), category,
  field1..field4. For category 1 (除权除息): field1 = 每10份现金分红,
  field3 = 每10份送转股 -> share ratio = 1 + field3/10.
Values are read as float32 by the reader; comparison uses a 1e-6 tolerance against
exact rational values, and every mismatch is reported rather than rounded away.
"""
import hashlib
import json
from fractions import Fraction as F
from pathlib import Path

from tdxgbbqckz import GbbqReader

GBBQ = Path('D:/QuantLab/data/raw/tdx/gbbq')
FEED = Path('D:/QuantLab/work/active/etf-struct-actions-001/events.json')
OUT = Path('D:/QuantLab/work/active/gbbq-crosscheck-001')
POOL = ('510050 510300 510500 510880 512010 512100 512170 512480 512660 512690 '
        '512800 512880 512890 515030 515180 515790 516160 588000 159915 159949').split()
WINDOW = ('2023-01-01', '2026-11-23')
sha = lambda b: hashlib.sha256(b).hexdigest()

rows = GbbqReader().read_rows(str(GBBQ))
feed = json.loads(FEED.read_bytes())
feed_events = {(e['symbol'], e['date']): e for e in feed['events']}
assert len(feed_events) == 24

categories = {}
sel = []
for market, code, day, category, f1, f2, f3, f4 in rows:
    if code not in POOL:
        continue
    iso = f'{day // 10000:04d}-{day // 100 % 100:02d}-{day % 100:02d}'
    categories[category] = categories.get(category, 0) + 1
    if category in (1, 11) and WINDOW[0] <= iso <= WINDOW[1]:
        symbol = ('sh.' if market == 1 else 'sz.') + code
        cash = F(round(f1 * 1e6), 10 * 10 ** 6)          # 每10份 -> 每份, float32 -> 1e-6
        # category 1: cash dividend (field1 per 10 units); category 11: share change (field3 ratio)
        ratio = 1 + F(round(f3 * 1e6), 10 * 10 ** 6) if category == 1 else F(round(f3 * 1e6), 10 ** 6)
        kind = 'cash_dividend' if category == 1 else 'share_change'
        sel.append({'symbol': symbol, 'date': iso, 'kind': kind, 'cash_per_share': str(cash),
                    'share_ratio': [ratio.numerator, ratio.denominator],
                    'raw': [market, code, day, category, f1, f2, f3, f4]})

gb = {(e['symbol'], e['date']): e for e in sel}
assert len(gb) == len(sel), 'duplicate gbbq keys'
matched, cash_mismatch, ratio_mismatch, kind_mismatch = [], [], [], []
TOL = F(1, 10 ** 6)
for key, g in gb.items():
    f = feed_events.get(key)
    if f is None:
        continue
    gcash, gcand = F(g['cash_per_share']), F(*g['share_ratio'])
    fcash, fcand = F(f['cash_per_share']), F(*f['share_ratio'])
    if abs(gcash - fcash) > TOL:
        cash_mismatch.append({'key': key, 'gbbq': str(gcash), 'feed': str(fcash)})
    elif abs(gcand - fcand) > TOL:
        ratio_mismatch.append({'key': key, 'gbbq': str(gcand), 'feed': str(fcand),
                               'delta': str(gcand - fcand)})
    elif g['kind'] != f['kind']:
        kind_mismatch.append({'key': key, 'gbbq': g['kind'], 'feed': f['kind']})
    else:
        matched.append(key)
report = {
    'schema': 'quantlab/gbbq-crosscheck/v1',
    'gbbq_rows_total': len(rows),
    'gbbq_pool_rows_total': sum(1 for r in rows if r[1] in POOL),
    'gbbq_categories_for_pool': dict(sorted(categories.items())),
    'window': list(WINDOW),
    'gbbq_events_in_window': len(gb),
    'feed_events_in_window': len(feed_events),
    'matched': len(matched),
    'cash_mismatch': cash_mismatch,
    'ratio_mismatch': ratio_mismatch, 'kind_mismatch': kind_mismatch,
    'only_in_gbbq': sorted(f'{k[0]} {k[1]}' for k in set(gb) - set(feed_events)),
    'only_in_feed': sorted(f'{k[0]} {k[1]}' for k in set(feed_events) - set(gb)),
    'gbbq_sha256': sha(GBBQ.read_bytes()),
    'feed_sha256': sha(FEED.read_bytes()),
    'field_semantics': {'category': '1 = 除权除息', 'field1': '每10份现金分红', 'field3': '每10份送转股',
                        'note': 'reader returns float32; tolerance 1e-6, exact-rational comparison'},
}
OUT.mkdir(exist_ok=True)
(OUT / 'crosscheck.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print(json.dumps({k: report[k] for k in ('gbbq_rows_total', 'gbbq_pool_rows_total', 'gbbq_categories_for_pool',
                                         'gbbq_events_in_window', 'feed_events_in_window', 'matched',
                                         'cash_mismatch', 'ratio_mismatch', 'only_in_gbbq', 'only_in_feed')},
                 ensure_ascii=False, indent=1))
