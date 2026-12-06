"""The opening_range_breakout signal: every boundary of its entry convention, on hand-built sessions."""

from datetime import date

import numpy as np
import pytest

from conftest import make_rth_days
from edge_or_noise.baselines import always_long, random_days
from edge_or_noise.config import Market
from edge_or_noise.data import Session, Sessions
from edge_or_noise.engine import _signal, run_rule
from edge_or_noise.rules import RuleError, normalize


def hm(t: str) -> int:
    h, m = t.split(":")
    return int(h) * 60 + int(m)


def session(moves: dict[str, float], start="09:30", end="10:30", skip=()) -> Session:
    """Flat bars at 100 (high 100.5, low 99.5) from start to end, except bars in ``moves``: a bar that
    opens at 100 and closes at the given price. Minutes in ``skip`` have no bar."""
    tod, o, h, lo, c = [], [], [], [], []
    for m in range(hm(start), hm(end)):
        t = f"{m // 60:02d}:{m % 60:02d}"
        if t in skip:
            continue
        close = moves.get(t, 100.0)
        tod.append(m)
        o.append(100.0)
        c.append(close)
        h.append(max(100.5, close))
        lo.append(min(99.5, close))
    return Session(date(2024, 3, 4), np.array(tod), np.array(o), np.array(h), np.array(lo), np.array(c))


def orb(**sig):
    base = {"type": "opening_range_breakout", "range_start": "09:30", "range_end": "09:45", "entry_until": "10:15"}
    return normalize({"signal": {**base, **sig}, "exit": {"time": "10:25", "stop": {"type": "anchor"}}})


def test_no_break_no_trade():
    assert _signal(orb(), session({})) is None


def test_a_close_above_the_range_goes_long_at_the_next_open():
    side, entry, anchor, entry_min = _signal(orb(), session({"10:00": 101.0}))
    assert (side, entry, anchor, entry_min) == (1, 100.0, 99.5, hm("10:01"))


def test_a_close_below_the_range_goes_short_with_the_anchor_at_the_high():
    side, _, anchor, entry_min = _signal(orb(), session({"10:00": 99.0}))
    assert (side, anchor, entry_min) == (-1, 100.5, hm("10:01"))


def test_a_close_exactly_at_the_edge_is_not_a_break():
    # The range high is 100.5; a bar closing at 100.5 is inside, not beyond.
    assert _signal(orb(), session({"10:00": 100.5})) is None


def test_the_range_includes_range_start_and_excludes_range_end():
    # A spike at 09:45 is the first bar after the range, so it's a break, not part of the range.
    assert _signal(orb(), session({"09:45": 101.0}))[3] == hm("09:46")
    # A spike at 09:44 is inside the range: it widens the range, and 101.0 at 10:00 is no longer beyond it.
    assert _signal(orb(), session({"09:44": 101.0, "10:00": 101.0})) is None


def test_a_break_on_the_last_allowed_bar_enters_at_entry_until():
    assert _signal(orb(), session({"10:14": 101.0}))[3] == hm("10:15")


def test_a_break_at_entry_until_is_too_late():
    assert _signal(orb(), session({"10:15": 101.0})) is None


def test_a_missing_entry_bar_skips_the_day():
    assert _signal(orb(), session({"10:00": 101.0}, skip=("10:01",))) is None


def test_a_missing_range_bar_skips_the_day():
    assert _signal(orb(), session({"10:00": 101.0}, skip=("09:30",))) is None
    assert _signal(orb(), session({"10:00": 101.0}, skip=("09:44",))) is None


def test_both_directions_take_the_first_break():
    assert _signal(orb(), session({"09:50": 99.0, "10:00": 101.0}))[0] == -1


def test_long_only_watches_only_the_upside():
    side, _, _, entry_min = _signal(orb(direction="long"), session({"09:50": 99.0, "10:00": 101.0}))
    assert (side, entry_min) == (1, hm("10:01"))
    assert _signal(orb(direction="long"), session({"09:50": 99.0})) is None


