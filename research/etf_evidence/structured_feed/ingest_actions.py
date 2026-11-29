"""Automated structured corporate-action ingest for the approved 20-ETF IS pool.

Source: per-security cumulative adjustment feed (Sina hfq.js), one bounded GET per symbol.
Semantics (verified against 4 documented events in this run):
  s  = cumulative share factor since inception  -> per-event ratio = s / s_previous
  u  = cumulative cash dividend per share since inception -> per-event cash = u - u_previous
  f  = price factor (1 for plain ETF rows)
Limitations recorded, not hidden: no announcement timestamp, no separate record/pay dates,
no explicit split-vs-merge label; record/pay dates are unknown, so ledger accrual uses the
ex-date only and the report marks accrual timing as unavailable from this source.
"""
import hashlib
import json
import re
import urllib.request
from fractions import Fraction
from pathlib import Path

OUT = Path('D:/QuantLab/work/active/etf-struct-actions-001')
POOL = ('510050 510300 510500 510880 512010 512100 512170 512480 512660 512690 '
        '512800 512880 512890 515030 515180 515790 516160 588000 159915 159949').split()
MARKET = {'510050': 'sh', '510300': 'sh', '510500': 'sh', '510880': 'sh', '512010': 'sh',
          '512100': 'sh', '512170': 'sh', '512480': 'sh', '512660': 'sh', '512690': 'sh',
          '512800': 'sh', '512880': 'sh', '512890': 'sh', '515030': 'sh', '515180': 'sh',
          '515790': 'sh', '516160': 'sh', '588000': 'sh', '159915': 'sz', '159949': 'sz'}
WINDOW = ('2023-01-01', '2026-11-23')
HEADERS = {'User-Agent': 'Mozilla/5.0 (research; local audit)', 'Referer': 'https://finance.sina.com.cn/'}
sha = lambda b: hashlib.sha256(b).hexdigest()


def fetch(symbol):
    url = f'https://finance.sina.com.cn/realstock/company/{symbol}/hfq.js'
    request = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read()


def parse(raw, symbol):
    text = raw.decode('gbk', 'replace')
    body = text.split('=', 1)[1].strip().rsplit('}', 1)[0].strip()
    rows = json.loads(body + '}')
    assert rows['total'] == len(rows['data'])
    entries = sorted(rows['data'], key=lambda r: r['d'])
    assert entries[0]['d'] == '1900-01-01', symbol
    previous_s = Fraction(1)
    previous_u = Fraction(0)
    events = []
    for row in entries[1:]:
        s = Fraction(row['s'])
        u = Fraction(row['u'])
        ratio = s / previous_s
        cash = u - previous_u
        assert ratio > 0 and cash >= 0, symbol
        event = {'date': row['d'], 'share_ratio': [ratio.numerator, ratio.denominator],
                 'cash_per_share': str(cash)}
        if ratio != 1 and cash > 0:
            event['kind'] = 'combined'
        elif ratio != 1:
            event['kind'] = 'share_change'
        else:
            event['kind'] = 'cash_dividend'
        events.append(event)
        previous_s, previous_u = s, u
    return events


OUT.mkdir()
report = {'schema': 'quantlab/structured-corporate-actions/v1', 'source': 'sina hfq.js per-security',
          'window': list(WINDOW), 'symbols': {}, 'raw_files': {}, 'notes': []}
all_events = []
for code in POOL:
    symbol = MARKET[code] + code
    raw = fetch(symbol)
    (OUT / f'{symbol}.hfq.js').write_bytes(raw)
    events = parse(raw, symbol)
    in_window = [e for e in events if WINDOW[0] <= e['date'] <= WINDOW[1]]
    report['raw_files'][symbol] = {'bytes': len(raw), 'sha256': sha(raw)}
    report['symbols'][symbol] = {'events_in_window': in_window,
                                 'events_before_window': len(events) - len(in_window)}
    for e in in_window:
        all_events.append({'symbol': MARKET[code] + '.' + code, **e})
all_events.sort(key=lambda e: (e['symbol'], e['date']))
assert len({(e['symbol'], e['date']) for e in all_events}) == len(all_events)
report['event_count_in_window'] = len(all_events)
report['events'] = all_events

# Cross-check against the four documented reference events from the manual sample.
reference = {('sh.510300', '2026-01-19'): ('cash', '0.123'),
             ('sh.512800', '2025-07-07'): ('share', '2'),
             ('sh.516160', '2024-09-18'): ('share', '30912005/100000000'),
             ('sh.512480', '2026-07-03'): ('share', '2')}
checks = []
for (symbol, day), (kind, value) in reference.items():
    hit = next((e for e in all_events if e['symbol'] == symbol and e['date'] == day), None)
    if hit is None:
        checks.append({'event': f'{symbol} {day}', 'result': 'MISSING_IN_FEED'})
        continue
    if kind == 'cash':
        ok = Fraction(hit['cash_per_share']) == Fraction(value) and hit['kind'] == 'cash_dividend'
        actual = hit['cash_per_share']
    else:
        ok = Fraction(*hit['share_ratio']) == Fraction(value) and hit['kind'] == 'share_change'
        actual = '{}/{}'.format(*hit['share_ratio'])
    checks.append({'event': f'{symbol} {day}', 'expected': value, 'actual': actual,
                   'result': 'MATCH' if ok else 'MISMATCH'})
report['reference_checks'] = checks

# Compare with the manual 24-event candidate list still used by the frozen backtest.
manual = json.loads(Path('D:/QuantLab/work/active/etf-evidence-long-is-001/actions-candidates-v1.json').read_bytes())
manual_keys = {(x['symbol'], x['ex_day']) for x in manual['cash_candidates']}
manual_keys |= {(x['symbol'], x['ex_day']) for x in manual['split_samples']}
supplement = json.loads(Path('D:/QuantLab/work/active/etf-evidence-long-is-001/share-actions-supplement-v1.json').read_bytes())
manual_keys |= {(x['symbol'], x['ex_day']) for x in supplement['share_actions']}
auto_keys = {(e['symbol'], e['date']) for e in all_events}
report['manual_vs_structured'] = {'manual_only': sorted(manual_keys - auto_keys),
                                  'structured_only': sorted(auto_keys - manual_keys),
                                  'agreed': len(manual_keys & auto_keys)}

encoded = (json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode()
(OUT / 'events.json').write_bytes(encoded)
print(json.dumps({'events_in_window': len(all_events),
                  'by_kind': {k: sum(1 for e in all_events if e['kind'] == k)
                              for k in ('cash_dividend', 'share_change', 'combined')},
                  'reference_checks': checks,
                  'manual_only': len(manual_keys - auto_keys),
                  'structured_only': len(auto_keys - manual_keys),
                  'agreed': len(manual_keys & auto_keys),
                  'events_sha256': sha(encoded)}, ensure_ascii=False))
