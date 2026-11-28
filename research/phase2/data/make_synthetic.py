"""Generate the Phase 2 synthetic fixture (deterministic, offline).

The calendar is explicit and covers every week completely; the backtest window is a
sub-range. A truncated window therefore cannot close a week early.

Run:  python -B research/phase2/data/make_synthetic.py
"""

from __future__ import annotations

import datetime
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SYMBOLS = ["sh.510100", "sh.510200", "sh.510300", "sh.510400"]
WEEKS = [("2025-01-06", "2025-01-10"), ("2025-01-13", "2025-01-17"),
         ("2025-01-20", "2025-01-24"), ("2025-01-27", "2025-01-31"),
         ("2025-02-03", "2025-02-07"), ("2025-02-10", "2025-02-14")]
WINDOW = ("2025-01-06", "2025-01-31")
DRIFT = {
    "sh.510100": [150, 20, 30, 60, 10, 10],
    "sh.510200": [50, 200, 40, 20, 10, 10],
    "sh.510300": [-80, 120, 260, 10, 10, 10],
    "sh.510400": [100, -60, 90, 220, 10, 10],
}
SUSPENDED = ("sh.510400", "2025-01-13")


def week_sessions(week):
    start = datetime.date.fromisoformat(week[0])
    return [(start + datetime.timedelta(days=i)).isoformat() for i in range(5)]


def main():
    calendar = [s for week in WEEKS for s in week_sessions(week)]
    start = calendar.index(WINDOW[0])
    end = calendar.index(WINDOW[1])
    window = calendar[start:end + 1]
    rows = []
    for symbol in SYMBOLS:
        price = 1000
        for week_index, week in enumerate(WEEKS):
            drift = DRIFT[symbol][week_index]
            for session in week_sessions(week):
                if (symbol, session) == SUSPENDED:
                    continue
                open_milli = price
                price = int(round(price * (1 + drift / 10000.0)))
                if session in window:
                    rows.append({"symbol": symbol, "session": session,
                                 "open_milli": open_milli, "close_milli": price})
    data = HERE / "synthetic4.json"
    data.write_text(json.dumps({"sessions": window, "rows": rows}, indent=2), encoding="utf-8")
    digest = hashlib.sha256(data.read_bytes()).hexdigest()
    track = {"name": "synthetic-raw", "kind": "raw", "source": "synthetic",
             "snapshot_version": "v1", "available_at": "close"}
    config = {
        "schema": "phase2-multi-etf/config/v1",
        "symbols": SYMBOLS,
        "mode": "per_symbol",
        "default_direction_state": "assumed_open",
        "initial_cash": "100000",
        "portfolio_budget": "10000",
        "per_symbol_budget": "5000",
        "fee_rate": "0.0003",
        "calendar": calendar,
        "window": {"first": WINDOW[0], "last": WINDOW[1]},
        "tracks": {"signal": dict(track), "execution": dict(track)},
        "data": {"kind": "json", "path": str(data)},
        "expected": {"data_sha256": digest},
        "events": [
            {"symbol": "sh.510400", "session": "2025-01-13",
             "can_buy": False, "can_sell": False,
             "reason": "synthetic full-day halt", "basis": "synthetic",
             "open_valid_at": "session_open", "missing_bar": True, "stale_ok": True},
            {"symbol": "sh.510300", "session": "2025-01-20",
             "can_buy": False, "can_sell": False,
             "reason": "synthetic late resume (open not tradable)", "basis": "synthetic",
             "open_valid_at": "later", "missing_bar": False, "stale_ok": False},
        ],
    }
    (ROOT / "configs" / "synthetic4.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    print("wrote", data, digest)


if __name__ == "__main__":
    main()
