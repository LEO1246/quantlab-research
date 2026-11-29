"""Phase 4 OOS sealing: physical IS/OOS split plus password-encrypted custody copy.

Design constraints agreed with the owner:
  * factors are computed once in the master store, then sliced by date (no per-side recompute);
  * IS stays plaintext for research; OOS is written, encrypted, and the plaintext is removed;
  * the OOS slice carries a warm-up buffer copied from IS so an evaluator can start cold;
  * `oos_meta.json` must not contain any price data;
  * `oos_audit.jsonl` is append-only and lives in the controller directory;
  * no NTFS permissions, ACLs or separate OS accounts are used.

Honesty note recorded in the meta file: the cut dates have already been inspected during IS
research, so this is sealing with a password, not a blind holdout.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import contextlib
import tempfile

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives import hashes

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE sessions(date TEXT PRIMARY KEY, phase TEXT NOT NULL, ordinal INTEGER NOT NULL);
CREATE TABLE prices(symbol TEXT NOT NULL, date TEXT NOT NULL, open INTEGER NOT NULL,
  high INTEGER NOT NULL, low INTEGER NOT NULL, close INTEGER NOT NULL,
  PRIMARY KEY(symbol, date));
CREATE TABLE actions(symbol TEXT NOT NULL, ex_date TEXT NOT NULL, kind TEXT NOT NULL,
  cash_per_share TEXT NOT NULL, share_ratio TEXT NOT NULL, gbbq_category INTEGER NOT NULL,
  PRIMARY KEY(symbol, ex_date));
CREATE TABLE factors(symbol TEXT NOT NULL, date TEXT NOT NULL, num TEXT NOT NULL,
  den TEXT NOT NULL, PRIMARY KEY(symbol, date));
"""
ITERATIONS = 600_000
sha = lambda b: hashlib.sha256(b).hexdigest()


def derive_key(password: str, salt: bytes, iterations: int = ITERATIONS) -> bytes:
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=iterations)
    return kdf.derive(password.encode('utf-8'))


def encrypt(plaintext: bytes, password: str, salt: bytes | None = None) -> tuple[bytes, dict]:
    salt = salt or secrets.token_bytes(16)
    nonce = secrets.token_bytes(12)
    blob = nonce + AESGCM(derive_key(password, salt)).encrypt(nonce, plaintext, salt)
    params = {'algo': 'AES-256-GCM', 'kdf': 'PBKDF2-HMAC-SHA256', 'iterations': ITERATIONS,
              'salt_b64': base64.b64encode(salt).decode(), 'nonce_in_file': True}
    return blob, params


def _decrypt(blob: bytes, password: str, params: dict) -> bytes:
    salt = base64.b64decode(params['salt_b64'])
    nonce, body = blob[:12], blob[12:]
    try:
        return AESGCM(derive_key(password, salt, params['iterations'])).decrypt(nonce, body, salt)
    except InvalidTag as exc:  # wrong password or tampered ciphertext
        raise ValueError('decryption failed: wrong password or tampered file') from exc


#: directories a password file must never live in (research worktrees and the repo)
HERE = Path(__file__).resolve().parent
FORBIDDEN_PASSWORD_ROOTS = (HERE.parents[1], HERE.parents[2], HERE.parents[3])


def password_from_env_or_file(path: Path | None = None) -> str:
    """Passwords come from OOS_PASSWORD or an explicitly supplied owner file.

    There is no default path. A path inside the research/worktree area is refused so a
    password can never be read from (or written to) the workspace.
    """
    password = os.environ.get('OOS_PASSWORD')
    if password:
        return password
    if path is None:
        raise RuntimeError('no OOS password supplied: set OOS_PASSWORD or pass --password-file')
    candidate = Path(path).resolve()
    for root in FORBIDDEN_PASSWORD_ROOTS:
        root = Path(root).resolve()
        if candidate == root or root in candidate.parents:
            raise RuntimeError(f'password file must live outside the research workspace: {candidate}')
    if not candidate.is_file():
        raise RuntimeError(f'password file is missing: {candidate}')
    content = candidate.read_text(encoding='utf-8').strip()
    if not content:
        raise RuntimeError(f'password file is empty: {candidate}')
    return content


@contextlib.contextmanager
def open_oos(enc_path: Path, password: str, params: dict, audit_path: Path, seal_id: str):
    """Controlled opening: append SEAL_OPENED, decrypt to a temp file, always shred it."""
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    entry = {'ts_utc': datetime.now(timezone.utc).isoformat(timespec='seconds'),
             'action': 'SEAL_OPENED', 'seal_id': seal_id,
             'ciphertext_sha256': sha(Path(enc_path).read_bytes())}
    with audit_path.open('a', encoding='utf-8') as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + '\n')
    folder = tempfile.mkdtemp(prefix='oos-open-')
    plain = Path(folder) / 'oos.sqlite3'
    try:
        plain.write_bytes(_decrypt(Path(enc_path).read_bytes(), password, params))
        yield plain
    finally:
        try:
            if plain.exists():
                plain.unlink()
        finally:
            try:
                Path(folder).rmdir()
            except OSError:
                pass


