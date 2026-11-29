"""Fixed evaluation funnel: RankIC, ICIR, quintiles, turnover and per-factor de-dup."""
from __future__ import annotations

import hashlib
import json
import math
from statistics import mean, median, stdev

from . import dsl

SCHEMA = 'phase5.0-factor-diagnostics/v1'
MIN_SYMBOLS = 5
MIN_DAYS = 5
DUP_THRESHOLD = 0.90


def spearman(pairs):
    """Average-rank Spearman; ties are broken stably by the input order."""
    if len(pairs) < 2:
        return None
    def ranks(values):
        order = sorted(range(len(values)), key=lambda i: (values[i], i))
        out = [0.0] * len(values)
        i = 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
                j += 1
            avg = (i + j) / 2 + 1
            for k in range(i, j + 1):
                out[order[k]] = avg
            i = j + 1
        return out
    xs, ys = ranks([p[0] for p in pairs]), ranks([p[1] for p in pairs])
    mx, my = mean(xs), mean(ys)
    num = sum((a - mx) * (b - my) for a, b in zip(xs, ys))
    den = math.sqrt(sum((a - mx) ** 2 for a in xs) * sum((b - my) ** 2 for b in ys))
    return None if den == 0 else num / den


def labels(panel):
    """Next open-to-close return per (symbol, session); validated on the shared axis."""
    dsl.validate_panel(panel)
    out = {}
    for symbol, bars in panel.items():
        for i in range(len(bars) - 1):
            nxt = bars[i + 1]
            open_, close = nxt.get('open'), nxt.get('close')
            try:
                open_value, close_value = float(open_), float(close)
            except (TypeError, ValueError, OverflowError):
                continue
            if not (math.isfinite(open_value) and math.isfinite(close_value)) or open_value == 0:
                continue
            try:
                ret = close_value / open_value - 1
            except (OverflowError, ZeroDivisionError):
                continue
            if math.isfinite(ret):
                out[(symbol, bars[i]['session'])] = ret
    return out


