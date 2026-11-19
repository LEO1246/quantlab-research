"""Run the existing independent PoC checks through the pytest gate."""

import runpy
from pathlib import Path

import pytest

POC = runpy.run_path(str(Path(__file__).resolve().parents[2] / "_sprint0_poc.py"))


def test_independent_assertions():
    POC["check"](POC["run"])


def _future_leak(rows, cutoff, entry, exit_):
    return POC["run"](rows, float("inf"), entry, exit_)


def _one_fee_only(rows, cutoff, entry, exit_):
    score, pnl = POC["run"](rows, cutoff, entry, exit_)
    return score, pnl + 1 if score is not None and score > 0 else pnl


@pytest.mark.parametrize("mutant", [_future_leak, _one_fee_only], ids=["PIT", "COST"])
def test_independent_assertions_detect_fault(mutant):
    with pytest.raises(AssertionError):
        POC["check"](mutant)
