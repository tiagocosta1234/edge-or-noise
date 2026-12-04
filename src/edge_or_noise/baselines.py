"""Baselines: what the same trades would earn without the signal.

- ``always_long``: same days, entry and exit times, stop and target distances, but always long.
  It measures how much of a result is just the market drifting up.
- ``random_days``: each trade's side, times and distances applied on random other sessions in the
  same window. It measures whether the *signal days* matter, or whether the trade geometry
  (stop and target distances, holding time) explains the result alone.
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from .data import Sessions, _minutes
from .engine import TRADE_COLUMNS, simulate_trade


def _times(rule: dict) -> tuple[int, int]:
    return _minutes(rule["signal"]["entry_time"]), _minutes(rule["exit"]["time"])


def _dist(x) -> float | None:
    return None if x is None or (isinstance(x, float) and np.isnan(x)) else float(x)


def always_long(trades: pd.DataFrame, rule: dict, sessions: Sessions, cost: float) -> pd.DataFrame:
    em, xm = _times(rule)
    rows = []
    for t in trades.itertuples():
        r = simulate_trade(sessions[t.day], em, xm, +1, _dist(t.stop_dist), _dist(t.target_dist), cost)
        if r is not None:
            rows.append({"day": t.day, **r})
    return pd.DataFrame(rows, columns=TRADE_COLUMNS)


def random_days(trades: pd.DataFrame, rule: dict, sessions: Sessions, start: date, end: date,
                cost: float, samples: int, seed: int) -> pd.DataFrame:
    em, xm = _times(rule)
    pool = sessions.tradable(start, end)
    rng = np.random.default_rng(seed)
    rows = []
    for t in trades.itertuples():
        for k in rng.choice(len(pool), size=min(samples, len(pool)), replace=False):
            d = pool[k]
            if d == t.day:
                continue
            r = simulate_trade(sessions[d], em, xm, int(t.side), _dist(t.stop_dist), _dist(t.target_dist), cost)
            if r is not None:
                rows.append({"day": d, **r})
    return pd.DataFrame(rows, columns=TRADE_COLUMNS)
