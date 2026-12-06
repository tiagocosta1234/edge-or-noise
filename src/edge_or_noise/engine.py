"""Simulate a rule on sessions. Conventions are documented in docs/design.md."""

from __future__ import annotations

from datetime import date
from typing import Any

import numpy as np
import pandas as pd

from .data import Session, Sessions, _minutes
from .rules import CROSS_SESSION_TYPES

TRADE_COLUMNS = [
    "day",
    "side",
    "entry",
    "exit",
    "reason",
    "stop_dist",
    "target_dist",
    "pnl_pts",
    "bp",
    "R",
    "entry_min",  # minutes since midnight: fixed for most signals, found in the session for a breakout
]


def simulate_trade(
    s: Session,
    entry_min: int,
    exit_min: int,
    side: int,
    stop_dist: float | None,
    target_dist: float | None,
    cost: float,
) -> dict[str, Any] | None:
    """One trade: enter at the open of the bar starting at ``entry_min``, leave by the close of the last bar
    at or before ``exit_min``. Stop and target are checked from the entry bar onward, and the stop
    counts first when one bar hits both."""
    i0 = s.index_at(entry_min)
    i1 = s.last_index_at_or_before(exit_min)
    if i0 is None or i1 is None or i1 < i0:
        return None
    entry = float(s.open[i0])
    hi, lo = s.high[i0 : i1 + 1], s.low[i0 : i1 + 1]
    exit_px, reason = float(s.close[i1]), "time"
    first_stop = first_target = len(hi)
    if stop_dist is not None:
        stop = entry - side * stop_dist
        hit = np.flatnonzero(lo <= stop) if side > 0 else np.flatnonzero(hi >= stop)
        first_stop = hit[0] if len(hit) else len(hi)
    if target_dist is not None:
        tgt = entry + side * target_dist
        hit = np.flatnonzero(hi >= tgt) if side > 0 else np.flatnonzero(lo <= tgt)
        first_target = hit[0] if len(hit) else len(hi)
    if stop_dist is not None and first_stop < len(hi) and first_stop <= first_target:
        exit_px, reason = entry - side * stop_dist, "stop"
    elif target_dist is not None and first_target < len(hi):
        exit_px, reason = entry + side * target_dist, "target"
    pnl = side * (exit_px - entry) - cost
    return {
        "side": side,
        "entry": entry,
        "exit": exit_px,
        "reason": reason,
        "stop_dist": stop_dist,
        "target_dist": target_dist,
        "pnl_pts": pnl,
        "bp": pnl / entry * 1e4,
        "R": pnl / stop_dist if stop_dist else np.nan,
        "entry_min": entry_min,
    }


def _signal(rule: dict[str, Any], s: Session, prior_close: float | None = None) -> tuple[int, float, float, int] | None:
    """(trade side, entry price, anchor price, entry minute) or None.

    The anchor is what an ``anchor`` stop measures from. The entry minute is when the trade enters: fixed
    by ``entry_time`` for most signals, found in the session for a breakout.
    """
    sig = rule["signal"]
    if sig["type"] == "opening_range_breakout":
        return _breakout(sig, s)
    entry_min = _minutes(sig["entry_time"])
    ie = s.index_at(entry_min)
    if ie is None:
        return None
    entry = float(s.open[ie])
    if sig["type"] == "direction_since":
        ia = s.index_at(_minutes(sig["anchor_time"]))
        if ia is None:
            return None
        anchor = float(s.open[ia])
        side = int(np.sign(entry - anchor))
    else:  # direction_vs_prior_close
        isg = s.index_at(_minutes(sig["signal_time"]))
        if isg is None or prior_close is None or not np.isfinite(prior_close):
            return None
        anchor = prior_close
        move = float(s.open[isg]) - anchor
        if abs(move) < sig["min_move_pct"] / 100 * anchor:
            return None
        side = int(np.sign(move)) * (-1 if sig["fade"] else 1)
    if side == 0:
        return None
    if (sig["direction"] == "long" and side < 0) or (sig["direction"] == "short" and side > 0):
        return None
    return side, entry, anchor, entry_min


def _breakout(sig: dict[str, Any], s: Session) -> tuple[int, float, float, int] | None:
    """Opening-range breakout. The range is the high and low of the bars starting in [range_start, range_end).
    A break is a bar starting in [range_end, entry_until) that closes strictly beyond the range; the trade
    enters at the open of the next bar, which must be the very next minute. With direction "both" the first
    break either way decides the day; "long" or "short" watches only that side. One trade a day at most.
    The anchor is the range's opposite edge, so an ``anchor`` stop sits there."""
    r0, r1, until = _minutes(sig["range_start"]), _minutes(sig["range_end"]), _minutes(sig["entry_until"])
    i0, ilast = s.index_at(r0), s.index_at(r1 - 1)
    if i0 is None or ilast is None:
        return None
    hi, lo = float(s.high[i0 : ilast + 1].max()), float(s.low[i0 : ilast + 1].min())
    want_up, want_down = sig["direction"] in ("both", "long"), sig["direction"] in ("both", "short")
    for i in range(ilast + 1, len(s.tod)):
        if s.tod[i] >= until:
            return None
        side = 1 if want_up and s.close[i] > hi else -1 if want_down and s.close[i] < lo else 0
        if side == 0:
            continue
        if i + 1 >= len(s.tod) or s.tod[i + 1] != s.tod[i] + 1:
            return None  # the entry bar is missing: skip the day rather than enter late
        entry, anchor = float(s.open[i + 1]), lo if side > 0 else hi
        if side * (entry - anchor) <= 0:
            return None  # opened through the far edge: no room for the stop
        return side, entry, anchor, int(s.tod[i + 1])
    return None


def run_rule(
    rule: dict[str, Any], sessions: Sessions, start: date, end: date, cost: float, skip: set[date] | None = None
) -> pd.DataFrame:
    """All trades the rule takes on complete sessions within [start, end], except days in ``skip``."""
    cross = rule["signal"]["type"] in CROSS_SESSION_TYPES
    if cross and skip is None:
        raise ValueError(f"{rule['signal']['type']} compares prices across sessions: pass the roll days to skip")
    skip = skip or set()
    stop, target = rule["exit"]["stop"], rule["exit"]["target"]
    exit_min = _minutes(rule["exit"]["time"])
    avg_range = sessions.avg_range(stop["lookback_days"]) if stop["type"] == "range_fraction" else None
    rows = []
    for d in sessions.tradable(start, end):
        if d in skip:
            continue
        s = sessions[d]
        pc = float(sessions.prior_close.get(d, np.nan)) if cross else None
        sig = _signal(rule, s, pc)
        if sig is None:
            continue
        side, entry, anchor, entry_min = sig
        if stop["type"] == "none":
            sd = None
        elif stop["type"] == "points":
            sd = float(stop["points"])
        elif stop["type"] == "anchor":
            sd = abs(entry - anchor)
        else:  # range_fraction
            r = avg_range.get(d, np.nan) if avg_range is not None else np.nan
            if not np.isfinite(r):
                continue
            sd = stop["fraction"] * float(r)
        td = target["r"] * sd if target["type"] == "r_multiple" else None
        t = simulate_trade(s, entry_min, exit_min, side, sd, td, cost)
        if t is not None:
            rows.append({"day": d, **t})
    return pd.DataFrame(rows, columns=TRADE_COLUMNS)
