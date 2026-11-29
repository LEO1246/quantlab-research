"""Fixed 64-candidate set for one round: deterministic order, seed and version."""
from __future__ import annotations

import random

VERSION = 'phase5.0-candidates/v1'
SEED = 20250101
LIMIT = 64

BASE = [
    'close', 'open', 'high', 'low', 'volume',
    'close / open', 'high - low', '(high - low) / close', 'close / ts_mean(close,5)',
    'close / ts_mean(close,10)', 'close / ts_mean(close,20)', 'close / ts_mean(close,40)',
    'close / ts_mean(close,60)', 'volume / ts_mean(volume,5)', 'volume / ts_mean(volume,10)',
    'volume / ts_mean(volume,20)', 'ts_delta(close,5) / close', 'ts_delta(close,10) / close',
    'ts_zscore(close,5)', 'ts_zscore(close,10)', 'ts_zscore(close,20)', 'ts_zscore(close,40)',
    'ts_std(close,5) / close', 'ts_std(close,10) / close', 'ts_mean(close,5) / ts_mean(close,20)',
    'ts_mean(close,10) / ts_mean(close,40)', 'ts_mean(volume,5) / ts_mean(volume,20)',
    'rank(close)', 'rank(volume)', 'rank(close / ts_mean(close,5))',
    'rank(ts_delta(close,5))', 'rank(ts_zscore(close,10))', 'rank(close / open)',
    'clip(ts_zscore(close,20),-3,3)', 'clip(ts_delta(close,5) / close,-0.1,0.1)',
    'ts_mean(close / open,5)', 'ts_mean(high - low,10)', 'ts_mean(ts_std(close,5),10)',
    'close / ts_mean(close,5) - 1', '(close - ts_mean(close,20)) / ts_std(close,20)',
    '(ts_mean(close,5) - ts_mean(close,20)) / ts_std(close,20)',
    'volume / ts_mean(volume,5) - 1', 'ts_delta(volume,10)', 'rank(ts_delta(volume,10))',
    'close / (high + 0.000001)', 'low / close', '(close - open) / open',
    'ts_mean((close - open) / open,5)', 'ts_std((close - open) / open,10)',
    'rank(ts_mean(close / open,20))', 'clip(close / ts_mean(close,60),0.5,1.5)',
    'clip(ts_zscore(volume,20),-3,3)', '(high - close) / (high - low + 0.000001)',
    'rank((high - low) / close)', 'ts_mean(volume,5) / ts_mean(volume,60)',
    'ts_delta(ts_mean(close,5),5)', 'rank(ts_mean(close,10) / close)',
    'rank(ts_std(close,20))', 'ts_zscore(volume,10)', 'close / ts_std(close,20)',
    'rank(close / ts_mean(close,20))', 'ts_mean(rank(close),5)',
]


def generate(limit: int = LIMIT) -> list[str]:
    """Exactly ``limit`` strings in a frozen order; invalid limits are refused."""
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ValueError(f'candidate limit must be an integer, got {type(limit).__name__}')
    if limit < 0 or limit > LIMIT:
        raise ValueError(f'candidate limit must be within 0..{LIMIT}, got {limit}')
    rng = random.Random(SEED)
    pool = list(BASE)
    filler = []
    while len(pool) + len(filler) < limit:
        window = rng.choice((5, 10, 20, 40, 60))
        template = rng.choice((
            f'ts_zscore(close,{window})',
            f'close / ts_mean(close,{window})',
            f'ts_delta(close,{window}) / close',
            f'rank(ts_mean(close,{window}))',
            f'ts_mean(close / open,{window})',
            f'clip(ts_zscore(volume,{window}),-3,3)',
        ))
        filler.append(template)
    return (pool + filler)[:limit]
