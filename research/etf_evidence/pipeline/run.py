"""One-command research pipeline: snapshot -> gbbq -> factors -> backtest -> summary.

Usage:
    python -m research.etf_evidence.pipeline.run --config <config.json> --out <dir>

Only IS data is used. The window is validated against the panel's IS sessions; an
out-of-range window raises instead of silently truncating. Failures exit non-zero and
write failure.json; a summary.json is only published after the whole run succeeds.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
import time
import traceback
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVIDENCE = HERE.parent
PHASE1 = EVIDENCE.parent / 'phase1'
for extra in (str(EVIDENCE), str(PHASE1)):
    if extra not in sys.path:
        sys.path.insert(0, extra)

import core                       # noqa: E402  (audited Phase 1 engine helpers)
from structured_feed import build_factors, ingest_gbbq   # noqa: E402

VERSION = 'phase4.pipeline/v1'
CENT = Decimal('0.01')
LOT = 100
SCHEMA = 'phase4-summary/v1'


class PipelineError(Exception):
    def __init__(self, stage, message):
        super().__init__(message)
        self.stage = stage


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def load_config(path: Path) -> dict:
    try:
        config = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as exc:
        raise PipelineError('config', f'cannot read config: {exc}')
    if config.get('schema') != VERSION:
        raise PipelineError('config', f'config schema must be {VERSION}')
    for key in ('inputs', 'pool', 'window', 'initial_cash', 'portfolio_budget',
                'per_symbol_budget', 'fee_rate', 'slippage_bps', 'strategy'):
        if key not in config:
            raise PipelineError('config', f'missing config field: {key}')
    for key in ('panel',):
        if not (config['inputs'].get(key)):
            raise PipelineError('config', f'missing inputs.{key}')
    window = config['window']
    if not (window.get('first') and window.get('last')):
        raise PipelineError('config', 'window.first/window.last are required')
    if window['first'] > window['last']:
        raise PipelineError('config', 'window is inverted')
    if not isinstance(config['slippage_bps'], int) or config['slippage_bps'] < 0:
        raise PipelineError('config', 'slippage_bps must be a non-negative integer')
    fee = Decimal(str(config['fee_rate']))
    if not (0 <= fee < 1):
        raise PipelineError('config', 'fee_rate must be within [0, 1)')
    return config


def load_panel(path: Path) -> dict:
    try:
        panel = json.loads(Path(path).read_bytes())
    except (OSError, json.JSONDecodeError) as exc:
        raise PipelineError('panel', f'cannot read panel: {exc}')
    if panel.get('partition') != 'IS':
        raise PipelineError('panel', 'panel is not the IS partition')
    rows = {}
    tradable = {}
    for row in panel['rows']:
        key = (row['symbol'], row['session'])
        rows[key] = row['raw_ohlc']
        tradable[key] = bool(row.get('bar_proxy_allowed')) and row.get('state') != 'HALT'
    return {'sessions': panel['sessions'], 'symbols': panel['symbols'],
            'rows': rows, 'tradable': tradable}


def load_actions(store: Path) -> list[dict]:
    db = sqlite3.connect(store)
    try:
        rows = list(db.execute('SELECT symbol, ex_date, kind, cash_per_share, share_ratio '
                               'FROM corporate_actions ORDER BY symbol, ex_date'))
    finally:
        db.close()
    return [{'symbol': s, 'ex_date': d, 'kind': k, 'cash_per_share': c, 'share_ratio': r}
            for s, d, k, c, r in rows]


def load_factors(path: Path) -> dict:
    payload = json.loads(Path(path).read_bytes())
    return {(s, d): (n, den) for s, row in payload['cumulative'].items()
            for d, (n, den) in row.items()}


def week_decision_days(sessions):
    from datetime import date
    last = {}
    for session in sessions:
        year, week, _ = date.fromisoformat(session).isocalendar()
        last[(year, week)] = session
    return set(last.values())


def run_stages(config: dict, out: Path, timings: dict):
    """Snapshot inputs, ingest gbbq, build factors. Returns the data bundle."""
    panel_path = Path(config['inputs']['panel'])
    if not panel_path.is_file():
        raise PipelineError('snapshot', f'panel not found: {panel_path}')
    inputs_dir = out / 'inputs'
    inputs_dir.mkdir(parents=True, exist_ok=True)
    panel_copy = inputs_dir / 'panel.json'
    shutil.copyfile(panel_path, panel_copy)
    hashes = {'panel': sha(panel_copy)}
    panel = load_panel(panel_copy)
    timings['panel'] = 1

    sessions = panel['sessions']
    window = config['window']
    if not (sessions[0] <= window['first'] <= window['last'] <= sessions[-1]):
        raise PipelineError('window', f'window {window} is outside IS sessions '
                                      f'{sessions[0]}..{sessions[-1]}')
    in_window = [d for d in sessions if window['first'] <= d <= window['last']]
    pool = [s for s in config['pool'] if s in set(panel['symbols'])]
    if len(pool) != len(config['pool']):
        missing = sorted(set(config['pool']) - set(panel['symbols']))
        raise PipelineError('pool', f'pool symbols missing from panel: {missing}')

    gbbq_sha = None
    if config.get('run', {}).get('gbbq_ingest'):
        gbbq_path = Path(config['inputs'].get('gbbq', ''))
        if not gbbq_path.is_file():
            raise PipelineError('gbbq', f'gbbq file not found: {gbbq_path}')
        events = ingest_gbbq.parse_gbbq(gbbq_path)
        store = out / 'stages' / 'actions.sqlite3'
        store.parent.mkdir(parents=True, exist_ok=True)
        ingest_gbbq.write_store(events, store, {'gbbq_sha256': sha(gbbq_path),
                                                'window': [sessions[0], sessions[-1]]})
        gbbq_sha = sha(gbbq_path)
        actions = load_actions(store)
        closes = {(s, d): panel['rows'][(s, d)][3] for k in [(s, d) for d in in_window for s in pool]
                  for (s, d) in [k]}
        window_events = [e for e in actions
                         if window['first'] <= e['ex_date'] <= window['last']
                         and e['symbol'] in set(pool)]
        built = build_factors.build(window_events, pool, in_window, closes)
        factors_path = out / 'stages' / 'factors.json'
        factors_path.write_text(json.dumps(built, ensure_ascii=False) + '\n', encoding='utf-8')
        factors = {(s, d): tuple(v) for s, row in built['cumulative'].items()
                   for d, v in row.items()}
        hashes['factors'] = sha(factors_path)
        hashes['actions'] = sha(store)
    else:
        actions_path = Path(config['inputs'].get('actions_db', ''))
        factors_path = Path(config['inputs'].get('factors', ''))
        if not actions_path.is_file() or not factors_path.is_file():
            raise PipelineError('snapshot', 'actions_db and factors inputs are required when '
                                            'gbbq_ingest is disabled')
        actions_copy = inputs_dir / 'actions.sqlite3'
        factors_copy = inputs_dir / 'factors.json'
        shutil.copyfile(actions_path, actions_copy)
        shutil.copyfile(factors_path, factors_copy)
        actions = load_actions(actions_copy)
        factors = load_factors(factors_copy)
        hashes['actions'] = sha(actions_copy)
        hashes['factors'] = sha(factors_copy)
    timings['inputs'] = 1
    signal = None
    strategy = (config.get('strategy') or {}).get('type', 'weekly_top2')
    if strategy == 'external_signal':
        signal_path = Path((config.get('strategy') or {}).get('signal_path', ''))
        if not signal_path.is_file():
            raise PipelineError('signal', f'signal matrix not found: {signal_path}')
        signal_copy = inputs_dir / 'factor_signal.json'
        shutil.copyfile(signal_path, signal_copy)
        hashes['signal'] = sha(signal_copy)
        from factor_dsl import signal as signal_mod
        try:
            signal = signal_mod.load(signal_copy)
            signal_mod.validate(signal, sessions=in_window, symbols=pool)
        except ValueError as exc:
            raise PipelineError('signal', f'invalid factor signal: {exc}')
    return {'panel': panel, 'actions': actions, 'factors': factors, 'pool': pool,
            'sessions': in_window, 'hashes': hashes, 'gbbq_sha256': gbbq_sha,
            'signal': signal}


def adjusted_close(panel, factors, symbol, session) -> Decimal:
    close = Decimal(panel['rows'][(symbol, session)][3]) / Decimal(1000)
    num, den = factors.get((symbol, session), (1, 1))
    return close * Decimal(num) / Decimal(den)


class Book:
    def __init__(self, cash: Decimal):
        self.cash = cash
        self.lots = {}   # symbol -> list[[qty, session]]

    def quantity(self, symbol):
        return sum(q for q, _ in self.lots.get(symbol, []))

    def sellable(self, symbol, session):
        return sum(q for q, bought in self.lots.get(symbol, []) if bought != session)

    def add(self, symbol, qty, session):
        self.lots.setdefault(symbol, []).append([qty, session])

    def remove(self, symbol, qty, session):
        left = qty
        for lot in self.lots.get(symbol, []):
            if left == 0:
                break
            if lot[1] == session:
                continue
            take = min(lot[0], left)
            lot[0] -= take
            left -= take
        self.lots[symbol] = [lot for lot in self.lots.get(symbol, []) if lot[0] > 0]
        if left:
            raise PipelineError('engine', f'short sell on {symbol}')

    def positions(self):
        return {s: q for s in sorted(self.lots) if (q := self.quantity(s)) > 0}


def run_backtest(feed: dict, config: dict) -> dict:
    """Weekly top-2 with the audited ledger primitives reused for company actions."""
    from ledger import Ledger

    panel, pool = feed['panel'], feed['pool']
    sessions = feed['sessions']
    fee_rate = Decimal(str(config['fee_rate']))
    slip = Decimal(config['slippage_bps']) / Decimal(10000)
    per_budget = Decimal(str(config['per_symbol_budget']))
    total_budget = Decimal(str(config['portfolio_budget']))
    ledger = Ledger(cash=Decimal(str(config['initial_cash'])))
    decisions = week_decision_days(sessions)
    pending = None
    days, trades = [], []
    rejections = {'budget': 0, 'cash': 0, 'status': 0, 'price': 0}
    fees_total = Decimal('0.00')
    slippage_total = Decimal('0.00')
    dividends_total = Decimal('0.00')
    action_days = {}
    for action in feed['actions']:
        action_days.setdefault(action['ex_date'], []).append(action)

    def sell(symbol, qty, open_price):
        nonlocal fees_total, slippage_total
        price = open_price * (1 - slip)
        turnover = money(Decimal(qty) * price)
        fee = money(turnover * fee_rate)
        ledger.sell(symbol, qty, price)
        ledger.cash = money(ledger.cash - fee)
        fees_total += fee
        slippage_total += money(Decimal(qty) * open_price) - turnover
        trades.append({'session': session, 'side': 'SELL', 'symbol': symbol, 'qty': qty,
                       'price': str(price), 'fee': str(fee)})

    def buy(symbol, qty, open_price):
        nonlocal fees_total, slippage_total
        price = open_price * (1 + slip)
        turnover = money(Decimal(qty) * price)
        fee = money(turnover * fee_rate)
        ledger.buy(symbol, qty, price)
        ledger.cash = money(ledger.cash - fee)
        fees_total += fee
        slippage_total += turnover - money(Decimal(qty) * open_price)
        trades.append({'session': session, 'side': 'BUY', 'symbol': symbol, 'qty': qty,
                       'price': str(price), 'fee': str(fee)})

    for index, session in enumerate(sessions):
        applied = []
        # share changes happen at the open, before matching
        for action in action_days.get(session, []):
            if action['kind'] != 'share_change':
                continue
            from evidence import CorporateAction
            event = CorporateAction(event_id=f"pipe-{action['symbol']}-{session}",
                                    symbol=action['symbol'], kind='split',
                                    announced_at='2000-01-01T00:00:00+08:00',
                                    available_at='2000-01-01T00:00:00+08:00',
                                    effective_at=session, record_date=None, pay_date=None,
                                    ratio_num=int(Decimal(action['share_ratio']).scaleb(0)),
                                    ratio_den=1, rounding='exact',
                                    source='pipeline actions store', evidence_id='pipeline')
            held = ledger.positions.get(action['symbol'], Decimal(0))
            if held <= 0:
                if pending and action['symbol'] in pending:
                    pending.pop(action['symbol'])
                applied.append({'type': 'share_change', 'symbol': action['symbol'],
                                'held': '0', 'applied': False})
                continue
            ratio = Decimal(action['share_ratio'])
            converted = held * ratio
            if converted != converted.to_integral_value():
                raise PipelineError('actions', f'fractional split for {action["symbol"]}')
            ledger.positions[action['symbol']] = converted
            if pending and action['symbol'] in pending:
                pending.pop(action['symbol'])
                pending[action['symbol']] = converted
            applied.append({'type': 'share_change', 'symbol': action['symbol'],
                            'held': str(held), 'converted': str(converted)})
        target = pending
        symbols = sorted(set(ledger.positions) | set(target or {}))
        legs = []
        for symbol in (symbols if target is not None else []):
            held, want = ledger.positions.get(symbol, Decimal(0)), target.get(symbol, 0)
            if held == want:
                continue
            if not panel['tradable'][(symbol, session)]:
                rejections['status'] += 1
                continue
            price = panel['rows'][(symbol, session)][0]
            if price is None:
                rejections['price'] += 1
                continue
            side = 'SELL' if want < held else 'BUY'
            qty = abs(want - held)
            legs.append([side, symbol, qty, Decimal(price) / Decimal(1000)])
        sells = [leg for leg in legs if leg[0] == 'SELL']
        buys = sorted([leg for leg in legs if leg[0] == 'BUY'], key=lambda leg: leg[1])
        for side, symbol, qty, open_price in sells:
            sell(symbol, qty, open_price)
        cap = total_budget
        spent = Decimal('0.00')
        for side, symbol, qty, open_price in buys:
            price = open_price * (1 + slip)
            turnover = money(Decimal(qty) * price)
            fee = money(turnover * fee_rate)
            if spent + turnover > cap:
                rejections['budget'] += 1
                continue
            if turnover + fee > ledger.cash:
                rejections['cash'] += 1
                continue
            buy(symbol, qty, open_price)
            spent += turnover
        # cash distributions settle at the ex-date close on the actual holding
        day_dividends = Decimal('0.00')
        for action in action_days.get(session, []):
            if action['kind'] != 'cash_dividend':
                continue
            held = ledger.positions.get(action['symbol'], Decimal(0))
            if held <= 0:
                applied.append({'type': 'cash_dividend', 'symbol': action['symbol'],
                                'held': '0', 'cash': '0.00'})
                continue
            before = ledger.cash
            from evidence import CorporateAction
            event = CorporateAction(event_id=f"pipe-{action['symbol']}-{session}",
                                    symbol=action['symbol'], kind='cash_dividend',
                                    announced_at='2000-01-01T00:00:00+08:00',
                                    available_at='2000-01-01T00:00:00+08:00',
                                    effective_at=session, record_date=None, pay_date=None,
                                    cash_per_share=action['cash_per_share'], currency='CNY',
                                    rounding='exact', source='pipeline actions store',
                                    evidence_id='pipeline')
            ledger.post_ex_date_cash(event)
            amount = money(ledger.cash - before)
            day_dividends += amount
            dividends_total += amount
            applied.append({'type': 'cash_dividend', 'symbol': action['symbol'],
                            'held': str(held), 'cash': str(amount)})
        market = sum((qty * Decimal(panel['rows'][(s, session)][3]) / Decimal(1000)
                      for s, qty in ledger.positions.items()), Decimal('0.00'))
        days.append({'session': session, 'cash': str(ledger.cash),
                     'positions': {s: str(q) for s, q in sorted(ledger.positions.items())},
                     'market_value': str(money(market)),
                     'nav': str(money(ledger.cash + market)),
                     'corporate_actions': applied,
                     'actions_checked': len(action_days.get(session, [])),
                     'dividend_cash': str(day_dividends)})
        pending = None
        if session in decisions and index + 1 < len(sessions):
            scores = []
            strategy = (config.get('strategy') or {}).get('type', 'weekly_top2')
            if strategy == 'external_signal':
                signal = feed.get('signal')
                if signal is None:
                    raise PipelineError('signal', 'external_signal strategy needs a signal matrix')
                row = signal['values'][session]
                ranked = sorted([(value, symbol) for symbol, value in row.items()
                                 if value is not None], key=lambda item: (-item[0], item[1]))
                target = {}
                for _, symbol in ranked[:2]:
                    shares = core.shares_for(panel['rows'][(symbol, session)][3], per_budget)
                    if shares:
                        target[symbol] = shares
                pending = target or None
                continue
            previous = sessions[index - 1] if index else None
            if previous:
                for symbol in pool:
                    try:
                        base = adjusted_close(panel, feed['factors'], symbol, previous)
                        now = adjusted_close(panel, feed['factors'], symbol, session)
                    except KeyError:
                        continue
                    if base > 0:
                        scores.append((now / base, symbol))
            scores.sort(key=lambda item: (-item[0], item[1]))
            target = {}
            for symbol in [s for _, s in scores[:2]]:
                shares = core.shares_for(panel['rows'][(symbol, session)][3], per_budget)
                if shares:
                    target[symbol] = shares
            pending = target or None
    navs = [Decimal(d['nav']) for d in days]
    peak, worst = navs[0], Decimal('0')
    for nav in navs:
        peak = max(peak, nav)
        if peak:
            worst = max(worst, (peak - nav) / peak)
    end = navs[-1]
    total_ret = end / Decimal(str(config['initial_cash'])) - 1
    metrics = {'end_nav': str(end), 'total_return': str(total_ret.quantize(Decimal('0.0000001'))),
               'max_drawdown': str(worst.quantize(Decimal('0.0000001'))),
               'trades': len(trades), 'fees': str(fees_total),
               'slippage_cost': str(slippage_total), 'dividends_cash': str(dividends_total),
               'rejections': rejections}
    return {'metrics': metrics, 'days': days, 'trades': trades}


def coverage(actions, pool) -> dict:
    return {symbol: 'actions_evidence' if any(a['symbol'] == symbol for a in actions)
            else 'unknown' for symbol in pool}


def code_commit() -> str:
    import subprocess
    try:
        out = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=str(EVIDENCE),
                             capture_output=True, text=True)
        if out.returncode == 0:
            return out.stdout.strip()
    except OSError:
        pass
    return 'unknown'


def run_pipeline(config_path: Path, out: Path) -> dict:
    started = time.time()
    timings = {}
    out.mkdir(parents=True, exist_ok=True)
    try:
        config = load_config(config_path)
        config_sha = hashlib.sha256(json.dumps(config, sort_keys=True,
                                               ensure_ascii=False).encode()).hexdigest()
        feed = run_stages(config, out, timings)
        result = run_backtest(feed, config)
        timings['backtest'] = 1
        details = {'sessions': feed['sessions'], 'pool': feed['pool'],
                   'days': result['days'], 'trades': result['trades']}
        details_path = out / 'details.json'
        details_path.write_text(json.dumps(details, ensure_ascii=False, sort_keys=True, default=str), encoding='utf-8')
        summary = {
            'schema': SCHEMA,
            'version': VERSION,
            'created_utc': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'duration_seconds': round(time.time() - started, 3),
            'code_commit': code_commit(),
            'config_sha256': config_sha,
            'config': config,
            'inputs': feed['hashes'],
            'gbbq_sha256': feed['gbbq_sha256'],
            'output': {'details_sha256': sha(details_path), 'details': 'details.json'},
            'window': [feed['sessions'][0], feed['sessions'][-1]],
            'pool': feed['pool'],
            'slippage_bps': config['slippage_bps'],
            'metrics': result['metrics'],
            'coverage': coverage(feed['actions'], feed['pool']),
            'cost_models': {'impact': 'not implemented', 'capacity': 'not implemented'},
        }
        digest_basis = {k: v for k, v in summary.items()
                        if k not in ('created_utc', 'duration_seconds', 'output')}
        summary['digest'] = hashlib.sha256(json.dumps(digest_basis, sort_keys=True,
                                                      ensure_ascii=False).encode()).hexdigest()
        tmp = out / 'summary.json.tmp'
        tmp.write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str) + '\n', encoding='utf-8')
        tmp.replace(out / 'summary.json')
        return summary
    except PipelineError as exc:
        failure = {'schema': 'phase4-failure/v1', 'stage': exc.stage, 'error': str(exc),
                   'created_utc': datetime.now(timezone.utc).isoformat(timespec='seconds')}
        for stale in ('summary.json', 'summary.json.tmp'):
            (out / stale).unlink(missing_ok=True)
        (out / 'failure.json').write_text(json.dumps(failure, ensure_ascii=False, indent=2),
                                          encoding='utf-8')
        raise
    except Exception as exc:  # unexpected stage failure, still visible
        failure = {'schema': 'phase4-failure/v1', 'stage': 'unexpected', 'error': repr(exc),
                   'traceback': traceback.format_exc(),
                   'created_utc': datetime.now(timezone.utc).isoformat(timespec='seconds')}
        for stale in ('summary.json', 'summary.json.tmp'):
            (out / stale).unlink(missing_ok=True)
        (out / 'failure.json').write_text(json.dumps(failure, ensure_ascii=False, indent=2),
                                          encoding='utf-8')
        raise


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        run_pipeline(args.config, args.out)
    except Exception as exc:
        print(f'PIPELINE FAILED: {exc}', file=sys.stderr)
        return 2
    print(json.dumps({'status': 'ok', 'summary': str(args.out / 'summary.json')}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
