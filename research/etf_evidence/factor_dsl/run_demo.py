"""Synthetic demo: diagnostics + versioned after-close signal for one candidate."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from factor_dsl import candidates, diagnostics, dsl, signal   # noqa: E402

DEFAULT_CANDIDATE = 'c00'


def run(panel_path: Path, out: Path, candidate_id: str = DEFAULT_CANDIDATE) -> dict:
    """Export the pre-declared candidate only; diagnostics status never picks it."""
    panel = json.loads(panel_path.read_text(encoding='utf-8'))
    sessions = dsl.validate_panel(panel)
    symbols = sorted(panel)
    report = diagnostics.run(panel)
    out.mkdir(parents=True, exist_ok=True)
    (out / 'factor_diagnostics.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    expressions = candidates.generate()
    index = int(candidate_id[1:]) if candidate_id.startswith('c') else -1
    if not 0 <= index < len(expressions):
        raise ValueError(f'candidate id outside the frozen set: {candidate_id}')
    expression = expressions[index]
    matrix = dsl.Evaluator(panel).matrix(dsl.parse(expression))
    payload = signal.build(candidate_id, sessions, symbols, matrix,
                           hashlib.sha256(panel_path.read_bytes()).hexdigest())
    signal.validate(payload)
    (out / 'factor_signal.json').write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    status = next((c['status'] for c in report['candidates']
                   if c['id'] == candidate_id), 'not_evaluated')
    return {'candidate': candidate_id, 'expression': expression, 'status': status,
            'sessions': len(sessions), 'symbols': len(symbols)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--panel', type=Path, default=HERE / 'fixtures' / 'synthetic_panel.json')
    parser.add_argument('--out', type=Path, default=HERE / 'out')
    parser.add_argument('--candidate-id', default=DEFAULT_CANDIDATE)
    args = parser.parse_args(argv)
    print(json.dumps(run(args.panel, args.out, args.candidate_id)))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