def test_short_only_watches_only_the_downside():
    assert _signal(orb(direction="short"), session({"09:50": 101.0, "10:00": 99.0}))[:2] == (-1, 100.0)


def test_no_trade_when_the_entry_opens_through_the_far_edge():
    s = session({"10:00": 101.0})
    s.open[s.tod == hm("10:01")] = 99.0  # gapped below the range low: the stop would be above the entry
    assert _signal(orb(), s) is None


# ------------------------------------------------------------------ through the engine and the baselines
@pytest.fixture(scope="module")
def sessions():
    return Sessions(make_rth_days(n_days=120, seed=3), Market())


def test_run_rule_and_baselines_use_each_trades_own_entry_minute(sessions):
    rule = normalize(
        {
            "signal": {
                "type": "opening_range_breakout",
                "range_start": "09:30",
                "range_end": "10:00",
                "entry_until": "12:00",
            },
            "exit": {"time": "15:59", "stop": {"type": "anchor"}, "target": {"type": "r_multiple", "r": 2}},
        }
    )
    start, end = date(2020, 1, 1), date(2020, 12, 31)
    trades = run_rule(rule, sessions, start, end, 0.25)
    assert len(trades) > 20
    assert trades.entry_min.between(hm("10:01"), hm("12:00")).all()
    assert trades.entry_min.nunique() > 5  # entry times really vary
    assert (trades.stop_dist > 0).all()

    al = always_long(trades, rule, sessions, 0.25)
    assert list(al.entry_min) == list(trades.entry_min)
    rd = random_days(trades, rule, sessions, start, end, 0.25, 3, 1)
    assert set(rd.entry_min) <= set(trades.entry_min)


def test_the_anchor_stop_is_the_range_opposite_edge(sessions):
    rule = normalize(
        {
            "signal": {
                "type": "opening_range_breakout",
                "range_start": "09:30",
                "range_end": "10:00",
                "entry_until": "12:00",
            },
            "exit": {"stop": {"type": "anchor"}},
        }
    )
    trades = run_rule(rule, sessions, date(2020, 1, 1), date(2020, 6, 30), 0.25)
    for t in trades.itertuples():
        s = sessions[t.day]
        rng = (s.tod >= hm("09:30")) & (s.tod < hm("10:00"))
        edge = s.low[rng].min() if t.side > 0 else s.high[rng].max()
        assert t.stop_dist == pytest.approx(abs(t.entry - edge))


# ------------------------------------------------------------------ validation
@pytest.mark.parametrize(
    ("sig", "exit_time", "msg"),
    [
        ({"range_start": "09:45", "range_end": "09:30", "entry_until": "10:00"}, "15:59", "range_start < range_end"),
        ({"range_start": "09:30", "range_end": "10:00", "entry_until": "09:59"}, "15:59", "range_end <= entry_until"),
        ({"range_start": "09:30", "range_end": "10:00", "entry_until": "11:00"}, "11:00", "after signal.entry_until"),
        ({"range_start": "9:30", "range_end": "10:00", "entry_until": "11:00"}, "15:59", "range_start must be a time"),
        ({"range_start": "09:30", "range_end": "10:00"}, "15:59", "missing \\['entry_until'\\]"),
    ],
)
def test_invalid_breakout_rules_are_rejected(sig, exit_time, msg):
    with pytest.raises(RuleError, match=msg):
        normalize({"signal": {"type": "opening_range_breakout", **sig}, "exit": {"time": exit_time}})


def test_a_breakout_takes_no_entry_time():
    with pytest.raises(RuleError, match="unexpected \\['entry_time'\\]"):
        orb(entry_time="10:00")


def test_the_example_rule_is_valid():
    from pathlib import Path

    from edge_or_noise.rules import load_rule

    rule, _ = load_rule(Path(__file__).parents[1] / "examples" / "rules" / "opening_range_breakout.toml")
    assert rule["signal"]["type"] == "opening_range_breakout"
    assert rule["exit"]["stop"] == {"type": "anchor"}
