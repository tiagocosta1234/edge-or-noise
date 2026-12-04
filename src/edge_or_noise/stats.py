"""Summary statistics and the pass rule."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd


def summarize(x: pd.Series) -> dict[str, Any]:
    x = pd.Series(x, dtype=float).dropna()
    n = len(x)
    if n < 2:
        return {"n": n, "mean": float(x.mean()) if n else float("nan"), "t": float("nan"), "win_pct": float("nan")}
    sd = float(x.std(ddof=1))
    return {
        "n": n,
        "mean": float(x.mean()),
        "t": float(x.mean() / (sd / np.sqrt(n))) if sd > 0 else float("nan"),
        "win_pct": float((x > 0).mean() * 100),
    }


def by_year(trades: pd.DataFrame, metric: str) -> dict[int, Any]:
    years = pd.to_datetime(pd.Series(trades["day"])).dt.year
    return {int(y): summarize(trades.loc[years.to_numpy() == y, metric]) for y in sorted(years.unique())}


def passes(summary: dict[str, Any], baselines: dict[str, Any], bar: float, margin: float) -> tuple[bool, str]:
    """Discovery passes when t >= bar and the mean beats every baseline by at least ``margin``."""
    t, mean = summary["t"], summary["mean"]
    if not np.isfinite(t) or t < bar:
        return False, f"t {t:.2f} is below the bar {bar:.2f}"
    for name, b in baselines.items():
        if not mean - b["mean"] >= margin:
            return False, f"mean {mean:+.4f} doesn't beat the {name} baseline ({b['mean']:+.4f}) by {margin}"
    return True, f"t {t:.2f} >= bar {bar:.2f} and beats all baselines"
