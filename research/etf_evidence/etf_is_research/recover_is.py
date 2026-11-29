"""Narrow recovery: copy one sealed IS library, excluding only post-cap actions.

The source is read in a single read-only transaction; its hash is checked before and
after. Only ``actions`` rows with ``ex_date`` after the IS cap are dropped (counted, not
shown); every other row and the whole date axis/pool must survive. The copy is admitted
with the real mode before it is published; on any anomaly no copy is left behind.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from etf_is_research import admission            # noqa: E402

VERSION = 'phase5.1-is-recovery/v1'
SCHEMA_SQL = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE sessions(date TEXT PRIMARY KEY, phase TEXT NOT NULL, ordinal INTEGER NOT NULL);
CREATE TABLE prices(symbol TEXT, date TEXT, open INTEGER, high INTEGER, low INTEGER,
                    close INTEGER, PRIMARY KEY(symbol, date));
CREATE TABLE actions(symbol TEXT, ex_date TEXT, kind TEXT, cash_per_share TEXT,
                     share_ratio TEXT, gbbq_category INTEGER,
                     PRIMARY KEY(symbol, ex_date));
CREATE TABLE factors(symbol TEXT, date TEXT, num TEXT, den TEXT, PRIMARY KEY(symbol, date));
"""


class RecoveryError(Exception):
    def __init__(self, reason, detail=None):
        super().__init__(f'{reason}: {detail}' if detail else reason)
        self.reason = reason
        self.detail = detail


def _read_source(source: Path):
    if not source.is_file():
        raise RecoveryError('missing_source', str(source))
    for suffix in ('-wal', '-shm'):
        if Path(str(source) + suffix).exists():
            raise RecoveryError('unsafe_sidecar', suffix)
    before = admission.sha(source)
    db = admission.connect_ro(source)
    try:
        db.execute('BEGIN')
        meta = dict(db.execute('SELECT key, value FROM meta'))
        sessions = list(db.execute('SELECT date, phase, ordinal FROM sessions ORDER BY ordinal'))
        prices = list(db.execute('SELECT symbol, date, open, high, low, close FROM prices'))
        factors = list(db.execute('SELECT symbol, date, num, den FROM factors'))
        excluded = db.execute('SELECT COUNT(*) FROM actions WHERE ex_date > ?',
                              (admission.IS_LAST,)).fetchone()[0]
        actions = list(db.execute('SELECT symbol, ex_date, kind, cash_per_share, share_ratio, '
                                  'gbbq_category FROM actions WHERE ex_date <= ?',
                                  (admission.IS_LAST,)))
        db.execute('ROLLBACK')
    finally:
        db.close()
    after = admission.sha(source)
    if before != after:
        raise RecoveryError('source_changed_during_read')
    if any(Path(str(source) + suffix).exists() for suffix in ('-wal', '-shm')):
        raise RecoveryError('unsafe_sidecar', 'appeared during read')
    dates = [row[0] for row in sessions]
    if dates != sorted(dates) or len(set(dates)) != len(dates):
        raise RecoveryError('source_sessions_not_ascending_unique')
    for index, (date, phase, ordinal) in enumerate(sessions):
        if phase != 'is':
            raise RecoveryError('source_sessions_phase', f'row {index} is not is')
        if ordinal != index:
            raise RecoveryError('source_sessions_ordinal', f'row {index} ordinal mismatch')
    return before, meta, sessions, prices, factors, actions, excluded


def _write_copy(target: Path, meta, sessions, prices, factors, actions):
    db = sqlite3.connect(target)
    try:
        db.executescript(SCHEMA_SQL)
        db.executemany('INSERT INTO meta VALUES (?,?)', sorted(meta.items()))
        db.executemany('INSERT INTO sessions VALUES (?,?,?)', sessions)
        db.executemany('INSERT INTO prices VALUES (?,?,?,?,?,?)', prices)
        db.executemany('INSERT INTO factors VALUES (?,?,?,?)', factors)
        db.executemany('INSERT INTO actions VALUES (?,?,?,?,?,?)', actions)
        db.commit()
    finally:
        db.close()


def _seed_staging(out: Path) -> Path:
    """Staging directory on the output's own volume, never under the final name."""
    out.parent.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f'.{out.name}.staging-', dir=out.parent))


def _publish_file(staged: Path, final: Path):
    """Atomic no-overwrite publication on the same volume (hard link)."""
    if final.exists() or final.is_symlink():
        raise RecoveryError('output_not_fresh', f'exists: {final}')
    os.link(staged, final)


