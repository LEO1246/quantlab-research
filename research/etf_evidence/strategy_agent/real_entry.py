"""Offline step-by-step text entry for the controller (no model, no network)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVIDENCE = HERE.parent
if str(EVIDENCE) not in sys.path:
    sys.path.insert(0, str(EVIDENCE))

from strategy_agent import boundary, budget, cards as cards_module, engine, session   # noqa: E402

EXPERIMENT_ID = 'real-is-001'


def _error(message):
    return {'ok': False, 'error': message}


def run(database: Path, out: Path, mode: str, commands, experiment_id=EXPERIMENT_ID):
    if mode == 'real':
        pass
    else:
        mode = 'synthetic'
    eng = engine.Engine.from_database(database, mode=mode, root=out)
    state_dir = out / 'state'
    ledger = budget.Budget(state_dir, experiment_id, eng.receipt['sha256'][:16],
                           binding=eng.binding)
    if not ledger.dir.exists():
        ledger.initialise()
    sess = session.Session(ledger, eng)
    replies = []
    for raw in commands:
        try:
            command = json.loads(raw)
            op = command.get('op')
            if op == 'prompt':
                screen = sess.screen()
                if screen['cards']:
                    feedback = [item for item in screen['feedback']
                                if item['card_id'] in screen['cards']][:1]
                else:
                    feedback = screen['feedback'][:1]
                quota = ledger.quota()
                if quota['closed']:
                    raise ValueError('prompt closed: experiment finalized or validation reserved')
                cards = [{'card_id': item['card_id'],
                          'parent_card_id': sess.cards[item['card_id']].get('parent_card_id'),
                          'eligible': bool(sess.metrics[item['card_id']].get('eligible')),
                          **{k: sess.metrics[item['card_id']].get(k)
                             for k in ('rank_ic', 'icir', 'monotonicity', 'turnover',
                                       'coverage', 'dedup', 'reason')}}
                         for item in screen['feedback']]
                replies.append({'ok': True, 'quota': quota, 'prompt':
                                boundary.StrategyBoundary().prompt(
                                    feedback[0] if feedback else {}, quota,
                                    cards=cards, contract=cards_module.CARD_CONTRACT)})
            elif op == 'submit':
                texts = command.get('cards', [])
                if not isinstance(texts, list) or not all(isinstance(x, str) for x in texts):
                    raise ValueError('cards must be a list of JSON strings')
                replies.append({'ok': True, 'results':
                                sess.submit(int(command.get('batch', 0)), texts)})
            elif op == 'screen':
                replies.append({'ok': True, 'screen': sess.screen()})
            elif op == 'freeze':
                frozen = sess.freeze()
                replies.append({'ok': True, 'finalized': frozen})
            elif op == 'validate':
                result = sess.validate()
                replies.append({'ok': True, 'validation': {
                    'digest': result['digest'], 'metrics': result['metrics']}})
            elif op == 'status':
                state = ledger.state()
                replies.append({'ok': True, 'counts': state['counts'],
                                'finalized': state['finalized'],
                                'reserved': state['reserved'], 'terminal': state['terminal']})
            else:
                replies.append(_error(f'unknown op: {op}'))
        except Exception as exc:
            replies.append(_error(f'{type(exc).__name__}: {exc}'))
    return replies


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--mode', choices=('real', 'synthetic'), default='real')
    parser.add_argument('--commands', required=True, type=Path)
    parser.add_argument('--experiment-id', default=EXPERIMENT_ID)
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    commands = [line for line in args.commands.read_text(encoding='utf-8').splitlines()
                if line.strip()]
    replies = run(args.database, args.out, args.mode, commands, args.experiment_id)
    for reply in replies:
        print(json.dumps(reply, ensure_ascii=False, sort_keys=True))
    return 0 if all(reply.get('ok') for reply in replies) else 2


if __name__ == '__main__':
    raise SystemExit(main())
