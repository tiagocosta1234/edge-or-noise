import numpy as np
import pandas as pd
import pytest

TZ = "America/New_York"


def make_rth_days(start="2020-01-01", n_days=520, edge=0.0, seed=0) -> pd.DataFrame:
    """Synthetic regular-hours sessions (09:30-15:59 ET, 390 bars, 0.25 ticks).

    Each day draws a direction d = +/-1. The morning drifts by d; the afternoon drifts by
    ``edge * d`` ticks per bar. ``edge=0`` gives no continuation; ``edge>0`` plants one.
    """
    rng = np.random.default_rng(seed)
    days = pd.bdate_range(start, periods=n_days)
    frames, price = [], 15000.0
    for d in days:
        idx = pd.date_range(f"{d.date()} 09:30", periods=390, freq="1min", tz=TZ)
        direction = rng.choice([-1, 1])
        drift = np.where(np.arange(390) < 150, direction * 0.6, direction * edge)
        steps = np.round(drift + rng.normal(0, 3, 390)) * 0.25
        close = price + np.cumsum(steps)
        open_ = np.r_[price, close[:-1]]
        high = np.maximum(open_, close) + rng.integers(0, 3, 390) * 0.25
        low = np.minimum(open_, close) - rng.integers(0, 3, 390) * 0.25
        frames.append(
            pd.DataFrame(
                {"ts": idx.tz_convert("UTC"), "open": open_, "high": high, "low": low, "close": close, "volume": 100.0}
            )
        )
        price = float(close[-1])
    return pd.concat(frames, ignore_index=True)


def write_project(
    tmp_path, bars: pd.DataFrame, discovery=("2020-01-01", "2020-12-31"), confirmation=("2021-01-01", "2021-12-31")
):
    bars.to_parquet(tmp_path / "bars.parquet")
    (tmp_path / "edge.toml").write_text(
        f"""
[data]
path = "bars.parquet"
[market]
cost_points = 0.25
[split]
discovery = ["{discovery[0]}", "{discovery[1]}"]
confirmation = ["{confirmation[0]}", "{confirmation[1]}"]
[stats]
random_day_samples = 5
""",
        encoding="utf-8",
    )
    (tmp_path / "rule.toml").write_text(
        """
[meta]
name = "test-continuation"
[signal]
type = "direction_since"
anchor_time = "09:30"
entry_time = "12:00"
[exit]
time = "15:59"
""",
        encoding="utf-8",
    )
    return tmp_path / "edge.toml", tmp_path / "rule.toml"


@pytest.fixture
def rth_days():
    return make_rth_days