def recover(source: Path, out: Path) -> dict:
    source, out = Path(source), Path(out)
    if out.resolve() == source.resolve() or source.resolve().is_relative_to(out.resolve()):
        raise RecoveryError('output_aliases_source', str(out))
    if out.exists():
        # contract: the output directory must not exist beforehand; never write into it
        raise RecoveryError('output_not_fresh', str(out))
    out.parent.mkdir(parents=True, exist_ok=True)
    staging = _seed_staging(out)
    staged_db = staging / 'is_dataset.sqlite3'
    staged_receipt = staging / 'recovery_receipt.json'
    published_db = out / 'is_dataset.sqlite3'
    published_receipt = out / 'recovery_receipt.json'
    receipt_written = False
    receipt_identity = None
    out_created = False
    try:
        before, meta, sessions, prices, factors, actions, excluded = _read_source(source)
        dates = [row[0] for row in sessions]
        kept = []
        for row in actions:
            if row[1] not in set(dates):
                raise RecoveryError('action_outside_axis', 'kept action not on the session axis')
            kept.append(row)
        _write_copy(staged_db, meta, sessions, prices, factors, kept)
        try:
            check = admission.admit(staged_db, mode='real')
        except admission.AdmissionError as exc:
            raise RecoveryError('copy_failed_admission', f'{exc.reason}: {exc.detail}')
        if check['sessions'] != len(sessions) or check['last'] != dates[-1]:
            raise RecoveryError('copy_changed_axis')
        after = admission.sha(source)
        if after != before:
            raise RecoveryError('source_changed_after_read')
        if any(Path(str(source) + suffix).exists() for suffix in ('-wal', '-shm')):
            raise RecoveryError('unsafe_sidecar', 'appeared during read')
        payload = {'schema': VERSION, 'status': 'ok',
                   'source': {'path': str(source), 'sha256_before': before,
                              'sha256_after': after},
                   'copy': {'path': str(published_db), 'sha256': admission.sha(staged_db),
                            'mode': 'real', 'sessions': check['sessions'],
                            'first': check['first'], 'last': check['last'],
                            'pool_size': len(check['pool']),
                            'prices': check['rows']['prices'],
                            'factors': check['rows']['factors'],
                            'actions_kept': len(kept)},
                   'excluded': {'table': 'actions', 'reason': 'ex_date > IS_LAST',
                                'is_last': admission.IS_LAST, 'count': excluded},
                   'untouched': ['meta', 'sessions', 'prices', 'factors'],
                   'published': True}
        try:
            staged_receipt.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                      encoding='utf-8')
        except OSError as exc:
            raise RecoveryError('receipt_write_failed', str(exc))
        try:
            out.mkdir()
            out_created = True
        except FileExistsError:
            raise RecoveryError('publish_failed', 'output directory appeared concurrently')
        try:
            with open(published_receipt, 'x', encoding='utf-8') as handle:
                handle.write(staged_receipt.read_text(encoding='utf-8'))
            stat = published_receipt.stat()
            receipt_identity = (stat.st_dev, stat.st_ino)
            receipt_written = True
        except FileExistsError:
            raise RecoveryError('publish_failed', 'receipt appeared concurrently')
        try:
            _publish_file(staged_db, published_db)
        except (OSError, RecoveryError) as exc:
            raise RecoveryError('publish_failed', str(exc))
        return payload
    except BaseException:
        if receipt_written and receipt_identity is not None:
            try:
                stat = published_receipt.stat()
                if (stat.st_dev, stat.st_ino) == receipt_identity:
                    published_receipt.unlink()
            except FileNotFoundError:
                pass
        if out_created and out.is_dir():
            try:
                if not any(out.iterdir()):
                    out.rmdir()
            except OSError:
                pass
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def main(argv=None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = recover(args.source, args.out)
    except RecoveryError as exc:
        unsafe = exc.reason in ('output_not_fresh', 'output_aliases_source', 'unsafe_sidecar')
        if not unsafe and not args.out.exists():
            try:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.mkdir()
                with open(args.out / 'refusal_receipt.json', 'x', encoding='utf-8') as handle:
                    handle.write(json.dumps({'schema': VERSION, 'status': 'refused',
                                             'reason': exc.reason, 'detail': exc.detail},
                                            ensure_ascii=False, indent=2))
            except OSError:
                pass
        print(f'REFUSED: {exc}', file=sys.stderr)
        return 3
    except Exception as exc:
        print(f'FAILED: {exc}', file=sys.stderr)
        return 2
    print(json.dumps({'status': result['status'],
                      'excluded': result['excluded']['count'],
                      'actions_kept': result['copy']['actions_kept'],
                      'sessions': result['copy']['sessions']}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
