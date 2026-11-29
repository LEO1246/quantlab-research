"""One-command 5.1 loop on one immutable, verified read-only snapshot."""
from __future__ import annotations

import json
import sqlite3
import sys
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVIDENCE = HERE.parent
if str(EVIDENCE) not in sys.path:
    sys.path.insert(0, str(EVIDENCE))

import pipeline.run as pipe                      # noqa: E402
from factor_dsl import candidates, diagnostics, dsl, signal as signal_mod   # noqa: E402

from . import admission                          # noqa: E402

VERSION = 'phase5.1-loop/v1'
REFERENCE_EXPRESSIONS = ('close / ts_mean(close,20)', 'ts_delta(close,5) / close')


class OutputError(admission.AdmissionError):
    pass


def split_sessions(sessions):
    cut = int(len(sessions) * 2 // 3)
    return list(sessions[:cut]), list(sessions[cut:])


def check_output(out: Path) -> Path:
    """New directory, or an existing empty dedicated directory; otherwise refuse."""
    out = Path(out)
    if out.is_symlink():
        raise OutputError('output_unsafe', f'symlink: {out}')
    if out.exists():
        if not out.is_dir():
            raise OutputError('output_unsafe', f'not a directory: {out}')
        if any(out.iterdir()):
            raise OutputError('output_not_fresh', f'not empty: {out}')
        return out
    out.mkdir(parents=True)
    return out


def panel_from_snapshot(snapshot, sessions, pool):
    wanted = set(sessions)
    panel = {symbol: [] for symbol in pool}
    for (symbol, date), (open_, high, low, close) in snapshot['prices'].items():
        if symbol not in panel or date not in wanted:
            continue
        num, den = snapshot['factors'][(symbol, date)]
        scale = Fraction(num, den)
        panel[symbol].append({'session': date,
                              'open': str(float(Fraction(open_, 1000) * scale)),
                              'high': str(float(Fraction(high, 1000) * scale)),
                              'low': str(float(Fraction(low, 1000) * scale)),
                              'close': str(float(Fraction(close, 1000) * scale))})
    for symbol in panel:
        panel[symbol].sort(key=lambda bar: bar['session'])
        if len(panel[symbol]) != len(sessions):
            raise admission.AdmissionError('panel_row_missing', symbol)
    dsl.validate_panel(panel)
    return panel


def build_library(screen_panel, sessions):
    evaluator = dsl.Evaluator(screen_panel)
    library = {}
    for index, expression in enumerate(REFERENCE_EXPRESSIONS):
        matrix = evaluator.matrix(dsl.parse(expression))
        library[f'ref-{index}'] = {day: matrix[day] for day in sessions}
    return library


def pick(report, candidates_list):
    by_id = {c['id']: c for c in report['candidates']}
    reasons = {}
    for index, expression in enumerate(candidates_list):
        candidate_id = f'c{index:02d}'
        record = by_id[candidate_id]
        reason = None
        if 'volume' in expression:
            reason = 'unrated:no_volume_column'
        elif record['status'] != 'ok':
            reason = f"status:{record['status']}"
        elif record['ic']['mean'] is None or record['ic']['mean'] <= 0:
            reason = 'rank_ic_not_positive'
        elif record['groups']['monotonicity'] is None or record['groups']['monotonicity'] <= 0:
            reason = 'monotonicity_not_positive'
        elif record['ic']['icir'] is None or record['turnover']['mean'] is None:
            reason = 'incomplete_metrics'
        if reason:
            reasons[candidate_id] = reason
            continue
        return {'id': candidate_id, 'expression': expression, 'record': record}, reasons
    return None, reasons


def run(database: Path, out: Path, mode: str = 'real', pool=None,
        initial_cash='100000', fee_rate='0.0003', slippage_bps=0,
        portfolio_budget='10000', per_symbol_budget='5000') -> dict:
    database, out = Path(database), Path(out)
    if out.resolve() == database.resolve() or database.resolve().is_relative_to(out.resolve()):
        raise OutputError('output_aliases_input', str(out))
    check_output(out)
    try:
        snapshot = admission.load_snapshot(database, mode=mode, pool=pool)
    except admission.AdmissionError as exc:
        exc.safe_output = True
        raise
    receipt, sessions = snapshot['receipt'], snapshot['sessions']
    screen_days, validation_days = split_sessions(sessions)
    if len(screen_days) < 20 or len(validation_days) < 5:
        raise admission.AdmissionError('segments_too_short',
                                       f'{len(screen_days)}/{len(validation_days)}',
                                       safe_output=True)
    actions = snapshot['actions']
    screen_panel = panel_from_snapshot(snapshot, screen_days, receipt['pool'])
    library = build_library(screen_panel, screen_days)
    report = diagnostics.run(screen_panel, library=library)
    report_path = out / 'factor_diagnostics.json'
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    chosen, reasons = pick(report, candidates.generate())
    base = {'schema': VERSION, 'admission': receipt,
            'split': {'screen': [screen_days[0], screen_days[-1], len(screen_days)],
                      'validation': [validation_days[0], validation_days[-1],
                                     len(validation_days)]},
            'diagnostics_sha256': pipe.sha(report_path),
            'reference_library': {'kind': 'reference_not_production',
                                  'expressions': list(REFERENCE_EXPRESSIONS)},
            'volume': {'column': False, 'policy': 'no_imputation; volume candidates unrated'},
            'execution': {'price': 'open proxy (BAR_OPEN_PROXY), disclosed; not a quote'},
            'snapshot': {'sha256': receipt['sha256'], 'transaction': 'BEGIN...ROLLBACK',
                         'wal_sidecars': 'refused'},
            'mode': mode}
    if chosen is None:
        payload = {**base, 'status': 'not_advanced', 'candidate': None, 'reasons': reasons}
        (out / 'not_advanced.json').write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        return payload
    full_panel = panel_from_snapshot(snapshot, sessions, receipt['pool'])
    matrix = dsl.Evaluator(full_panel).matrix(dsl.parse(chosen['expression']))
    payload = signal_mod.build(chosen['id'], validation_days, receipt['pool'], matrix,
                               receipt['sha256'])
    signal_path = out / 'factor_signal.json'
    signal_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    signal_mod.validate(payload, sessions=validation_days, symbols=receipt['pool'])
    rows, factors = [], {}
    for (symbol, date), (open_, high, low, close) in snapshot['prices'].items():
        if date in set(validation_days) and symbol in set(receipt['pool']):
            rows.append({'symbol': symbol, 'session': date,
                         'raw_ohlc': [open_, high, low, close],
                         'bar_proxy_allowed': True, 'state': 'BAR_OPEN_PROXY'})
    for (symbol, date), (num, den) in snapshot['factors'].items():
        factors.setdefault(symbol, {})[date] = [int(num), int(den)]
    panel_path = out / 'pipeline_panel.json'
    panel_path.write_text(json.dumps({'partition': 'IS', 'sessions': validation_days,
                                      'symbols': receipt['pool'], 'rows': rows},
                                     ensure_ascii=False), encoding='utf-8')
    factors_path = out / 'pipeline_factors.json'
    factors_path.write_text(json.dumps({'cumulative': factors}, ensure_ascii=False),
                            encoding='utf-8')
    actions_path = out / 'pipeline_actions.sqlite3'
    db2 = sqlite3.connect(actions_path)
    try:
        db2.execute('CREATE TABLE corporate_actions(symbol TEXT, ex_date TEXT, kind TEXT, '
                    'cash_per_share TEXT, share_ratio TEXT)')
        for action in actions:
            if action['ex_date'] in set(validation_days):
                db2.execute('INSERT INTO corporate_actions VALUES (?,?,?,?,?)',
                            (action['symbol'], action['ex_date'], action['kind'],
                             action['cash_per_share'], action['share_ratio']))
        db2.commit()
    finally:
        db2.close()
    config = {'schema': pipe.VERSION,
              'inputs': {'panel': str(panel_path), 'factors': str(factors_path),
                         'actions_db': str(actions_path)},
              'run': {'gbbq_ingest': False},
              'pool': receipt['pool'],
              'window': {'first': validation_days[0], 'last': validation_days[-1]},
              'initial_cash': initial_cash, 'portfolio_budget': portfolio_budget,
              'per_symbol_budget': per_symbol_budget, 'fee_rate': fee_rate,
              'slippage_bps': slippage_bps,
              'strategy': {'type': 'external_signal', 'signal_path': str(signal_path)}}
    config_path = out / 'pipeline_config.json'
    config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
    summary = pipe.run_pipeline(config_path, out / 'pipeline')
    receipt_payload = {**base, 'status': 'ok',
                       'candidate': {'id': chosen['id'], 'expression': chosen['expression'],
                                     'screen_status': chosen['record']['status']},
                       'reasons': reasons,
                       'actions': {'admitted': len(actions),
                                   'in_validation': sum(1 for a in actions
                                                        if a['ex_date'] in set(validation_days))},
                       'signal_sha256': pipe.sha(signal_path),
                       'pipeline': {'summary': 'pipeline/summary.json',
                                    'digest': summary['digest'],
                                    'metrics': summary['metrics']}}
    (out / 'loop_receipt.json').write_text(
        json.dumps(receipt_payload, ensure_ascii=False, indent=2), encoding='utf-8')
    return receipt_payload


def main(argv=None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--pool', default=None)
    parser.add_argument('--mode', choices=('real', 'synthetic'), default='real')
    parser.add_argument('--slippage-bps', type=int, default=0)
    args = parser.parse_args(argv)
    try:
        result = run(args.database, args.out, mode=args.mode,
                     pool=args.pool.split(',') if args.pool else None,
                     slippage_bps=args.slippage_bps)
    except admission.AdmissionError as exc:
        if exc.safe_output:
            args.out.mkdir(parents=True, exist_ok=True)
            (args.out / 'failure.json').write_text(
                json.dumps({'schema': VERSION, 'status': 'refused', 'reason': exc.reason,
                            'detail': exc.detail}, ensure_ascii=False, indent=2),
                encoding='utf-8')
        print(f'REFUSED: {exc}', file=sys.stderr)
        return 3
    except Exception as exc:
        print(f'FAILED: {exc}', file=sys.stderr)
        return 2
    print(json.dumps({'status': result['status'],
                      'candidate': (result.get('candidate') or {}).get('id')},
                     ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
