"""The only entry points that touch market data: ``discover()`` and ``confirm()``.

- ``discover`` refuses rules that aren't locked, and loads bars only up to the end of the discovery window.
- ``confirm`` refuses unless discovery passes under the *current* bar, and runs at most once per rule.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

from . import __version__
from .baselines import always_long, random_days
from .config import Config, config_hash
from .data import Sessions, fingerprint, load_bars
from .engine import run_rule
from .rules import CROSS_SESSION_TYPES, has_stop, load_rule
from .stats import by_year, passes, summarize
from .trials import LogError, TrialLog
from .validate import MarketSpec, validate


class Refused(RuntimeError):
    """The runner refused to run (unlocked rule, failed discovery, already confirmed, bad data)."""


@dataclass
class RunResult:
    kind: str
    rule_hash: str
    trades: pd.DataFrame
    entry: dict[str, Any]


def open_log(cfg: Config) -> TrialLog:
    """The trial log, verified and pinned to this config (refuses if edge.toml's settings changed)."""
    log = TrialLog(cfg.trial_log)
    try:
        log.verify()
        log.pin_config(config_hash(cfg))
    except LogError as e:
        raise Refused(str(e)) from e
    return log


def engine_version() -> str:
    try:
        here = Path(__file__).resolve().parent
        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=here, capture_output=True, text=True, check=True
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--", "."], cwd=here, capture_output=True, text=True
        ).stdout.strip()
        return f"{sha[:12]}{'-dirty' if dirty else ''}"
    except Exception:
        return f"v{__version__}"


def metric_for(rule: dict[str, Any]) -> str:
    """The primary metric is chosen by the engine, not the rule author: R with a stop, else basis points."""
    return "R" if has_stop(rule) else "bp"


def _run(
    kind: str, rule: dict[str, Any], h: str, cfg: Config, until: date, window: tuple[date, date]
) -> tuple[pd.DataFrame, dict[str, Any]]:
    bars = load_bars(cfg.data_path, cfg.market, until=until)
    report = validate(
        bars,
        MarketSpec(
            tick_size=cfg.market.tick_size,
            timezone=cfg.market.timezone,
            rth_start=cfg.market.rth_start,
            rth_end=cfg.market.rth_end,
        ),
    )
    if not report.ok:
        raise Refused("data failed validation:\n" + report.to_markdown())
    sessions = Sessions(bars, cfg.market)
    cost = cfg.market.cost_points
    skip: set[date] | None = None
    if rule["signal"]["type"] in CROSS_SESSION_TYPES:
        skip = sessions.roll_days(cfg.market.roll_calendar)
    trades = run_rule(rule, sessions, window[0], window[1], cost, skip)
    m = metric_for(rule)
    bl = {
        "always_long": summarize(always_long(trades, rule, sessions, cost)[m]),
        "random_days": summarize(
            random_days(
                trades, rule, sessions, window[0], window[1], cost, cfg.stats.random_day_samples, cfg.stats.seed
            )[m]
        ),
    }
    payload = {
        "window": [window[0].isoformat(), window[1].isoformat()],
        "metric": m,
        "summary": summarize(trades[m]),
        "gross_summary": summarize(
            trades[m] + (cost / trades["stop_dist"] if m == "R" else cost / trades["entry"] * 1e4)
        ),
        "by_year": by_year(trades, m) if len(trades) else {},
        "baselines": bl,
        "cost_points": cost,
        "engine": engine_version(),
        "data": fingerprint(cfg.data_path),
        "data_warnings": sorted({f.check for f in report.by_severity("warn")}),
    }
    if skip is not None:
        skipped = sorted(d for d in sessions.tradable(window[0], window[1]) if d in skip)
        payload["roll_calendar"] = cfg.market.roll_calendar
        payload["roll_days_skipped"] = [d.isoformat() for d in skipped]
    cfg.results_dir.mkdir(parents=True, exist_ok=True)
    trades.to_csv(cfg.results_dir / f"{h[:12]}_{kind}.csv", index=False)
    return trades, payload


def _check_rolls(rule: dict[str, Any], cfg: Config) -> None:
    if rule["signal"]["type"] in CROSS_SESSION_TYPES and cfg.market.roll_calendar == "":
        raise Refused(
            f"{rule['signal']['type']} compares prices across sessions, so a contract roll in the data would look "
            'like a real move. Set market.roll_calendar in edge.toml ("expiry_week", or "none" for adjusted data).'
        )


def discover(rule_path: str | Path, cfg: Config) -> RunResult:
    rule, h = load_rule(rule_path)
    _check_rolls(rule, cfg)
    log = open_log(cfg)
    if not log.is_locked(h):
        raise Refused(f"rule {h[:12]} is not locked. Lock it first (python -m edge_or_noise lock {rule_path})")
    d0, d1 = cfg.split.discovery
    trades, payload = _run("discovery", rule, h, cfg, until=d1, window=(d0, d1))
    entry = log.append("discovery", h, payload)
    return RunResult("discovery", h, trades, entry)


def current_bar(log: TrialLog, cfg: Config) -> float:
    """The pass bar: Bonferroni over the trials in this log plus ``stats.prior_trials``."""
    return log.bar(cfg.stats.alpha, cfg.stats.prior_trials)


def discovery_verdict(log: TrialLog, h: str, cfg: Config) -> tuple[bool, str]:
    runs = log.of_kind("discovery", h)
    if not runs:
        return False, "no discovery run"
    p = runs[-1]["payload"]
    return passes(p["summary"], p["baselines"], current_bar(log, cfg), cfg.stats.baseline_margin)


def confirm(rule_path: str | Path, cfg: Config) -> RunResult:
    rule, h = load_rule(rule_path)
    _check_rolls(rule, cfg)
    log = open_log(cfg)
    if not log.is_locked(h):
        raise Refused(f"rule {h[:12]} is not locked")
    ok, why = discovery_verdict(log, h, cfg)
    if not ok:
        raise Refused(f"confirmation refused: discovery doesn't pass under the current bar ({why})")
    if log.of_kind("confirmation", h):
        raise Refused("confirmation refused: this rule has already been confirmed (one run per rule, ever)")
    last = log.of_kind("discovery", h)[-1]["payload"]
    if last["engine"] != engine_version():
        raise Refused(
            f"confirmation refused: discovery ran on engine {last['engine']}, current engine is "
            f"{engine_version()}. Rerun discovery on the current engine first."
        )
    if last["data"]["bytes"] != fingerprint(cfg.data_path)["bytes"]:
        raise Refused("confirmation refused: the data file changed since discovery. Rerun discovery first.")
    c0, c1 = cfg.split.confirmation
    trades, payload = _run("confirmation", rule, h, cfg, until=c1, window=(c0, c1))
    entry = log.append("confirmation", h, payload)
    return RunResult("confirmation", h, trades, entry)
