"""Validate 1-minute OHLCV bars before any research touches them.

Garbage data gives confident-looking garbage results, so every dataset goes through
these checks first. Each check returns a Finding with a severity:

- ``error``: the data is wrong (duplicates, impossible OHLC, NaNs). Fix before use.
- ``warn``: usable, but it can bias some kinds of test (gaps, roll jumps, off-grid prices).
- ``info``: facts worth knowing (coverage, largest moves to sanity-check against the news).

Usage::

    python -m edge_or_noise.validate bars.parquet --tick 0.25
    python -m edge_or_noise.validate bars.parquet --tick 0.25 --reference cash_index.parquet

Input format (see docs/design.md): columns ts, open, high, low, close, volume;
``ts`` in UTC, one row per 1-minute bar, labelled at the bar's start.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

PRICE_COLS = ["open", "high", "low", "close"]
REQUIRED_COLS = ["ts", *PRICE_COLS, "volume"]
SEVERITY_ORDER = {"error": 0, "warn": 1, "info": 2}


@dataclass
class Finding:
    check: str
    severity: str  # "error" | "warn" | "info"
    message: str
    examples: list[str] = field(default_factory=list)


@dataclass
class ValidationReport:
    findings: list[Finding]

    @property
    def ok(self) -> bool:
        """True when there are no errors (warnings are allowed)."""
        return not any(f.severity == "error" for f in self.findings)

    def by_severity(self, severity: str) -> list[Finding]:
        return [f for f in self.findings if f.severity == severity]

    def to_markdown(self) -> str:
        lines = ["# Data validation report", "", f"**Verdict:** {'OK' if self.ok else 'ERRORS FOUND'}", ""]
        for f in sorted(self.findings, key=lambda f: SEVERITY_ORDER[f.severity]):
            lines.append(f"- **{f.severity.upper()}**, `{f.check}`: {f.message}")
            lines.extend(f"    - {e}" for e in f.examples)
        return "\n".join(lines) + "\n"


@dataclass
class MarketSpec:
    tick_size: float = 0.25
    timezone: str = "America/New_York"
    rth_start: str = "09:30"
    rth_end: str = "16:00"  # exclusive
    # gaps longer than this (minutes) are reported, unless the market reopens after its daily halt or the weekend
    max_gap_minutes: int = 90
    # the daily halt starts at this exchange-local hour; trading resumes an hour later (CME equity index: 17:00 ET)
    halt_hour: int = 17
    roll_months: tuple[int, ...] = (3, 6, 9, 12)


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def load_bars(path: str | Path) -> pd.DataFrame:
    path = Path(path)
    df = pd.read_parquet(path) if path.suffix == ".parquet" else pd.read_csv(path)
    df["ts"] = pd.to_datetime(df["ts"], utc=True)
    return df


# ---------------------------------------------------------------- individual checks


def check_schema(df: pd.DataFrame) -> list[Finding]:
    missing = [c for c in REQUIRED_COLS if c not in df.columns]
    if missing:
        return [Finding("schema", "error", f"missing columns: {missing}")]
    if not isinstance(df["ts"].dtype, pd.DatetimeTZDtype):
        return [Finding("schema", "error", "`ts` must be a timezone-aware (UTC) timestamp")]
    return [Finding("schema", "info", f"{len(df):,} bars, {df.ts.min()} -> {df.ts.max()}")]


def check_integrity(df: pd.DataFrame) -> list[Finding]:
    out = []
    nan = int(df[REQUIRED_COLS].isna().sum().sum())
    if nan:
        out.append(Finding("nan", "error", f"{nan} missing values"))
    dup = df.ts.duplicated()
    if dup.any():
        out.append(
            Finding(
                "duplicates", "error", f"{int(dup.sum())} duplicate timestamps", [str(t) for t in df.ts[dup].head(5)]
            )
        )
    if not df.ts.is_monotonic_increasing:
        out.append(Finding("order", "error", "timestamps are not sorted"))
    bad = (
        (df.high < df[["open", "close"]].max(axis=1))
        | (df.low > df[["open", "close"]].min(axis=1))
        | (df.high < df.low)
    )
    if bad.any():
        out.append(
            Finding(
                "ohlc",
                "error",
                f"{int(bad.sum())} bars where high/low don't contain open/close",
                [str(t) for t in df.ts[bad].head(5)],
            )
        )
    nonpos = (df[PRICE_COLS] <= 0).any(axis=1)
    if nonpos.any():
        out.append(Finding("prices", "error", f"{int(nonpos.sum())} bars with zero or negative prices"))
    if (df.volume < 0).any():
        out.append(Finding("volume", "error", f"{int((df.volume < 0).sum())} bars with negative volume"))
    odd = df.ts.dt.second.ne(0) | df.ts.dt.microsecond.ne(0)
    if odd.any():
        out.append(Finding("minute_grid", "error", f"{int(odd.sum())} timestamps not on a whole minute"))
    return out


def check_tick_grid(df: pd.DataFrame, spec: MarketSpec) -> list[Finding]:
    ticks = df[PRICE_COLS] / spec.tick_size
    off = ((ticks - ticks.round()).abs() > 1e-6).any(axis=1)
    if not off.any():
        return []
    months = df.ts[off].dt.strftime("%Y-%m").value_counts().sort_index()
    return [
        Finding(
            "tick_grid",
            "warn",
            f"{int(off.sum())} bars with prices off the {spec.tick_size} tick grid (bad prints)",
            [f"{m}: {n} bars" for m, n in months.items()][:12],
        )
    ]


def check_coverage(df: pd.DataFrame, spec: MarketSpec) -> list[Finding]:
    local = df.ts.dt.tz_convert(spec.timezone)
    tod = local.dt.hour * 60 + local.dt.minute
    s, e = _minutes(spec.rth_start), _minutes(spec.rth_end)
    in_rth = (tod >= s) & (tod < e)
    per = local[in_rth].dt.date.value_counts().sort_index()
    if per.empty:
        return [Finding("coverage", "error", "no bars inside regular trading hours")]
    full = e - s
    weekdays = pd.bdate_range(per.index.min(), per.index.max()).date
    no_rth = sorted(set(weekdays) - set(per.index))
    short = per[per < full * 0.97]
    out = [
        Finding(
            "coverage",
            "info",
            f"{len(per)} RTH sessions; median {per.median():.0f}/{full} bars; "
            f"{len(no_rth)} weekdays with no RTH bars (holidays or missing data)",
            [str(d) for d in no_rth[:15]],
        )
    ]
    if len(short):
        out.append(
            Finding(
                "short_sessions",
                "warn",
                f"{len(short)} sessions with <97% of RTH bars (half-days, outages or missing data). "
                "Require complete sessions in tests that need the full day.",
                [f"{d}: {n} bars" for d, n in short.items()][:15],
            )
        )
    return out


def check_gaps(df: pd.DataFrame, spec: MarketSpec) -> list[Finding]:
    local = df.ts.dt.tz_convert(spec.timezone)
    gap = df.ts.diff().dt.total_seconds() / 60
    prev = local.shift(1)
    # expected: the daily reopen one hour after the halt (first trade within 15 min) and the weekend
    reopen = (local.dt.hour == spec.halt_hour + 1) & (local.dt.minute < 15)
    expected = reopen | (prev.dt.day_of_week == 4)
    big = (gap > spec.max_gap_minutes) & ~expected
    if not big.any():
        return []
    ex = [f"{prev[i]} -> {local[i]} ({gap[i]:.0f} min)" for i in gap[big].nlargest(15).index]
    return [
        Finding(
            "gaps",
            "warn",
            f"{int(big.sum())} unexpected gaps > {spec.max_gap_minutes} min outside the daily halt and the weekend",
            ex,
        )
    ]


def check_jumps(df: pd.DataFrame, spec: MarketSpec, n: int = 10) -> list[Finding]:
    r = df.close.pct_change()
    local = df.ts.dt.tz_convert(spec.timezone)
    top = r.abs().nlargest(n).index
    return [
        Finding(
            "largest_moves",
            "info",
            "largest 1-minute moves. Check them against the news: real data has real events",
            [f"{local[i]}  {100 * r[i]:+.2f}%  ({df.close[i - 1] if i > 0 else '?'} -> {df.close[i]})" for i in top],
        )
    ]


def check_rolls(
    df: pd.DataFrame, reference: pd.DataFrame, spec: MarketSpec, threshold_pct: float = 0.5, max_hole_days: int = 10
) -> list[Finding]:
    """Find contract-roll jumps in a continuous futures series by comparing it with a reference.

    The reference is a series with no rolls (e.g. the cash index). The ratio futures/reference
    only drifts slowly, except when the continuous series switches contract. Then it jumps by
    roughly the calendar spread.
    """
    a = df.set_index("ts").close.rename("fut")
    b = reference.set_index("ts").close.rename("ref")
    both = pd.concat([a, b], axis=1, join="inner").dropna()
    if both.empty:
        return [Finding("rolls", "warn", "reference doesn't overlap the data; roll check skipped")]
    # daily MEDIAN ratio: robust to the two feeds ending the day at slightly different times
    ratio = (both.fut / both.ref).resample("1D").median().dropna()
    days_apart = ratio.index.to_series().diff().dt.days
    jr = ratio.pct_change() * 100
    jr = jr[days_apart <= max_hole_days]  # never compare across a long hole in the reference
    jumps = jr[jr.abs() > threshold_pct]
    holes = days_apart[days_apart > max_hole_days]
    out = []
    if len(holes):
        out.append(
            Finding(
                "rolls",
                "info",
                f"reference has {len(holes)} coverage holes > {max_hole_days} days; "
                "rolls inside them can't be detected",
                [f"{(d - pd.Timedelta(days=int(n))).date()} -> {d.date()}" for d, n in holes.items()][:10],
            )
        )
    if jumps.empty:
        return [*out, Finding("rolls", "info", "no roll jumps found where the reference has data")]
    return [
        *out,
        Finding(
            "rolls",
            "warn",
            f"{len(jumps)} days where the price jumps vs the reference by more than {threshold_pct}% "
            "(contract rolls in an unadjusted series). Ideas that compare one day's close with the "
            "next day's open must skip these days or use a roll-adjusted series.",
            [f"{d.date()}: {v:+.2f}%" for d, v in jumps.items()][:20],
        ),
    ]


def check_agreement(df: pd.DataFrame, other: pd.DataFrame, tick_size: float) -> list[Finding]:
    """Compare closes with an independent feed of the same contract month (e.g. your broker's data).

    Two honest feeds rarely match every 1-minute close exactly: the last trade of a minute
    differs between feeds, and between related contracts (NQ vs MNQ) by a tick or two. What
    matters is that there is no systematic offset and almost every bar is within a few ticks.
    """
    m = df[["ts", "close"]].merge(other[["ts", "close"]], on="ts", suffixes=("", "_other"))
    if m.empty:
        return [Finding("agreement", "warn", "no overlapping timestamps with the other feed")]
    diff = m.close - m.close_other
    bias_ticks = diff.mean() / tick_size
    within1 = (diff.abs() <= tick_size + 1e-9).mean() * 100
    within4 = (diff.abs() <= 4 * tick_size + 1e-9).mean() * 100
    ok = abs(bias_ticks) <= 2 and within4 >= 90
    msg = (
        f"{len(m):,} overlapping bars; mean offset {bias_ticks:+.2f} ticks; "
        f"{within1:.1f}% within 1 tick, {within4:.1f}% within 4 ticks"
    )
    if not ok:
        msg += (
            ". A steady offset usually means the feeds are on different contract months; "
            "otherwise one feed has bad data"
        )
    return [Finding("agreement", "info" if ok else "warn", msg)]


def quarterly_roll_window(
    dates: pd.Series, months: tuple[int, ...] = (3, 6, 9, 12), first_day: int = 8, last_day: int = 21
) -> pd.Series:
    """Rough mask of days near quarterly equity-index futures rolls, for when no reference series exists."""
    d = pd.to_datetime(dates)
    return d.dt.month.isin(months) & d.dt.day.between(first_day, last_day)


# ---------------------------------------------------------------- entry points


def validate(
    df: pd.DataFrame,
    spec: MarketSpec | None = None,
    reference: pd.DataFrame | None = None,
    other_feed: pd.DataFrame | None = None,
) -> ValidationReport:
    spec = spec or MarketSpec()
    findings = check_schema(df)
    if any(f.severity == "error" for f in findings):
        return ValidationReport(findings)
    df = df.reset_index(drop=True)
    findings += check_integrity(df)
    findings += check_tick_grid(df, spec)
    findings += check_coverage(df, spec)
    findings += check_gaps(df, spec)
    findings += check_jumps(df, spec)
    if reference is not None:
        findings += check_rolls(df, reference, spec)
    if other_feed is not None:
        findings += check_agreement(df, other_feed, spec.tick_size)
    return ValidationReport(findings)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Validate 1-minute OHLCV bars.")
    p.add_argument("path")
    p.add_argument("--tick", type=float, default=0.25, help="tick size (default 0.25)")
    p.add_argument("--tz", default="America/New_York", help="exchange timezone")
    p.add_argument("--rth", default="09:30-16:00", help="regular hours, e.g. 09:30-16:00")
    p.add_argument("--reference", help="roll-free reference series (e.g. cash index) for roll detection")
    p.add_argument("--other-feed", help="independent feed of the same contract to cross-check against")
    p.add_argument("--out", help="write the markdown report here")
    a = p.parse_args(argv)
    start, end = a.rth.split("-")
    spec = MarketSpec(tick_size=a.tick, timezone=a.tz, rth_start=start, rth_end=end)
    report = validate(
        load_bars(a.path),
        spec,
        reference=load_bars(a.reference) if a.reference else None,
        other_feed=load_bars(a.other_feed) if a.other_feed else None,
    )
    md = report.to_markdown()
    if a.out:
        Path(a.out).write_text(md, encoding="utf-8")
    sys.stdout.write(md)
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
