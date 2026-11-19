# Disposable Sprint 0 evidence, not platform code.
# Implementation: poc-dev.
def run(rows, cutoff, entry, exit_):
    latest = max(
        (row for row in rows if row[0] <= cutoff),
        key=lambda row: row[0],
        default=None,
    )
    if latest is None:
        return None, 0
    score = latest[1]
    return score, exit_ - entry - 2 if score > 0 else 0

# Independent assertions: poc-test.
def check(run):
    assert run([(3, 2), (5, 8), (1, 9)], 3, 100, 101) == (2, -1)
    assert run([(3, 2), (7, 99), (1, 9), (5, -8)], 3, 100, 101) == (2, -1)
    assert run([(8, 4), (4, 6)], 3, 100, 110) == (None, 0)
    assert run([(3, 0), (1, 7), (5, 9)], 4, 100, 110) == (0, 0)
    assert run([(2, 7), (4, -3), (1, 5)], 4, 100, 90) == (-3, 0)

if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('Assertions must be enabled')
    check(run)
    print('PASS: 5 independent assertions; gross=1, round-trip fee=2, net=-1')
    # Lead's negative controls: prove the suite detects each injected fault.
    mutants = {
        'future-leak': lambda rows, cutoff, entry, exit_: run(rows, 1000, entry, exit_),
        'one-fee-only': lambda rows, cutoff, entry, exit_: (lambda s, p: (s, p + 1 if s and s > 0 else p))(*run(rows, cutoff, entry, exit_)),
    }
    for name, mutant in mutants.items():
        try:
            check(mutant)
        except AssertionError:
            print(f'PASS: detected {name}')
        else:
            raise RuntimeError(f'Undetected fault: {name}')
