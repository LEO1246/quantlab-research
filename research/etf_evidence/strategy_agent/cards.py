"""Strict factor-card contract: JSON only, no scripts, paths or extra fields."""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

EVIDENCE = Path(__file__).resolve().parents[2]
if str(EVIDENCE) not in sys.path:
    sys.path.insert(0, str(EVIDENCE))

from factor_dsl import dsl            # noqa: E402

VERSION = 'phase5.2-factor-card/v1'
MAX_BYTES = 8192
BASE_FIELDS = {'version', 'card_id', 'parent_card_id', 'hypothesis', 'dsl',
               'expected_failure_modes'}
VARIANT_FIELDS = BASE_FIELDS | {'target_metric', 'change_reason'}
FORBIDDEN = re.compile(r'(/|\\|[A-Za-z]:|\btool|\bshell|\bexec|\bimport|\bpath\b)',
                       re.IGNORECASE)
CARD_CONTRACT = {
    'required': ['version', 'card_id', 'parent_card_id', 'hypothesis', 'dsl',
                 'expected_failure_modes'],
    'variant_extra': ['target_metric', 'change_reason'],
    'target_metrics': ['rank_ic', 'icir', 'monotonicity', 'turnover'],
    'parent_rule': 'batch 0: null; later batches: an earlier evaluated card_id',
}
CARD_ID = re.compile(r'^[a-z0-9][a-z0-9_-]{1,31}$')


class CardError(Exception):
    pass


def _no_duplicates(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise CardError(f'duplicate JSON key: {key}')
        data[key] = value
    return data


def parse(text: str) -> dict:
    if not isinstance(text, str):
        raise CardError('card must be text')
    if len(text.encode('utf-8')) > MAX_BYTES:
        raise CardError('card exceeds 8192 bytes')
    try:
        card = json.loads(text, object_pairs_hook=_no_duplicates)
    except json.JSONDecodeError as exc:
        raise CardError(f'invalid JSON: {exc}')
    if not isinstance(card, dict):
        raise CardError('card root must be an object')
    version = card.get('version')
    if version != VERSION:
        raise CardError(f'version must be {VERSION}')
    fields = set(card)
    if fields not in (BASE_FIELDS, VARIANT_FIELDS):
        extra = fields - VARIANT_FIELDS
        missing = (BASE_FIELDS if fields - VARIANT_FIELDS else VARIANT_FIELDS) - fields
        raise CardError(f'card fields invalid: extra={sorted(extra)} missing={sorted(missing)}')
    if not CARD_ID.match(str(card.get('card_id', ''))):
        raise CardError('card_id must be a short lowercase identifier')
    parent = card.get('parent_card_id')
    variant = 'target_metric' in fields
    if variant and (not isinstance(parent, str) or not CARD_ID.match(parent)):
        raise CardError('variant cards need an evaluated parent card id')
    if not variant and parent is not None:
        raise CardError('initial card parent must be null')
    hypothesis = card.get('hypothesis')
    if not isinstance(hypothesis, str) or not 8 <= len(hypothesis) <= 500:
        raise CardError('hypothesis must be 8..500 characters')
    if FORBIDDEN.search(hypothesis):
        raise CardError('hypothesis must not contain paths, tools or code')
    failure_modes = card.get('expected_failure_modes')
    if not isinstance(failure_modes, list) or not failure_modes or \
            not all(isinstance(item, str) and item for item in failure_modes):
        raise CardError('expected_failure_modes must be a non-empty string list')
    for item in failure_modes:
        if FORBIDDEN.search(item):
            raise CardError('expected_failure_modes must not contain paths, tools or code')
    try:
        dsl.parse(card.get('dsl', ''))
    except dsl.DSLError as exc:
        raise CardError(f'invalid dsl: {exc}')
    if variant:
        metric = card.get('target_metric')
        if metric not in ('rank_ic', 'icir', 'monotonicity', 'turnover'):
            raise CardError('target_metric is not a screening field')
        reason = card.get('change_reason')
        if not isinstance(reason, str) or not 8 <= len(reason) <= 300:
            raise CardError('change_reason must be 8..300 characters')
        if FORBIDDEN.search(reason):
            raise CardError('change_reason must stay textual')
    return card


def canonical_dsl(expression: str) -> str:
    """Whitespace-insensitive structure key, so renaming cannot bypass de-dup."""
    return ''.join(str(expression).split())


def digest(card: dict) -> str:
    blob = json.dumps(card, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(blob).hexdigest()
