"""Reproduce the hand-run H1 (gap fade) and H2 (afternoon momentum) studies on real NQ data.

Skipped unless a local, gitignored edge.toml points at real data. The day-by-day comparison also needs
the hand-run trade list, kept locally (it's derived from licensed data, so it isn't in this repo).

The engine defines the prior close as the previous session's last regular-hours close, half-days included.
The hand-run script used the previous *traded* day's 15:59 close, and skipped days missing any of five
bars. Every day where the two differ must be explained by one of those, and nothing else.
"""

import hashlib
from pathlib import Path

import pandas as pd
import pytest

from edge_or_noise.config import load_config
from edge_or_noise.data import Sessions, load_bars
from edge_or_noise.engine import run_rule
from edge_or_noise.rules import load_rule

ROOT = Path(__file__).parents[1]
CFG = ROOT / "edge.toml"
HAND = ROOT / "archive" / "handrun_2026-12-04" / "ideas_trades.csv"
RULES = {"H1": "gap_fade.toml", "H2": "afternoon_momentum.toml"}
HAND_COLUMN = {"H1": "H1_pts", "H2": "H2"}

# Engine output on the full file (Oct 2019 - Sep 2026): trades, total net points, sha256 of sorted (day, side).
PINNED = {
    ("H1", "none"): (1046, 2849.25, "3013de0555354295"),
    ("H1", "expiry_week"): (956, 2075.0, "111b8e75a0785229"),
    ("H2", "none"): (1697, -3534.0, "061d468ac1fa6c73"),
    ("H2", "expiry_week"): (1563, -3988.0, "1052430cbacef6ed"),
}


@pytest.fixture(scope="module")
def data():
    if not CFG.exists():
        pytest.skip("no local edge.toml with real data")
    cfg = load_config(CFG)
    if not cfg.data_path.exists():
        pytest.skip("real data file not found")
    sessions = Sessions(load_bars(cfg.data_path, cfg.market, until=cfg.split.confirmation[1]), cfg.market)
    return cfg, sessions


def _trades(data, idea, calendar):
    cfg, ss = data
    rule, _ = load_rule(ROOT / "examples" / "rules" / RULES[idea])
    return run_rule(rule, ss, min(ss.days), max(ss.days), cfg.market.cost_points, ss.roll_days(calendar))


@pytest.mark.parametrize(("idea", "calendar"), list(PINNED))
def test_pinned_results(data, idea, calendar):
    t = _trades(data, idea, calendar)
    key = ";".join(f"{d.isoformat()}:{s}" for d, s in sorted(zip(t.day, t.side, strict=True)))
    n, total, sha = PINNED[(idea, calendar)]
    assert len(t) == n
    assert t.pnl_pts.sum() == pytest.approx(total)
    assert hashlib.sha256(key.encode()).hexdigest()[:16] == sha


@pytest.mark.parametrize("idea", ["H1", "H2"])
def test_every_difference_from_the_hand_run_is_explained(data, idea):
    if not HAND.exists():
        pytest.skip("hand-run trade list not found locally")
    _, ss = data
    days = ss.days
    tradable = set(ss.tradable(min(days), max(days)))

    def has(d, minute):
        return ss[d].index_at(minute) is not None

    explained = {days[i] for i in range(1, len(days)) if days[i - 1] not in tradable or not has(days[i - 1], 959)}
    explained |= {d for d in tradable if not all(has(d, m) for m in (570, 600, 720, 930, 959))}

    engine = _trades(data, idea, "none").set_index("day").pnl_pts
    hand = pd.read_csv(HAND, parse_dates=["date"])
    hand = hand.set_index(hand.date.dt.date)[HAND_COLUMN[idea]].dropna()
    differ = {
        d
        for d in set(engine.index) | set(hand.index)
        if not (d in engine.index and d in hand.index and abs(engine[d] - hand[d]) < 1e-6)
    }
    assert differ - explained == set()
    assert len(differ) < 0.06 * len(hand)
