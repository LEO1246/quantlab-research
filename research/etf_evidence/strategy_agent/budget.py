"""Append-only budget/experiment ledger v3: replay is the only authority."""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

VERSION = 'phase5.2-budget/v3'
CAPS = (24, 20, 20)
TOTAL = 64
EVENTS = {'header', 'batch_open', 'attempt', 'attempt_result', 'batch_end',
          'finalized', 'validation_reserved', 'validation_succeeded', 'validation_failed'}
STATUSES = {'ok', 'invalid', 'duplicate', 'error', 'insufficient'}


class BudgetError(Exception):
    pass


def sha(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


class Budget:
    def __init__(self, root: Path, experiment_id: str, fingerprint: str, binding=None):
        if not experiment_id or any(part in experiment_id for part in ('/', '\\', '..')):
            raise BudgetError('experiment_id must be one safe path segment')
        self.root = Path(root)
        self.experiment_id = experiment_id
        self.fingerprint = fingerprint
        self.binding = binding
        self.dir = self.root / experiment_id
        self.ledger = self.dir / 'budget_ledger.jsonl'
        self.lock_path = self.dir / '.lock'
        self.fd = None
        self._open = None

    # ---- io ---------------------------------------------------------------
    def initialise(self):
        if self.dir.exists():
            raise BudgetError('experiment directory already exists')
        self.dir.mkdir(parents=True)
        self._append({'event': 'header', 'version': VERSION,
                      'experiment_id': self.experiment_id,
                      'fingerprint': self.fingerprint,
                      'binding': self.binding or {},
                      'caps': list(CAPS), 'total': TOTAL})

    def _append(self, record):
        with open(self.ledger, 'a', encoding='utf-8') as handle:
            handle.write(json.dumps(record, sort_keys=True, ensure_ascii=False) + '\n')
            handle.flush()
            os.fsync(handle.fileno())

    def _lock(self):
        try:
            self.fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_RDWR)
        except FileExistsError:
            raise BudgetError('lock held by another process')

    def _unlock(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        self.lock_path.unlink(missing_ok=True)

    # ---- replay -----------------------------------------------------------
    def state(self, allow_open: bool = False):
        if not self.ledger.is_file():
            raise BudgetError('ledger missing')
        raw = self.ledger.read_bytes()
        if not raw or not raw.endswith(b'\n'):
            raise BudgetError('ledger truncated')
        records = []
        for number, line in enumerate(raw.decode('utf-8').splitlines(), 1):
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                raise BudgetError(f'corrupt line {number}')
            if not isinstance(record, dict) or record.get('event') not in EVENTS:
                raise BudgetError(f'unknown event line {number}')
            records.append(record)
        header = records[0]
        if header.get('event') != 'header' or header.get('version') != VERSION:
            raise BudgetError('bad header')
        if header.get('experiment_id') != self.experiment_id or \
                header.get('fingerprint') != self.fingerprint:
            raise BudgetError('ledger bound to another experiment')
        if header.get('caps') != list(CAPS) or header.get('total') != TOTAL:
            raise BudgetError('caps mismatch')
        if self.binding is not None and header.get('binding') != self.binding:
            raise BudgetError('input binding mismatch')
        counts, last_end, opened, open_size = [0, 0, 0], -1, None, 0
        attempt_no = 0
        attempts = {}
        results = {}
        eligible_order = []
        cards = {}
        finalized = None
        reserved = terminal = False
        for record in records[1:]:
            event = record['event']
            if event == 'batch_open':
                if opened is not None or finalized is not None or reserved:
                    raise BudgetError('batch after close')
                batch = record.get('batch')
                if batch != last_end + 1 or batch not in (0, 1, 2):
                    raise BudgetError('batch order')
                size = record.get('size')
                if not isinstance(size, int) or not 0 <= size <= CAPS[batch] or \
                        sum(counts) + size > TOTAL:
                    raise BudgetError('batch size')
                opened, open_size = batch, size
            elif event == 'attempt':
                if opened is None or record.get('batch') != opened:
                    raise BudgetError('attempt outside batch')
                expected = attempt_no + 1
                if record.get('attempt_no') != expected:
                    raise BudgetError('attempt sequence broken')
                if counts[opened] >= open_size:
                    raise BudgetError('attempt beyond declared size')
                if not isinstance(record.get('sha256'), str):
                    raise BudgetError('attempt without hash')
                attempt_no = expected
                counts[opened] += 1
                attempts[expected] = record
            elif event == 'attempt_result':
                number = record.get('attempt_no')
                if number not in attempts or number in results:
                    raise BudgetError('result without exactly one reservation')
                if attempts[number]['batch'] != record.get('batch'):
                    raise BudgetError('result batch mismatch')
                if record.get('status') not in STATUSES:
                    raise BudgetError('bad result status')
                results[number] = record
                card_id = record.get('card_id')
                if record.get('card_json') is not None:
                    if not isinstance(card_id, str):
                        raise BudgetError('accepted card without id')
                    if (cards.get(card_id) or {}).get('card_json') is not None:
                        raise BudgetError('card id overwritten')
                    cards[card_id] = dict(record, batch=record.get('batch'))
                    if (record.get('metrics') or {}).get('eligible') and \
                            card_id not in eligible_order:
                        eligible_order.append(card_id)
            elif event == 'batch_end':
                if opened is None or record.get('batch') != opened:
                    raise BudgetError('batch_end mismatch')
                if counts[opened] != open_size:
                    raise BudgetError('batch not fully reserved')
                last_end, opened = opened, None
            elif event == 'finalized':
                if opened is not None or finalized is not None or reserved:
                    raise BudgetError('finalized order')
                expected = eligible_order[0] if eligible_order else None
                if record.get('no_advance'):
                    if expected is not None:
                        raise BudgetError('no_advance conflicts with an eligible card')
                    finalized = {'card_id': None, 'no_advance': True}
                else:
                    card_id = record.get('card_id')
                    if card_id != expected:
                        raise BudgetError('finalized card is not the first eligible one')
                    finalized = {'card_id': card_id, 'no_advance': False}
            elif event == 'validation_reserved':
                if opened is not None or finalized is None or reserved or terminal:
                    raise BudgetError('reservation order')
                if not finalized['card_id']:
                    raise BudgetError('no card to validate')
                reserved = True
            elif event in ('validation_succeeded', 'validation_failed'):
                if not reserved or terminal:
                    raise BudgetError('terminal order')
                terminal = True
        if opened is not None and not allow_open:
            raise BudgetError('ledger ends inside batch')
        return {'counts': counts, 'last_end': last_end, 'attempts': attempts,
                'results': results, 'cards': cards, 'finalized': finalized,
                'reserved': reserved, 'terminal': terminal,
                'eligible': eligible_order, 'binding': header.get('binding')}

    # ---- batches ----------------------------------------------------------
    def open_batch(self, batch, size):
        if batch not in (0, 1, 2):
            raise BudgetError('batch must be 0..2')
        self._lock()
        try:
            state = self.state()
            if state['finalized'] is not None or state['reserved'] or state['terminal']:
                raise BudgetError('experiment closed for new batches')
            if batch != state['last_end'] + 1:
                raise BudgetError('batch skipped or repeated')
            if size > CAPS[batch] or sum(state['counts']) + size > TOTAL:
                raise BudgetError('batch exceeds budget')
            self._append({'event': 'batch_open', 'batch': batch, 'size': size,
                          'at': int(time.time())})
            self._open = {'batch': batch, 'size': size,
                          'attempt_no': max(state['attempts'], default=0)}
            return _OpenBatch(self)
        except BaseException:
            self._unlock()
            raise

    def _reserve(self, text):
        self._open['attempt_no'] += 1
        self._append({'event': 'attempt', 'batch': self._open['batch'],
                      'attempt_no': self._open['attempt_no'], 'sha256': sha(text),
                      'at': int(time.time())})
        return self._open['attempt_no']

    def _result(self, attempt_no, card_id, status, card_json=None,
                dsl_key=None, metrics=None):
        self._append({'event': 'attempt_result', 'batch': self._open['batch'],
                      'attempt_no': attempt_no, 'card_id': card_id, 'status': status,
                      'card_json': card_json, 'dsl_key': dsl_key,
                      'metrics': metrics, 'at': int(time.time())})

    def _close(self):
        self._append({'event': 'batch_end', 'batch': self._open['batch'],
                      'at': int(time.time())})
        self._open = None
        self._unlock()

    def quota(self):
        """Locked projection of next batch index, its available slots and the total."""
        self._lock()
        try:
            state = self.state()
            closed = (state['finalized'] is not None or state['reserved']
                      or state['terminal'])
            counts = state['counts']
            available = [max(0, CAPS[i] - counts[i]) for i in range(3)]
            return {'next_batch': None if closed or state['last_end'] + 1 > 2
                    else state['last_end'] + 1,
                    'batch': available[state['last_end'] + 1]
                    if 0 <= state['last_end'] + 1 <= 2 else 0,
                    'per_batch': available,
                    'total': max(0, TOTAL - sum(counts)),
                    'closed': closed}
        finally:
            self._unlock()

    # ---- freeze / validation ---------------------------------------------
    def finalize(self):
        """Derive the frozen card from persisted eligibility; no caller choice."""
        self._lock()
        try:
            state = self.state()
            if state['finalized'] is not None:
                return state['finalized']
            if state['reserved'] or state['terminal']:
                raise BudgetError('cannot finalize after reservation')
            if state['eligible']:
                self._append({'event': 'finalized', 'card_id': state['eligible'][0],
                              'no_advance': False, 'at': int(time.time())})
            else:
                self._append({'event': 'finalized', 'card_id': None,
                              'no_advance': True, 'at': int(time.time())})
            return self.state()['finalized']
        finally:
            self._unlock()

    def reserve_validation(self):
        self._lock()
        try:
            state = self.state()
            if state['finalized'] is None:
                raise BudgetError('nothing finalized')
            if state['reserved'] or state['terminal']:
                raise BudgetError('validation already consumed')
            self._append({'event': 'validation_reserved', 'at': int(time.time())})
            os.fsync(self.fd if self.fd is not None else 0)
        finally:
            self._unlock()

    def finish_validation(self, ok, digest=None):
        self._lock()
        try:
            state = self.state()
            if not state['reserved'] or state['terminal']:
                raise BudgetError('no armed reservation')
            record = {'event': 'validation_succeeded' if ok else 'validation_failed',
                      'at': int(time.time())}
            if ok and digest:
                record['digest'] = digest
            self._append(record)
        finally:
            self._unlock()


class _OpenBatch:
    def __init__(self, budget):
        self.budget = budget

    def reserve(self, text):
        return self.budget._reserve(text)

    def result(self, attempt_no, card_id, status, card_json=None,
               dsl_key=None, metrics=None):
        if status not in STATUSES:
            raise BudgetError('bad status')
        self.budget._result(attempt_no, card_id, status, card_json, dsl_key, metrics)

    def close(self):
        self.budget._close()
