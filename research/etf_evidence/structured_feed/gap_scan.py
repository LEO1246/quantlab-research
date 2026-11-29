"""Gap scanner: flag unexplained price jumps that may be missing corporate actions.

Rule (research heuristic, not proof): a 12%+ absolute gap from prior close to next open
with no structured action on that date is surfaced for review. Limit-day moves and news
also trigger it, so alerts are review leads, not omissions.
"""
import collections
import hashlib
import json
from fractions import Fraction as F
from pathlib import Path

DATA = Path('D:/QuantLab/work/active/etf-evidence-long-is-001')
ACTIONS = Path('D:/QuantLab/work/active/etf-struct-actions-001/events.json')
panel = json.loads((DATA / 'panel.json').read_bytes())
assert panel['partition'] == 'IS'
events = json.loads(ACTIONS.read_bytes())
known = {(e['symbol'], e['date']) for e in events['events']}
prices = {(r['symbol'], r['session']): r for r in panel['rows']}
threshold = F(12, 100)
alerts = []
for symbol in panel['symbols']:
    for previous, day in zip(panel['sessions'], panel['sessions'][1:]):
        a, b = prices[symbol, previous], prices[symbol, day]
        if not (a['bar_proxy_allowed'] and b['bar_proxy_allowed']):
            continue
        close, opening = a['raw_ohlc'][3], b['raw_ohlc'][0]
        gap = F(opening, close) - 1
        if abs(gap) >= threshold:
            alerts.append({'symbol': symbol, 'from': previous, 'to': day,
                           'gap_pct': float(100 * gap), 'known_action': (symbol, day) in known})
alerts.sort(key=lambda x: (x['symbol'], x['to']))
by_symbol = collections.Counter(a['symbol'] for a in alerts)
unexplained = [a for a in alerts if not a['known_action']]
report = {'schema': 'quantlab/gap-scan/v1', 'threshold_pct': 12, 'pairs_scanned': len(panel['symbols']) * (len(panel['sessions']) - 1),
          'alerts': len(alerts), 'explained_by_structured_action': len(alerts) - len(unexplained),
          'unexplained': len(unexplained), 'by_symbol': dict(by_symbol),
          'detail': alerts, 'interpretation': 'review leads only; limit days and news also trigger',
          'panel_sha256': hashlib.sha256((DATA / 'panel.json').read_bytes()).hexdigest(),
          'events_sha256': hashlib.sha256(ACTIONS.read_bytes()).hexdigest()}
out = Path('D:/QuantLab/work/active/etf-gap-scan-001'); out.mkdir(exist_ok=True)
(out / 'gap-scan.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print(json.dumps({k: report[k] for k in ('pairs_scanned', 'alerts', 'explained_by_structured_action', 'unexplained', 'by_symbol')}, ensure_ascii=False))
