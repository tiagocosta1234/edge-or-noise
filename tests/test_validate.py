import numpy as np
import pandas as pd

from edge_or_noise.validate import MarketSpec, quarterly_roll_window, validate

TZ = "America/New_York"


def make_bars(start="2024-01-07", days=5, seed=0) -> pd.DataFrame:
    """Synthetic CME-style week: Sunday 18:00 ET to Friday 16:59 ET, daily halt 17:00-17:59, 0.25 ticks."""
    idx = pd.date_range(f"{start} 18:00", periods=days * 24 * 60, freq="1min", tz=TZ)
    idx = idx[(idx.hour != 17) & (idx.day_of_week < 5) | ((idx.day_of_week == 6) & (idx.hour >= 18))]
    idx = idx[~((idx.day_of_week == 4) & (idx.hour >= 17))]
    rng = np.random.default_rng(seed)
    close = 15000 + np.cumsum(rng.integers(-4, 5, len(idx))) * 0.25
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) + rng.integers(0, 3, len(idx)) * 0.25
    low = np.minimum(open_, close) - rng.integers(0, 3, len(idx)) * 0.25
    return pd.DataFrame(
        {
            "ts": idx.tz_convert("UTC"),
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": rng.integers(1, 500, len(idx)).astype(float),
        }
    )


def checks(report, severity=None):
    return {f.check for f in report.findings if severity is None or f.severity == severity}


def test_clean_data_passes():
    r = validate(make_bars())
    assert r.ok
    assert not checks(r, "warn"), r.to_markdown()


def test_duplicates_are_errors():
    df = make_bars()
    df = pd.concat([df, df.iloc[[100]]]).sort_values("ts", kind="stable")
    r = validate(df)
    assert not r.ok and "duplicates" in checks(r, "error")


def test_impossible_ohlc_is_error():
    df = make_bars()
    df.loc[50, "high"] = df.loc[50, "low"] - 1
    r = validate(df)
    assert "ohlc" in checks(r, "error")


def test_nan_is_error():
    df = make_bars()
    df.loc[10, "close"] = np.nan
    assert "nan" in checks(validate(df), "error")


def test_off_grid_price_warns():
    df = make_bars()
    df.loc[200, ["high"]] = df.loc[200, "high"] + 0.05
    r = validate(df)
    assert r.ok and "tick_grid" in checks(r, "warn")


def test_missing_rth_chunk_warns():
    df = make_bars()
    local = df.ts.dt.tz_convert(TZ)
    hole = (local.dt.date == pd.Timestamp("2024-01-09").date()) & (local.dt.hour.between(10, 12))
    r = validate(df[~hole])
    assert {"gaps", "short_sessions"} <= checks(r, "warn")


def test_daily_halt_and_weekend_are_not_gaps():
    df = pd.concat([make_bars("2024-01-07"), make_bars("2024-01-14", seed=1)], ignore_index=True)
    assert "gaps" not in checks(validate(df))


def test_roll_jump_detected_against_reference():
    ref = make_bars()
    fut = ref.copy()
    roll = fut.ts >= pd.Timestamp("2024-01-10 23:00", tz="UTC")
    fut.loc[roll, ["open", "high", "low", "close"]] *= 1.01
    r = validate(fut, reference=ref)
    roll_findings = [f for f in r.findings if f.check == "rolls"]
    assert roll_findings and roll_findings[0].severity == "warn"
    assert len(roll_findings[0].examples) == 1


def test_identical_feed_agrees():
    df = make_bars()
    r = validate(df, other_feed=df.copy())
    f = next(f for f in r.findings if f.check == "agreement")
    assert f.severity == "info" and "100.0% within 1 tick" in f.message


def test_schema_error_stops_early():
    r = validate(make_bars().drop(columns=["volume"]))
    assert not r.ok and checks(r) == {"schema"}


def test_quarterly_roll_window():
    dates = pd.Series(["2024-03-14", "2024-03-25", "2024-04-14"])
    assert quarterly_roll_window(dates).tolist() == [True, False, False]


def test_spec_tick_size_respected():
    df = make_bars()
    df[["open", "high", "low", "close"]] = (df[["open", "high", "low", "close"]] * 4).round() / 4
    assert "tick_grid" in checks(validate(df, MarketSpec(tick_size=0.5)), "warn")


def test_offset_feed_warns():
    df = make_bars()
    other = df.copy()
    other["close"] += 290  # e.g. a feed still on the previous contract month
    f = next(f for f in validate(df, other_feed=other).findings if f.check == "agreement")
    assert f.severity == "warn"


def test_reference_hole_is_not_a_roll():
    df = pd.concat([make_bars("2024-01-07"), make_bars("2024-02-04", seed=1)], ignore_index=True)
    ref = df.copy()
    ref = ref[(ref.ts < pd.Timestamp("2024-01-10", tz="UTC")) | (ref.ts > pd.Timestamp("2024-02-06", tz="UTC"))]
    ref.loc[ref.ts > pd.Timestamp("2024-02-06", tz="UTC"), "close"] *= 1.05  # level shift inside the hole
    r = validate(df, reference=ref)
    assert not [f for f in r.findings if f.check == "rolls" and f.severity == "warn"]
    assert any("coverage holes" in f.message for f in r.findings if f.check == "rolls")
