"""Fetch and parse TDX gbbq via mootdx (no local TDX install required)."""
import hashlib
import json
import sys
import traceback
from pathlib import Path

OUT = Path('D:/QuantLab/work/active/tdx-gbbq-001')
OUT.mkdir(exist_ok=True)
report = {}
try:
    from mootdx.affair import Affair
    report['mootdx'] = 'imported'
    try:
        files = Affair.files()
        report['remote_files'] = str(files)[:1500]
    except Exception as exc:
        report['remote_files_error'] = f'{type(exc).__name__}: {exc}'
    try:
        result = Affair.fetch(downdir=str(OUT), filename='gbbq')
        report['fetch'] = str(result)[:500]
    except Exception as exc:
        report['fetch_error'] = f'{type(exc).__name__}: {exc}'
        report['fetch_trace'] = traceback.format_exc()[-800:]
except Exception as exc:
    report['fatal'] = f'{type(exc).__name__}: {exc}'
    report['trace'] = traceback.format_exc()[-1200:]

for path in sorted(OUT.glob('*')):
    if path.is_file():
        report.setdefault('files', {})[path.name] = {'bytes': path.stat().st_size,
                                                     'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
print(json.dumps(report, ensure_ascii=False, indent=1)[:3000])
(OUT / 'fetch-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