class OosWindow:
    """Hard lock: warm-up rows are metric-only and can never place an order."""

    def __init__(self, phases: dict[str, str], eval_start: str):
        self.phases = dict(phases)
        self.eval_start = eval_start

    def metric_only(self, day: str) -> bool:
        return self.phases.get(day) == 'warmup' or day < self.eval_start

    def require_tradeable(self, day: str) -> None:
        if self.metric_only(day):
            raise PermissionError(f'{day} is warm-up/metric-only: orders are forbidden')
        if self.phases.get(day) != 'oos':
            raise PermissionError(f'{day} is not an evaluation session')


def split_sessions(sessions: list[str], is_last: str, warmup: int) -> tuple[list[str], list[str], list[str]]:
    is_days = [d for d in sessions if d <= is_last]
    oos_days = [d for d in sessions if d > is_last]
    if not oos_days:
        raise ValueError('OOS slice is empty')
    if len(is_days) <= warmup:
        raise ValueError('warm-up window longer than the IS slice')
    warm = is_days[-warmup:]
    return is_days, warm + oos_days, oos_days


def write_db(path: Path, sessions: list[str], phase_of: dict[str, str], prices, actions, factors,
             meta: dict) -> None:
    path.unlink(missing_ok=True)
    db = sqlite3.connect(path)
    try:
        db.executescript(SCHEMA)
        db.executemany('INSERT INTO sessions VALUES (?,?,?)',
                       [(d, phase_of[d], i) for i, d in enumerate(sessions)])
        allowed = set(sessions)
        db.executemany('INSERT INTO prices VALUES (?,?,?,?,?,?)',
                       [(s, d, *ohlc) for (s, d), ohlc in prices.items() if d in allowed])
        db.executemany('INSERT INTO actions VALUES (?,?,?,?,?,?)',
                       [row for row in actions if row[1] in allowed])
        db.executemany('INSERT INTO factors VALUES (?,?,?,?)',
                       [(s, d, n, den) for (s, d), (n, den) in factors.items() if d in allowed])
        db.executemany('INSERT INTO meta VALUES (?,?)',
                       [(k, json.dumps(v, ensure_ascii=False)) for k, v in meta.items()])
        db.commit()
        db.execute('VACUUM')
    finally:
        db.close()


def read_db(path: Path) -> dict:
    db = sqlite3.connect(path)
    try:
        return {
            'sessions': [r[0] for r in db.execute('SELECT date FROM sessions ORDER BY ordinal')],
            'phases': dict(db.execute('SELECT date, phase FROM sessions')),
            'prices': {(s, d): [o, h, l, c] for s, d, o, h, l, c in
                       db.execute('SELECT symbol, date, open, high, low, close FROM prices')},
            'actions': list(db.execute('SELECT symbol, ex_date, kind, cash_per_share, share_ratio, '
                                       'gbbq_category FROM actions ORDER BY symbol, ex_date')),
            'factors': {(s, d): (n, den) for s, d, n, den in
                        db.execute('SELECT symbol, date, num, den FROM factors')},
        }
    finally:
        db.close()


