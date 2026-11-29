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
    batch = remaining.get('batch') if isinstance(remaining, dict) else None
    batch = [int(x) for x in batch] if isinstance(batch, list) and len(batch) == 3 \
        and all(isinstance(x, int) and 0 <= x <= 64 for x in batch) else [0, 0, 0]
    total = remaining.get('total') if isinstance(remaining, dict) else 0
    total = int(total) if isinstance(total, int) and 0 <= total <= 64 else 0
    return {'batch': batch, 'total': total}


class StrategyBoundary:
    capabilities = ()

    def prompt(self, diagnostics: dict | None, remaining: dict) -> str:
        payload = {'operators': OPERATORS,
                   'screen': project_diagnostics(diagnostics or {}),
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
