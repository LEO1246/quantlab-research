"""Bounded probe: public structured fund dividend/split index (Eastmoney data interface).

Read-only. No credentials, no login, no bulk history, no local data uploaded.
Writes raw response text and a normalized extract for the 20 approved symbols only.
"""
import ast
import json
import urllib.parse
import urllib.request
from pathlib import Path

OUT = Path('D:/QuantLab/work/active/etf-struct-feed-probe-001')
URL = 'https://fund.eastmoney.com/Data/funddataIndex_Interface.aspx'
POOL = ('510050 510300 510500 510880 512010 512100 512170 512480 512660 512690 '
        '512800 512880 512890 515030 515180 515790 516160 588000 159915 159949').split()
HEADERS = {'User-Agent': 'Mozilla/5.0 (research; local audit)', 'Referer': 'https://fund.eastmoney.com/'}


def fetch(dt: str, year: str) -> str:
    query = urllib.parse.urlencode({'dt': dt, 'page': '1', 'rank': 'BZDM', 'sort': 'asc',
                                    'gs': '', 'ftype': '', 'year': year})
    request = urllib.request.Request(URL + '?' + query, headers=HEADERS)
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode('utf-8', 'replace')


def payload(text: str):
    start = text.find('[[')
    if start < 0:
        return [], None
    end = text.find('];', start)
    rows = ast.literal_eval(text[start:end + 1])
    marker = text.find('=', 0, start)
    head = text[marker + 1:text.find(';', marker)]
    try:
        total = int(ast.literal_eval(head)[0])
    except Exception:
        total = None
    return rows, total


OUT.mkdir()
report = {'endpoint': URL, 'pool_size': len(POOL), 'sources': {}}
for dt, kind in (('8', 'cash_dividend'), ('9', 'split')):
    for year in ('2023', '2024', '2025', '2026'):
        text = fetch(dt, year)
        (OUT / f'raw_{kind}_{year}.txt').write_text(text, encoding='utf-8')
        rows, total = payload(text)
        hits = [r for r in rows if str(r[1]) in POOL]
        report['sources'][f'{kind}_{year}'] = {'bytes': len(text.encode()), 'rows_on_page': len(rows),
                                               'declared_total_pages': total,
                                               'pool_hits': [{'code': str(r[1]), 'name': r[2],
                                                              'record': str(r[3]), 'ex': str(r[4]),
                                                              'amount_or_ratio': str(r[5]),
                                                              'pay': str(r[6])} for r in hits]}
print(json.dumps({k: {'rows': v['rows_on_page'], 'pages': v['declared_total_pages'],
                      'hits': len(v['pool_hits'])} for k, v in report['sources'].items()}))
(OUT / 'probe.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