def assign_groups(symbols_sorted, signals):
    """Single grouping rule shared by quintiles and turnover.

    Ascending (value, symbol key) order; ties at a group boundary stay ordered by the
    frozen symbol key. Returns five symbol lists (low -> high) or None.
    """
    ordered = [s for s in symbols_sorted if signals.get(s) is not None]
    if len(ordered) < 5:
        return None
    ordered.sort(key=lambda s: (signals[s], s))
    groups = [[] for _ in range(5)]
    for i, symbol in enumerate(ordered):
        groups[min(4, i * 5 // len(ordered))].append(symbol)
    return groups


def quintiles(symbols_sorted, signals, label_row):
    groups = assign_groups(symbols_sorted, signals)
    if groups is None:
        return None
    usable = [[s for s in group if label_row.get(s) is not None] for group in groups]
    if any(not group for group in usable):
        return None
    means = [mean(label_row[s] for s in group) for group in usable]
    pairs = [(i + 1, means[i]) for i in range(5)]
    return {'group_means': means, 'monotonicity': spearman(pairs),
            'group_symbols': groups}


def top_weights(symbols_sorted, signals):
    """Equal weight on the highest group of the shared quintile split."""
    groups = assign_groups(symbols_sorted, signals)
    if groups is None:
        return None
    top = groups[-1]
    return {s: (1.0 / len(top)) for s in top}


def half_l1(previous, current):
    keys = set(previous) | set(current)
    return 0.5 * sum(abs(current.get(k, 0.0) - previous.get(k, 0.0)) for k in keys)


def evaluate(candidate, panel, library=None):
    """One diagnostics record; incomplete evidence is never reported as OK."""
    sessions = dsl.validate_panel(panel)
    symbols = sorted(panel)
    record = {'id': candidate['id'], 'expression': candidate['expression'],
              'status': 'ok', 'reason': None,
              'ic': {'mean': None, 'icir': None, 'days': 0, 'daily': []},
              'groups': {'group_means': None, 'monotonicity': None, 'days': 0},
              'turnover': {'mean': None, 'daily': []},
              'coverage': {'valid_cells': 0, 'total_cells': len(sessions) * len(symbols),
                           'valid_days': 0, 'ic_days': 0},
              'correlation': {'library_size': 0 if not library else len(library),
                              'factors': [], 'duplicate': False,
                              'status': 'empty_library' if not library else 'ok'},
              'signal_fingerprint': None}
    try:
        tree = dsl.parse(candidate['expression'])
        matrix = dsl.Evaluator(panel).matrix(tree)
    except dsl.DSLError as exc:
        record['status'] = 'rejected'
        record['reason'] = str(exc)
        return record
    label_rows = labels(panel)
    daily_ic, group_records = [], []
    weights_series = []
    for session in sessions:
        signals = {s: matrix[session].get(s) for s in symbols}
        label_row = {s: label_rows.get((s, session)) for s in symbols}
        valid = [s for s in symbols if signals[s] is not None and label_row[s] is not None]
        record['coverage']['valid_cells'] += len(valid)
        weights = top_weights(symbols, signals)
        weights_series.append(weights)
        if len(valid) < MIN_SYMBOLS:
            continue
        record['coverage']['valid_days'] += 1
        ic = spearman([(signals[s], label_row[s]) for s in valid])
        if ic is None:
            continue
        daily_ic.append(ic)
        groups = quintiles(symbols, signals, label_row)
        if groups:
            group_records.append(groups)
    record['ic']['days'] = len(daily_ic)
    record['coverage']['ic_days'] = len(daily_ic)
    record['ic']['daily'] = daily_ic
    if not daily_ic:
        record['status'] = 'constant' if record['coverage']['valid_days'] else 'no_samples'
        record['reason'] = 'no cross-sectional variation or no usable label rows'
    elif len(daily_ic) < MIN_DAYS:
        record['status'] = 'insufficient_coverage'
        record['reason'] = f'only {len(daily_ic)} usable IC days (<{MIN_DAYS})'
    else:
        record['ic']['mean'] = mean(daily_ic)
        spread = stdev(daily_ic)
        record['ic']['icir'] = (mean(daily_ic) / spread) if spread else None
        if group_records:
            record['groups']['group_means'] = [
                mean([g['group_means'][i] for g in group_records
                      if g['group_means'][i] is not None])
                if any(g['group_means'][i] is not None for g in group_records) else None
                for i in range(5)]
            monos = [g['monotonicity'] for g in group_records if g['monotonicity'] is not None]
            record['groups']['monotonicity'] = mean(monos) if monos else None
            record['groups']['days'] = len(group_records)
    # turnover is label-free: consecutive days with a defined top group
    series = []
    previous = None
    for weights in weights_series:
        if weights is None:
            previous = None
            continue
        if previous is not None:
            series.append(half_l1(previous, weights))
        previous = weights
    record['turnover']['daily'] = series
    record['turnover']['mean'] = mean(series) if series else None
    if library:
        factors, any_duplicate, any_insufficient = [], False, False
        for name, factor in library.items():
            values = []
            for session in sessions:
                pairs = []
                for symbol in symbols:
                    a = matrix[session].get(symbol)
                    b = (factor.get(session) or {}).get(symbol)
                    if a is not None and b is not None:
                        pairs.append((a, b))
                if len(pairs) >= MIN_SYMBOLS:
                    value = spearman(pairs)
                    if value is not None:
                        values.append(abs(value))
            detail = {'factor': name, 'days': len(values), 'median_abs_spearman': None,
                      'duplicate': False, 'status': 'ok'}
            if len(values) >= MIN_DAYS:
                detail['median_abs_spearman'] = median(values)
                detail['duplicate'] = detail['median_abs_spearman'] >= DUP_THRESHOLD
                any_duplicate = any_duplicate or detail['duplicate']
            else:
                detail['status'] = 'insufficient_overlap'
                any_insufficient = True
            factors.append(detail)
        record['correlation']['factors'] = factors
        record['correlation']['duplicate'] = any_duplicate
        usable = [d['median_abs_spearman'] for d in factors
                  if d['median_abs_spearman'] is not None]
        record['correlation']['median_abs_spearman'] = max(usable) if usable else None
        if any_duplicate:
            record['correlation']['status'] = 'ok'
            record['status'] = 'duplicate'
            record['reason'] = 'at least one old factor reached the duplicate threshold'
        elif any_insufficient:
            record['correlation']['status'] = 'insufficient_overlap'
            if record['status'] == 'ok':
                record['status'] = 'insufficient_overlap'
                record['reason'] = 'overlap with the old library is too short to exclude duplicates'
    from . import signal as signal_mod
    canonical = signal_mod.canonical_matrix(sessions, symbols, matrix)
    record['signal_fingerprint'] = signal_mod.fingerprint(canonical)
    return record


def run(panel, library=None, limit=64):
    """Evaluate the frozen candidate set; every attempt counts toward the budget."""
    from .candidates import VERSION as CANDIDATE_VERSION, generate
    expressions = generate(limit)
    records = [evaluate({'id': f'c{index:02d}', 'expression': expression}, panel, library)
               for index, expression in enumerate(expressions)]
    return {'schema': SCHEMA, 'version': 'phase5.0/v1',
            'candidate_set': {'version': CANDIDATE_VERSION, 'limit': limit,
                              'attempted': len(records)},
            'library': {'status': 'empty_library' if not library else 'ok',
                        'size': 0 if not library else len(library)},
            'candidates': records}