def build(payload: dict, out: Path, password: str, is_last: str, warmup: int,
          audit_path: Path | None = None, seal_id: str | None = None) -> dict:
    sessions = payload['sessions']
    is_days, oos_days_with_warmup, oos_days = split_sessions(sessions, is_last, warmup)
    warm_days = [d for d in oos_days_with_warmup if d not in set(oos_days)]
    seal_id = seal_id or datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + secrets.token_hex(4)
    out.mkdir(parents=True, exist_ok=True)

    is_db = out / 'is_dataset.sqlite3'
    write_db(is_db, is_days, {d: 'is' for d in is_days}, payload['prices'], payload['actions'],
             payload['factors'], {'phase': 'IS', 'first': is_days[0], 'last': is_days[-1],
                                  'sessions': len(is_days), 'symbols': payload['symbols']})

    oos_db = out / 'oos_dataset.sqlite3'
    phase = {d: 'warmup' for d in warm_days}
    phase.update({d: 'oos' for d in oos_days})
    write_db(oos_db, oos_days_with_warmup, phase, payload['prices'], payload['actions'],
             payload['factors'], {'phase': 'OOS+WARMUP', 'first': oos_days[0], 'last': oos_days[-1],
                                  'warmup_sessions': len(warm_days), 'symbols': payload['symbols']})
    plain = oos_db.read_bytes()
    plain_sha = sha(plain)

    blob, params = encrypt(plain, password)
    enc = out / 'oos_dataset.sqlite3.enc'
    enc.write_bytes(blob)

    roundtrip_ok = _decrypt(enc.read_bytes(), password, params) == plain
    if not roundtrip_ok:
        raise RuntimeError('round-trip verification failed; plaintext kept for inspection')
    oos_db.unlink()  # plaintext removed only after a verified round trip

    meta = {
        'schema': 'quantlab/oos-seal/v1',
        'seal_id': seal_id,
        'created_utc': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'pool': payload['symbols'],
        'pool_size': len(payload['symbols']),
        'is': {'first': is_days[0], 'last': is_days[-1], 'sessions': len(is_days),
               'file': 'is_dataset.sqlite3', 'sha256': sha(is_db.read_bytes())},
        'oos': {'first': oos_days[0], 'last': oos_days[-1], 'sessions': len(oos_days),
                'warmup_sessions': len(warm_days), 'warmup_first': warm_days[0],
                'warmup_last': warm_days[-1], 'plaintext_sha256': plain_sha,
                'ciphertext': 'oos_dataset.sqlite3.enc', 'ciphertext_bytes': len(blob),
                'ciphertext_sha256': sha(blob)},
        'crypto': params,
        'contains_price_data': False,
        'independent_holdout': False,
        'holdout_note': ('these dates were already inspected during IS research; the seal is a '
                         'password-protected custody copy, not a blind out-of-sample test'),
        'isolation_status': 'no OS-level isolation; access control is the password only',
    }
    meta_path = out / 'oos_meta.json'
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    audit = audit_path or out / 'oos_audit.jsonl'
    entry = {'ts_utc': meta['created_utc'], 'action': 'SEAL_CREATED', 'seal_id': seal_id,
             'meta_sha256': sha(meta_path.read_bytes()), 'ciphertext_sha256': meta['oos']['ciphertext_sha256'],
             'is_sha256': meta['is']['sha256'], 'plaintext_removed': True,
             'by': 'quantlab-auto-seal'}
    with audit.open('a', encoding='utf-8') as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + '\n')
    return meta


def load_master(panel_path: Path, factors_path: Path, actions_db: Path) -> dict:
    panel = json.loads(panel_path.read_bytes())
    assert panel['partition'] == 'IS'
    factors = json.loads(factors_path.read_bytes())
    cumulative = factors['cumulative']
    prices = {(r['symbol'], r['session']): r['raw_ohlc'] for r in panel['rows']}
    facts = {}
    for symbol, row in cumulative.items():
        for day, pair in row.items():
            facts[(symbol, day)] = (str(pair[0]), str(pair[1]))
    db = sqlite3.connect(actions_db)
    try:
        actions = list(db.execute('SELECT symbol, ex_date, kind, cash_per_share, share_ratio, '
                                  'gbbq_category FROM corporate_actions ORDER BY symbol, ex_date'))
    finally:
        db.close()
    return {'sessions': panel['sessions'], 'symbols': panel['symbols'], 'prices': prices,
            'factors': facts, 'actions': actions}


def main(argv=None) -> int:
    import argparse
    import sys

    parser = argparse.ArgumentParser(description='Seal the OOS slice (password from env or owner file)')
    parser.add_argument('--password-file', type=Path, default=None,
                        help='owner-provided password file outside the research workspace')
    parser.add_argument('--panel', type=Path,
                        default=Path('D:/QuantLab/work/active/etf-evidence-long-is-001/panel.json'))
    parser.add_argument('--factors', type=Path,
                        default=Path('D:/QuantLab/work/active/etf-factors-002/factors.json'))
    parser.add_argument('--actions-db', type=Path,
                        default=Path('D:/QuantLab/work/active/etf-actions-store-001/corporate_actions.sqlite3'))
    parser.add_argument('--custody', type=Path,
                        default=Path('D:/QuantLab/work/active/oos-custody-001'))
    args = parser.parse_args(argv)
    try:
        password = password_from_env_or_file(args.password_file)
    except RuntimeError as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 2
    panel, factors, actions, custody = args.panel, args.factors, args.actions_db, args.custody
    payload = load_master(panel, factors, actions)
    meta = build(payload, custody, password, is_last='2025-12-31', warmup=250,
                 audit_path=custody / 'oos_audit.jsonl')
    print(json.dumps({'seal_id': meta['seal_id'], 'is_sessions': meta['is']['sessions'],
                      'oos_sessions': meta['oos']['sessions'],
                      'warmup': meta['oos']['warmup_sessions'],
                      'ciphertext_bytes': meta['oos']['ciphertext_bytes'],
                      'password_source': 'env-or-explicit-owner-file'}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
