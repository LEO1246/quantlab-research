"""Restricted factor DSL: whitelist tokenizer/parser, own tree, fixed dispatch.

No eval/exec. Only arithmetic, rank, ts_mean/std/delta/zscore and clip are accepted;
windows and clip bounds are literals; text <= 256 bytes, <= 24 nodes, depth <= 4 and
the propagated look-back may not exceed 60 trading days.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

FIELDS = ('open', 'high', 'low', 'close', 'volume')
WINDOWS = (5, 10, 20, 40, 60)
MAX_BYTES = 256
MAX_NODES = 24
MAX_DEPTH = 4
MAX_LOOKBACK = 60


class DSLError(Exception):
    pass


@dataclass(frozen=True)
class Node:
    kind: str            # field | const | unary | bin | call
    name: str = ''
    value: float = 0.0
    children: tuple = ()
    window: int = 0
    lo: float = 0.0
    hi: float = 0.0


TOKEN = re.compile(r"\s*(?:(\d+\.?\d*|\.\d+)|([A-Za-z_][A-Za-z0-9_]*)|(\+|-|\*|/|\(|\)|,))")


def tokenize(text: str):
    if not isinstance(text, str) or not text.strip():
        raise DSLError('empty expression')
    if len(text.encode('utf-8')) > MAX_BYTES:
        raise DSLError('expression exceeds 256 bytes')
    pos, tokens = 0, []
    while pos < len(text):
        match = TOKEN.match(text, pos)
        if not match:
            raise DSLError(f'illegal character at {pos}: {text[pos:pos+8]!r}')
        number, name, symbol = match.groups()
        tokens.append(('num', number) if number else ('name', name) if name else ('sym', symbol))
        pos = match.end()
    return tokens


class Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.i = 0

    def peek(self):
        return self.tokens[self.i] if self.i < len(self.tokens) else (None, None)

    def take(self, kind=None, value=None):
        item = self.peek()
        if item[0] is None or (kind and item[0] != kind) or (value and item[1] != value):
            raise DSLError(f'expected {value or kind}, got {item}')
        self.i += 1
        return item

    def parse(self):
        node = self.expr()
        if self.i != len(self.tokens):
            raise DSLError(f'unexpected token: {self.peek()}')
        return node

    def expr(self):
        node = self.term()
        while self.peek() == ('sym', '+') or self.peek() == ('sym', '-'):
            op = self.take('sym')[1]
            node = Node('bin', op, children=(node, self.term()))
        return node

    def term(self):
        node = self.unary()
        while self.peek() == ('sym', '*') or self.peek() == ('sym', '/'):
            op = self.take('sym')[1]
            node = Node('bin', op, children=(node, self.unary()))
        return node

    def unary(self):
        if self.peek() == ('sym', '-') or self.peek() == ('sym', '+'):
            op = self.take('sym')[1]
            node = self.unary()
            return Node('unary', op, children=(node,))
        return self.atom()

    def atom(self):
        kind, value = self.peek()
        if kind == 'num':
            self.take('num')
            number = float(value)
            if not math.isfinite(number):
                raise DSLError('constant must be finite')
            return Node('const', value=number)
        if kind == 'sym' and value == '(':
            self.take('sym', '(')
            node = self.expr()
            self.take('sym', ')')
            return node
        if kind == 'name':
            name = self.take('name')[1]
            if self.peek() == ('sym', '('):
                return self.call(name)
            if name not in FIELDS:
                raise DSLError(f'unknown field: {name}')
            return Node('field', name)
        raise DSLError(f'unexpected token: {(kind, value)}')

    def call(self, name):
        self.take('sym', '(')
        args = []
        if not (self.peek() == ('sym', ')')):
            args.append(self.expr())
            while self.peek() == ('sym', ','):
                self.take('sym', ',')
                args.append(self.expr())
        self.take('sym', ')')
        if name == 'rank':
            if len(args) != 1:
                raise DSLError('rank takes exactly one argument')
            return Node('call', name, children=tuple(args))
        if name in ('ts_mean', 'ts_std', 'ts_delta', 'ts_zscore'):
            window_value = _literal(args[1]) if len(args) == 2 else None
            if len(args) != 2 or window_value is None:
                raise DSLError(f'{name} needs a literal window')
            window = int(window_value)
            if window not in WINDOWS or window != window_value:
                raise DSLError(f'window must be one of {WINDOWS}')
            return Node('call', name, children=(args[0],), window=window)
        if name == 'clip':
            lo = _literal(args[1]) if len(args) == 3 else None
            hi = _literal(args[2]) if len(args) == 3 else None
            if len(args) != 3 or lo is None or hi is None:
                raise DSLError('clip needs literal bounds')
            if not (math.isfinite(lo) and math.isfinite(hi)) or lo > hi:
                raise DSLError('clip bounds are invalid')
            return Node('call', name, children=(args[0],), lo=lo, hi=hi)
        raise DSLError(f'unknown function: {name}')


def _literal(node):
    if node.kind == 'const':
        return node.value
    if node.kind == 'unary' and node.children[0].kind == 'const':
        value = node.children[0].value
        return value if node.name == '+' else -value
    return None


def _measure(node):
    nodes = 1 + sum(_measure(child)[0] for child in node.children)
    depth = 1 + max((_measure(child)[1] for child in node.children), default=0)
    return nodes, depth


def lookback(node) -> int:
    if node.kind in ('field', 'const'):
        return 0
    if node.kind == 'unary':
        return lookback(node.children[0])
    if node.kind == 'bin':
        return max(lookback(c) for c in node.children)
    if node.name == 'rank':
        return lookback(node.children[0])
    if node.name in ('ts_mean', 'ts_std', 'ts_zscore'):
        return lookback(node.children[0]) + node.window - 1
    if node.name == 'ts_delta':
        return lookback(node.children[0]) + node.window
    if node.name == 'clip':
        return lookback(node.children[0])
    raise DSLError(f'unknown node {node.name}')


def parse(text: str) -> Node:
    node = Parser(tokenize(text)).parse()
    nodes, depth = _measure(node)
    if nodes > MAX_NODES:
        raise DSLError(f'expression has {nodes} nodes (max {MAX_NODES})')
    if depth > MAX_DEPTH:
        raise DSLError(f'expression depth {depth} (max {MAX_DEPTH})')
    span = lookback(node)
    if span > MAX_LOOKBACK:
        raise DSLError(f'look-back span {span} exceeds {MAX_LOOKBACK} days')
    return node


def _finite(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _mean(values):
    return sum(values) / len(values)


def _std_pop(values):
    mean = _mean(values)
    return math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))


def _rank_percentile(values):
    """Average-rank percentile in [0, 1]; None entries are ignored."""
    present = [(v, key) for key, v in values.items() if v is not None]
    if not present:
        return {key: None for key in values}
    present.sort(key=lambda item: (item[0], item[1]))
    ranks = {}
    i = 0
    n = len(present)
    while i < n:
        j = i
        while j + 1 < n and present[j + 1][0] == present[i][0]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[present[k][1]] = avg / n
        i = j + 1
    return {key: ranks.get(key) for key in values}


def validate_panel(panel: dict):
    """Strict shared axis: same non-empty ascending unique sessions for every symbol."""
    if not isinstance(panel, dict) or not panel:
        raise DSLError('panel must be a non-empty mapping of symbol -> bars')
    axis = None
    for symbol, bars in panel.items():
        if not isinstance(symbol, str) or not symbol:
            raise DSLError('panel symbol keys must be non-empty strings')
        if not isinstance(bars, list) or not bars:
            raise DSLError(f'panel rows missing for {symbol}')
        sessions = []
        for bar in bars:
            if not isinstance(bar, dict) or 'session' not in bar:
                raise DSLError(f'bar without session for {symbol}')
            sessions.append(bar['session'])
        if sessions != sorted(sessions) or len(set(sessions)) != len(sessions):
            raise DSLError(f'sessions for {symbol} must be ascending and unique')
        if axis is None:
            axis = sessions
        elif sessions != axis:
            raise DSLError(f'{symbol} sessions do not match the panel axis')
    return axis


class Evaluator:
    """Panel: {symbol: [ {field: float,...} per session ]}; missing field -> None."""

    def __init__(self, panel: dict):
        self.sessions = validate_panel(panel)
        self.panel = panel

    def field(self, symbol, index, name):
        bars = self.panel[symbol]
        if index < 0 or index >= len(bars):
            return None
        return _finite(bars[index].get(name))

    def eval_symbol(self, node, symbol, index):
        if node.kind == 'const':
            return node.value
        if node.kind == 'field':
            return self.field(symbol, index, node.name)
        if node.kind == 'unary':
            value = self.eval_symbol(node.children[0], symbol, index)
            return None if value is None else (-value if node.name == '-' else value)
        if node.kind == 'bin':
            left = self.eval_symbol(node.children[0], symbol, index)
            right = self.eval_symbol(node.children[1], symbol, index)
            if left is None or right is None:
                return None
            try:
                if node.name == '+':
                    return _finite(left + right)
                if node.name == '-':
                    return _finite(left - right)
                if node.name == '*':
                    return _finite(left * right)
                if right == 0:
                    return None
                return _finite(left / right)
            except (OverflowError, ZeroDivisionError):
                return None
        if node.name == 'rank':
            values = {s: self.eval_symbol(node.children[0], s, index) for s in self.panel}
            return _rank_percentile(values)[symbol]
        if node.name == 'clip':
            value = self.eval_symbol(node.children[0], symbol, index)
            if value is None:
                return None
            return min(max(value, node.lo), node.hi)
        if node.name == 'ts_delta':
            now = self.eval_symbol(node.children[0], symbol, index)
            before = self.eval_symbol(node.children[0], symbol, index - node.window)
            return None if now is None or before is None else _finite(now - before)
        window = node.window
        values = [self.eval_symbol(node.children[0], symbol, index - k) for k in range(window)]
        if any(v is None for v in values):
            return None
        try:
            if node.name == 'ts_mean':
                return _finite(_mean(values))
            if node.name == 'ts_std':
                return _finite(_std_pop(values))
            if node.name == 'ts_zscore':
                std = _std_pop(values)
                if std == 0:
                    return None
                return _finite((values[0] - _mean(values)) / std)
        except (OverflowError, ValueError):
            return None
        raise DSLError(f'unknown operator {node.name}')

    def matrix(self, node):
        return {session: {symbol: self.eval_symbol(node, symbol, index)
                          for symbol in self.panel}
                for index, session in enumerate(self.sessions_list())}

    def sessions_list(self):
        return list(self.sessions)
