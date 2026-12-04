"""Reproduce the original hand-run H3 + S2 study on real NQ data.

Skipped unless a local, gitignored edge.toml points at real data (market data is licensed and isn't
in this repo). The expected numbers come from the original hand-written research script, which
this engine matches trade for trade (1,676 trades, identical days and sides).
"""

from pathlib import Path

import numpy as np
import pytest

from edge_or_noise.config import load_config
from edge_or_noise.data import Sessions, load_bars
from edge_or_noise.engine import run_rule
from edge_or_noise.rules import load_rule

ROOT = Path(__file__).parents[1]
CFG = ROOT / "edge.toml"


@pytest.fixture(scope="module")
def trades():
    if not CFG.exists():
        pytest.skip("no local edge.toml with real data")
    cfg = load_config(CFG)
    if not cfg.data_path.exists():
        pytest.skip("real data file not found")
    rule, _ = load_rule(ROOT / "examples" / "rules" / "midday_continuation.toml")
    sessions = Sessions(load_bars(cfg.data_path, cfg.market, until=cfg.split.confirmation[1]), cfg.market)
    t = run_rule(rule, sessions, cfg.split.discovery[0], cfg.split.confirmation[1], cfg.market.cost_points)
    t["year"] = [d.year for d in t.day]
    return t


def _t(x):
    return x.mean() / (x.std(ddof=1) / np.sqrt(len(x)))


def test_h3_discovery_matches_hand_run(trades):
    d = trades[trades.year <= 2023]
    assert len(d) == 1021
    assert d.R.mean() == pytest.approx(0.0575, abs=5e-4)
    assert _t(d.R) == pytest.approx(1.35, abs=0.01)
    assert d.bp.mean() == pytest.approx(2.59, abs=0.01)


def test_h3_confirmation_period_matches_hand_run(trades):
    c = trades[trades.year >= 2024]
    assert len(c) == 655
    assert c.R.mean() == pytest.approx(0.0654, abs=5e-4)
    assert c.bp.mean() == pytest.approx(2.69, abs=0.01)
