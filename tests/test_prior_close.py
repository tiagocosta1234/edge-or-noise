"""direction_vs_prior_close: the prior close, fades, minimum moves and the roll calendar."""

from datetime import date

import numpy as np
import pandas as pd
import pytest

from conftest import TZ, make_rth_days, write_project
from edge_or_noise.config import ConfigError, Market, load_config
from edge_or_noise.data import Sessions, in_expiry_week, third_friday
from edge_or_noise.engine import run_rule
from edge_or_noise.rules import RuleError, load_rule, normalize, rule_hash
from edge_or_noise.runner import Refused, discover, open_log

COST = 0.25


def _day(d, prices):
    """One regular-hours session from 09:30 with the given closes; each bar opens at the previous close."""
    prices = np.asarray(prices, dtype=float)
    idx = pd.date_range(f"{d} 09:30", periods=len(prices), freq="1min", tz=TZ)
    open_ = np.r_[prices[0], prices[:-1]]
    return pd.DataFrame(
        {
            "ts": idx.tz_convert("UTC"),
            "open": open_,
            "high": np.maximum(open_, prices),
            "low": np.minimum(open_, prices),
            "close": prices,
            "volume": 1.0,
        }
    )


@pytest.fixture
def sessions():
    """Wed: flat 15000. Thu: a half-day closing at 15030. Fri: opens at 15120 and drifts down to 15000."""
    fri = np.linspace(15120, 15000, 390)
    fri[0] = 15120
    bars = pd.concat(
        [_day("2025-03-12", [15000] * 390), _day("2025-03-13", [15030] * 210), _day("2025-03-14", fri)],
        ignore_index=True,
    )
    return Sessions(bars, Market())


def _gap_rule(fade=True, min_move_pct=0.3, direction="both", stop="anchor"):
    exit_ = {"time": "15:59", "stop": {"type": stop}}
    if stop == "anchor":
        exit_["target"] = {"type": "r_multiple", "r": 1}
    return normalize(
        {
            "signal": {
                "type": "direction_vs_prior_close",
                "signal_time": "09:30",
                "entry_time": "09:30",
                "fade": fade,
                "min_move_pct": min_move_pct,
                "direction": direction,
            },
            "exit": exit_,
        }
    )


def _run(rule, sessions, skip=frozenset()):
    return run_rule(rule, sessions, date(2025, 3, 1), date(2025, 3, 31), COST, set(skip))


def test_prior_close_is_the_previous_session_even_a_half_day(sessions):
    assert sessions.prior_close[date(2025, 3, 14)] == 15030  # the half-day's close, not Wednesday's
    assert np.isnan(sessions.prior_close[date(2025, 3, 12)])


def test_gap_fade_hits_the_prior_close_target(sessions):
    t = _run(_gap_rule(), sessions)
    assert list(t.day) == [date(2025, 3, 14)]  # the half-day isn't traded; Wednesday has no prior close
    (row,) = t.to_dict("records")
    assert row["side"] == -1 and row["stop_dist"] == 90 and row["reason"] == "target"
    assert row["exit"] == 15030 and row["pnl_pts"] == pytest.approx(90 - COST)


def test_following_the_gap_gets_stopped_at_the_gap_size(sessions):
    (row,) = _run(_gap_rule(fade=False), sessions).to_dict("records")
    assert row["side"] == 1 and row["reason"] == "stop" and row["pnl_pts"] == pytest.approx(-90 - COST)


def test_a_move_below_the_minimum_is_not_traded(sessions):
    assert _run(_gap_rule(min_move_pct=1.0), sessions).empty  # the gap is 0.6%


def test_direction_filters_the_side_after_fading(sessions):
    assert _run(_gap_rule(direction="long"), sessions).empty  # the fade is a short
    assert len(_run(_gap_rule(direction="short"), sessions)) == 1


def test_skipped_days_are_not_traded(sessions):
    assert _run(_gap_rule(), sessions, skip={date(2025, 3, 14)}).empty


def test_cross_session_rules_need_the_roll_days(sessions):
    with pytest.raises(ValueError, match="roll days"):
        run_rule(_gap_rule(), sessions, date(2025, 3, 1), date(2025, 3, 31), COST)


@pytest.mark.parametrize(
    ("d", "expected"),
    [
        (date(2025, 3, 14), False),  # the Friday before
        (date(2025, 3, 17), True),  # Monday of expiry week
        (date(2025, 3, 19), True),  # the Mar 2025 switch seen in the data
        (date(2025, 3, 21), True),  # expiry Friday
        (date(2025, 3, 24), False),
        (date(2022, 12, 13), True),  # the Dec 2022 switch (a Tuesday)
        (date(2025, 4, 16), False),  # not a quarterly month
    ],
)
def test_expiry_week(d, expected):
    assert in_expiry_week(d) is expected


def test_third_friday():
    assert third_friday(2026, 9) == date(2026, 9, 18)
    assert third_friday(2024, 3) == date(2024, 3, 15)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"signal_time": "10:00", "entry_time": "09:45"}, "signal_time must be at or before"),
        ({"fade": "yes"}, "fade must be true or false"),
        ({"min_move_pct": -1}, "min_move_pct must be a number >= 0"),
        ({"min_move_pct": True}, "min_move_pct must be a number >= 0"),
    ],
)
def test_rule_validation(change, message):
    sig = {"type": "direction_vs_prior_close", "signal_time": "09:30", "entry_time": "09:30", "fade": True}
    with pytest.raises(RuleError, match=message):
        normalize({"signal": {**sig, "min_move_pct": 0.3, **change}})


def test_whole_number_moves_hash_like_decimals():
    a = _gap_rule(min_move_pct=0)
    b = _gap_rule(min_move_pct=0.0)
    assert rule_hash(a) == rule_hash(b)


def test_unknown_roll_calendar_is_rejected():
    with pytest.raises(ConfigError, match="roll_calendar"):
        Market(roll_calendar="whenever")


GAP_RULE_TOML = """
[meta]
name = "gap-fade"
[signal]
type = "direction_vs_prior_close"
signal_time = "09:30"
entry_time = "09:30"
fade = true
min_move_pct = 0.0
[exit]
time = "15:59"
"""


def _project(tmp_path, roll_calendar=None):
    cfg_path, rule_path = write_project(tmp_path, make_rth_days(n_days=300))
    rule_path.write_text(GAP_RULE_TOML)
    if roll_calendar is not None:
        cfg_path.write_text(cfg_path.read_text().replace("[market]", f'[market]\nroll_calendar = "{roll_calendar}"'))
    cfg = load_config(cfg_path)
    open_log(cfg).lock(*load_rule(rule_path))
    return cfg, rule_path


def test_runner_refuses_without_a_roll_calendar(tmp_path):
    cfg, rule_path = _project(tmp_path)
    with pytest.raises(Refused, match="roll_calendar"):
        discover(rule_path, cfg)


def test_runner_records_the_roll_days_it_skipped(tmp_path):
    cfg, rule_path = _project(tmp_path, "expiry_week")
    p = discover(rule_path, cfg).entry["payload"]
    assert p["roll_calendar"] == "expiry_week"
    assert p["roll_days_skipped"][:5] == [f"2020-03-{d}" for d in range(16, 21)]
    traded = {d.isoformat() for d in discover(rule_path, cfg).trades.day}
    assert not traded & set(p["roll_days_skipped"])


def test_report_shows_skipped_roll_days(tmp_path):
    from edge_or_noise.report import build_report

    cfg, rule_path = _project(tmp_path, "expiry_week")
    discover(rule_path, cfg)
    assert "Contract-roll days skipped (expiry_week): " in build_report(cfg)
