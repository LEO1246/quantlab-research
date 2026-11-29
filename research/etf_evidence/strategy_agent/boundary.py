"""Fixed plain-text boundary: operators, stable JSON metrics, enum reasons."""
from __future__ import annotations

import json
import math

from . import cards

OPERATORS = ('close, open, high, low; + - * /; rank(x); ts_mean(x,5|10|20|40|60); '
             'ts_std(...); ts_delta(...); ts_zscore(...); clip(x,lo,hi)')
REASONS = {None, 'ok', 'no_samples', 'constant', 'insufficient_coverage',
           'duplicate', 'insufficient_overlap', 'rejected'}
DEDUP = {'ok', 'empty_library', 'insufficient_overlap'}
METRICS = ('rank_ic', 'icir', 'monotonicity', 'turnover')


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(float(value)) else None


def project_diagnostics(report: dict) -> dict:
    out = {'coverage': int(report.get('coverage') or 0),
           'dedup': report.get('dedup') if report.get('dedup') in DEDUP else 'empty_library',
           'reason': report.get('reason') if report.get('reason') in REASONS else 'rejected'}
    for key in METRICS:
        out[key] = _number(report.get(key))
    return out


def project_quota(remaining: dict) -> dict:
    def whole(value, limit):
        return int(value) if isinstance(value, int) and 0 <= value <= limit else 0
    batch = remaining.get('batch') if isinstance(remaining, dict) else 0
    per_batch = remaining.get('per_batch') if isinstance(remaining, dict) else None
    per_batch = [whole(x, 64) for x in per_batch] \
        if isinstance(per_batch, list) and len(per_batch) == 3 else [0, 0, 0]
    next_batch = remaining.get('next_batch') if isinstance(remaining, dict) else None
    next_batch = whole(next_batch, 2) if next_batch is not None else None
    return {'next_batch': next_batch, 'batch': whole(batch, 64),
            'per_batch': per_batch, 'total': whole(remaining.get('total')
                                                   if isinstance(remaining, dict) else 0, 64),
            'closed': bool(remaining.get('closed')) if isinstance(remaining, dict) else True}


def project_cards(cards) -> list:
    out = []
    if not isinstance(cards, list):
        return out
    for card in cards:
        if not isinstance(card, dict) or not isinstance(card.get('card_id'), str):
            continue
        out.append({'card_id': card['card_id'],
                    'parent_card_id': card.get('parent_card_id'),
                    'eligible': bool(card.get('eligible')),
                    **{key: project_diagnostics(card)[key]
                       for key in ('rank_ic', 'icir', 'monotonicity', 'turnover',
                                   'coverage', 'dedup', 'reason')}})
    return out


class StrategyBoundary:
    capabilities = ()

    def prompt(self, diagnostics: dict | None, remaining: dict, cards=None,
               contract=None) -> str:
        payload = {'operators': OPERATORS,
                   'screen': project_diagnostics(diagnostics or {}),
                   'cards': project_cards(cards),
                   'contract': contract or {},
                   'quota': project_quota(remaining)}
        return 'FACTOR CARD ONLY (JSON)\n' + json.dumps(payload, sort_keys=True)

    def submit(self, text: str) -> dict:
        return cards.parse(text)


class Executor:
    def __init__(self):
        self.invocations = 0

    def run_card(self, card: dict, evaluator):
        self.invocations += 1
        return evaluator(card)
