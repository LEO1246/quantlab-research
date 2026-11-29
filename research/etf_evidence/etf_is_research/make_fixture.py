"""Build the synthetic IS library and run the one-command loop."""
from __future__ import annotations

import datetime
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from etf_is_research import closed_loop            # noqa: E402
from etf_is_research.fixtures import make_database  # noqa: E402


def main(argv=None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, default=HERE / 'out_synthetic')
    parser.add_argument('--sessions', type=int, default=45)
    args = parser.parse_args(argv)
    start = datetime.date(2024, 1, 1)
    sessions = []
    cursor = start
    while len(sessions) < args.sessions:
        if cursor.weekday() < 5:
            sessions.append(cursor.isoformat())
        cursor += datetime.timedelta(days=1)
    if args.out.exists():
        import shutil
        shutil.rmtree(args.out)
    args.out.mkdir(parents=True, exist_ok=True)
    db = make_database(args.out / 'synthetic_is.sqlite3', sessions=sessions, mode='intraday')
    result = closed_loop.run(db, args.out / 'run', mode='synthetic')
    print(json.dumps({'status': result['status'],
                      'candidate': (result.get('candidate') or {}).get('id'),
                      'split': result['split']}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
