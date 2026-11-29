"""Probe Sina per-symbol adjustment-factor feed (structured, per security)."""
import json
import re
import urllib.request
from pathlib import Path

OUT = Path('D:/QuantLab/work/active/etf-struct-feed-probe-001')
SYMBOLS = ['sh510300', 'sz159915', 'sh512800', 'sh516160', 'sh512480', 'sh510050']
HEADERS = {'User-Agent': 'Mozilla/5.0 (research; local audit)', 'Referer': 'https://finance.sina.com.cn/'}
report = {}
for symbol in SYMBOLS:
    url = f'https://finance.sina.com.cn/realstock/company/{symbol}/hfq.js'
    request = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
    except Exception as exc:
        report[symbol] = {'error': type(exc).__name__ + ': ' + str(exc)}
        continue
    (OUT / f'hfq_{symbol}.js').write_bytes(raw)
    text = raw.decode('gbk', 'replace')
    body = text.split('=', 1)[1].strip() if '=' in text else ''
    body = body.rsplit('}', 1)[0].strip()
    dates = re.findall(r'"(\d{4}-\d{2}-\d{2})"', body)
    report[symbol] = {'bytes': len(raw), 'head': text[:120].replace('\n', ' '),
                      'event_dates_in_window': [d for d in dates if '2023' <= d <= '2026-11-23'],
                      'total_dates': len(dates)}
print(json.dumps(report, ensure_ascii=False, indent=1)[:4000])
(OUT / 'hfq_probe.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
