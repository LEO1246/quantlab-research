"""Session rebuilt from the ledger; binding and freeze are engine-derived."""
from __future__ import annotations

import json

from . import cards
from .budget import BudgetError


class SessionError(Exception):
    pass


class Session:
    def __init__(self, budget, engine):
        self.budget = budget
        self.engine = engine
        state = self.budget.state()
        self._check_binding(state)
        self._replay(state)

    def _check_binding(self, state):
        if state['binding'] != self.engine.binding:
            raise SessionError('ledger binding does not match the admitted engine')

    def _replay(self, state):
        self.cards, self.metrics, self.order, self.lineage, self.keys = {}, {}, [], {}, set()
        for number in sorted(state['results']):
            record = state['results'][number]
            if record.get('card_json') is None:
                continue
            card = cards.parse(record['card_json'])
            self.cards[card['card_id']] = card
            self.metrics[card['card_id']] = record.get('metrics') or {}
            self.order.append(card['card_id'])
            self.lineage[card['card_id']] = record['batch']
            if record.get('dsl_key'):
                self.keys.add(record['dsl_key'])

    def submit(self, batch, texts):
        if batch not in (0, 1, 2) or len(texts) > (24 if batch == 0 else 20):
            raise SessionError('batch/cap violation')
        if not all(isinstance(text, str) for text in texts):
            raise SessionError('cards must be JSON text')
        handle = self.budget.open_batch(batch, len(texts))
        try:
            state = self.budget.state(allow_open=True)
            self._check_binding(state)
            self._replay(state)
            results = []
            for text in texts:
                number = handle.reserve(text)
                try:
                    card = cards.parse(text)
                except cards.CardError:
                    cid = f'invalid-{number:03d}'
                    handle.result(number, cid, 'invalid')
                    results.append({'card_id': cid, 'status': 'invalid'})
                    continue
                cid, parent = card['card_id'], card.get('parent_card_id')
                if cid in self.cards:
                    handle.result(number, cid, 'duplicate')
                    results.append({'card_id': cid, 'status': 'duplicate'})
                    continue
                if (batch == 0 and parent is not None) or \
                        (batch > 0 and (parent is None or parent not in self.lineage
                                        or self.lineage[parent] >= batch)):
                    handle.result(number, cid, 'invalid')
                    results.append({'card_id': cid, 'status': 'invalid'})
                    continue
                key = cards.canonical_dsl(card['dsl'])
                if key in self.keys:
                    handle.result(number, cid, 'duplicate')
                    results.append({'card_id': cid, 'status': 'duplicate'})
                    continue
                self.keys.add(key)
                prior = [self.cards[cid] for cid in self.order
                         if self.metrics[cid].get('eligible')]
                record = self.engine.evaluate(card, prior_cards=prior)
                eligible = self.engine.qualifies(record)
                metrics = {'coverage': record['coverage']['valid_days'],
                           'rank_ic': record['ic']['mean'], 'icir': record['ic']['icir'],
                           'monotonicity': record['groups']['monotonicity'],
                           'turnover': record['turnover']['mean'],
                           'dedup': record['correlation']['status'],
                           'eligible': eligible, 'reason': record['reason']}
                duplicate = bool((record.get('correlation') or {}).get('duplicate'))
                status = 'duplicate' if duplicate else ('ok' if eligible else 'insufficient')
                handle.result(number, cid, status, json.dumps(card, sort_keys=True),
                              key, metrics)
                self.cards[cid] = card
                self.metrics[cid] = metrics
                self.order.append(cid)
                self.lineage[cid] = batch
                results.append({'card_id': cid, 'status': status})
            return results
        finally:
            handle.close()

    def screen(self):
        state = self.budget.state()
        self._check_binding(state)
        self._replay(state)
        eligible = [cid for cid in self.order if self.metrics[cid].get('eligible')]
        return {'schema': 'phase5.2-screen/v3', 'qualified': bool(eligible),
                'cards': eligible,
                'feedback': [{k: self.metrics[cid][k] for k in
                              ('rank_ic', 'icir', 'monotonicity', 'turnover',
                               'coverage', 'dedup', 'reason')} | {'card_id': cid}
                             for cid in self.order]}

    def freeze(self):
        state = self.budget.state()
        self._check_binding(state)
        try:
            return self.budget.finalize()
        except BudgetError as exc:
            raise SessionError(str(exc))

    def validate(self):
        out = self.budget.dir / 'validation_output'
        if out.exists():
            raise SessionError('validation output already exists')
        state = self.budget.state()
        self._check_binding(state)
        if not state['finalized'] or state['finalized']['no_advance']:
            raise SessionError('nothing advanced; no validation allowed')
        self._replay(state)
        card_id = state['finalized']['card_id']
        card = self.cards.get(card_id)
        if card is None:
            raise SessionError('frozen card is not replayable; refusing to consume')
        self.budget.reserve_validation()
        try:
            result = self.engine.validate(card, out)
        except BaseException:
            self.budget.finish_validation(False)
            raise
        self.budget.finish_validation(True, result['digest'])
        return result
