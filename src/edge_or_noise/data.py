"""Load 1-minute bars and serve trading sessions.

``load_bars(path, market, until)`` reads bars only up to the end of ``until`` (an exchange-local date).
Discovery can't see a single bar after its window, while confirmation gets everything before its
window as warm-up history for lookbacks. Only ``runner.confirm()`` asks for data past the
discovery window.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .config import Market


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def load_bars(path: str | Path, market: Market, until: date) -> pd.DataFrame:
    """Bars with exchange-local date <= ``until``. Columns: ts (UTC), open, high, low, close, volume."""
    path = Path(path)
    df = pd.read_parquet(path) if path.suffix == ".parquet" else pd.read_csv(path)
    df["ts"] = pd.to_datetime(df["ts"], utc=True)
    local_date = df["ts"].dt.tz_convert(market.timezone).dt.date
    out: pd.DataFrame = df[local_date <= until].reset_index(drop=True)
    return out


def fingerprint(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    st = p.stat()
    return {"path": p.name, "bytes": st.st_size, "mtime": int(st.st_mtime)}


def third_friday(year: int, month: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(4 - first.weekday()) % 7 + 14)


def in_expiry_week(d: date, months: tuple[int, ...] = (3, 6, 9, 12)) -> bool:
    """Monday to Friday of the week of the third Friday of a quarterly expiry month.

    Checked on NQ against a roll-free cash-index reference: all 8 contract switches it could see
    (Dec 2022 to Sep 2026) fell on the Monday, Tuesday or Wednesday of that week.
    """
    if d.month not in months:
        return False
    f = third_friday(d.year, d.month)
    return f - timedelta(days=4) <= d <= f


@dataclass
class Session:
    day: date
    tod: np.ndarray  # minutes since midnight, exchange time, bar start
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray

    def index_at(self, hhmm_min: int) -> int | None:
        i = int(np.searchsorted(self.tod, hhmm_min))
        return i if i < len(self.tod) and self.tod[i] == hhmm_min else None

    def last_index_at_or_before(self, hhmm_min: int) -> int | None:
        i = int(np.searchsorted(self.tod, hhmm_min, side="right")) - 1
        return i if i >= 0 else None


class Sessions:
    """Regular-hours sessions plus per-session facts (daily range for lookbacks, completeness)."""

    def __init__(self, bars: pd.DataFrame, market: Market):
        self.market = market
        local = bars["ts"].dt.tz_convert(market.timezone)
        tod = (local.dt.hour * 60 + local.dt.minute).to_numpy()
        s, e = _minutes(market.rth_start), _minutes(market.rth_end)
        mask = (tod >= s) & (tod < e)
        rth = bars.loc[mask, ["open", "high", "low", "close"]].copy()
        rth["tod"] = tod[mask]
        rth["day"] = local[mask].dt.date.to_numpy()
        self._sessions: dict[date, Session] = {}
        for d, g in rth.groupby("day", sort=True):
            self._sessions[d] = Session(
                d,
                g["tod"].to_numpy(),
                g["open"].to_numpy(),
                g["high"].to_numpy(),
                g["low"].to_numpy(),
                g["close"].to_numpy(),
            )
        days = list(self._sessions)
        self.days = days
        self.n_bars = pd.Series({d: len(self._sessions[d].tod) for d in days}, dtype=int)
        self.range = pd.Series({d: float(self._sessions[d].high.max() - self._sessions[d].low.min()) for d in days})
        # Close of the last regular-hours bar of the previous session (any session with RTH bars, half-days
        # included), so it is the real prior close even when that session isn't traded.
        last = pd.Series({d: float(self._sessions[d].close[-1]) for d in days}, dtype=float)
        self.prior_close = last.shift(1)

    def __getitem__(self, d: date) -> Session:
        return self._sessions[d]

    def tradable(self, start: date, end: date) -> list[date]:
        """Complete weekday sessions inside [start, end]."""
        return [
            d for d in self.days if start <= d <= end and d.weekday() < 5 and self.n_bars[d] >= self.market.min_rth_bars
        ]

    def roll_days(self, calendar: str) -> set[date]:
        """Sessions whose move from the prior close may include a contract roll, under ``calendar``."""
        if calendar == "none":
            return set()
        if calendar == "expiry_week":
            return {d for d in self.days if in_expiry_week(d)}
        raise ValueError(f"unknown roll calendar {calendar!r}")

    def avg_range(self, lookback: int) -> pd.Series:
        """Mean RTH range over the previous ``lookback`` sessions (all sessions, half-days included)."""
        return self.range.rolling(lookback).mean().shift(1)
