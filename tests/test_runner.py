import json
from datetime import date

import numpy as np
import pandas as pd
import pytest

from conftest import make_rth_days, write_project
from edge_or_noise import runner
from edge_or_noise.config import load_config
from edge_or_noise.data import Session, load_bars
from edge_or_noise.engine import simulate_trade
from edge_or_noise.report import build_report
from edge_or_noise.rules import RuleError, load_rule, normalize, rule_hash
from edge_or_noise.runner import Refused, confirm, discover, open_log
from edge_or_noise.trials import LogError, TrialLog

BASE = {"signal": {"type": "direction_since", "anchor_time": "09:30", "entry_time": "12:00"}}


# ---------------------------------------------------------------- rules
def test_defaults_filled_and_hash_stable():
    a = normalize(BASE)
    assert a["exit"]["time"] == "15:59" and a["signal"]["direction"] == "both"
    assert rule_hash(a) == rule_hash(normalize(json.loads(json.dumps(BASE))))


def test_explicit_default_hashes_same_as_omitted():
    explicit = {**BASE, "exit": {"time": "15:59", "stop": {"type": "none"}}}
    assert rule_hash(normalize(explicit)) == rule_hash(normalize(BASE))


def test_any_change_changes_hash():
    changed = {"signal": {**BASE["signal"], "entry_time": "12:01"}}
    assert rule_hash(normalize(changed)) != rule_hash(normalize(BASE))


@pytest.mark.parametrize(
    "bad",
    [
        {**BASE, "split": {"discovery": ["2019-01-01", "2026-01-01"]}},
        {**BASE, "exit": {"target": {"type": "r_multiple", "r": 2}}},
        {"signal": {**BASE["signal"], "entry_time": "9:30"}},
        {"signal": {**BASE["signal"], "anchor_time": "13:00"}},
        {"signal": {**BASE["signal"], "type": "magic"}},
        {**BASE, "exit": {"stop": {"type": "points"}}},
        {**BASE, "exit": {"stopp": {"type": "points", "points": 10}}},
        {**BASE, "meta": {"nmae": "typo"}},
    ],
)
def test_invalid_rules_rejected(bad):
    with pytest.raises(RuleError):
        normalize(bad)


# ---------------------------------------------------------------- trial log
def test_log_chain_detects_edits(tmp_path):
    log = TrialLog(tmp_path / "t.jsonl")
    r = normalize(BASE)
    log.lock(r, rule_hash(r))
    log.append("discovery", rule_hash(r), {"x": 1})
    log.verify()
    lines = (tmp_path / "t.jsonl").read_text().splitlines()
    lines[1] = lines[1].replace('"x": 1', '"x": 2')
    (tmp_path / "t.jsonl").write_text("\n".join(lines) + "\n")
    with pytest.raises(LogError):
        log.verify()


def test_log_detects_deleted_entry(tmp_path):
    log = TrialLog(tmp_path / "t.jsonl")
    for t in ["10:00", "11:00", "12:00"]:
        r = normalize({"signal": {**BASE["signal"], "entry_time": t}})
        log.lock(r, rule_hash(r))
    lines = (tmp_path / "t.jsonl").read_text().splitlines()
    (tmp_path / "t.jsonl").write_text("\n".join([lines[0], lines[2]]) + "\n")
    with pytest.raises(LogError):
        log.verify()


def test_bar_rises_with_trials(tmp_path):
    log = TrialLog(tmp_path / "t.jsonl")
    assert log.bar(0.05) == pytest.approx(1.96, abs=0.01)
    for t in ["10:00", "11:00", "12:00"]:
        r = normalize({"signal": {**BASE["signal"], "entry_time": t}})
        log.lock(r, rule_hash(r))
        log.lock(r, rule_hash(r))  # locking twice doesn't add a trial
    assert log.n_trials() == 3
    assert log.bar(0.05) == pytest.approx(2.39, abs=0.01)


# ---------------------------------------------------------------- engine
def _session(o, h, lo, c, start=720):
    n = len(o)
    return Session(date(2024, 1, 2), np.arange(start, start + n), *map(np.array, (o, h, lo, c)))


def test_trade_stop_counts_first_when_bar_hits_both():
    s = _session([100, 100], [100, 120], [100, 80], [100, 100])
    t = simulate_trade(s, 720, 721, +1, stop_dist=10, target_dist=10, cost=0)
    assert t["reason"] == "stop" and t["pnl_pts"] == -10 and t["R"] == -1


def test_trade_target_and_cost():
    s = _session([100, 101, 104], [101, 106, 105], [99, 100, 103], [101, 104, 104])
    t = simulate_trade(s, 720, 722, +1, stop_dist=5, target_dist=5, cost=1)
    assert t["reason"] == "target" and t["pnl_pts"] == 4 and t["R"] == pytest.approx(0.8)


def test_trade_time_exit_short():
    s = _session([100, 99, 98], [100, 99, 98], [99, 98, 97], [99, 98, 97])
    t = simulate_trade(s, 720, 722, -1, stop_dist=None, target_dist=None, cost=0)
    assert t["reason"] == "time" and t["pnl_pts"] == 3 and np.isnan(t["R"])


def test_stop_checked_on_entry_bar():
    s = _session([100, 100], [100, 100], [90, 100], [95, 100])
    assert simulate_trade(s, 720, 721, +1, 5, None, 0)["reason"] == "stop"


# ---------------------------------------------------------------- runner
def test_discovery_never_sees_bars_after_its_window(tmp_path):
    cfg_path, _ = write_project(tmp_path, make_rth_days(n_days=300))
    cfg = load_config(cfg_path)
    bars = load_bars(cfg.data_path, cfg.market, until=cfg.split.discovery[1])
    assert bars.ts.dt.tz_convert("America/New_York").dt.date.max() <= cfg.split.discovery[1]


def test_unlocked_rule_refused(tmp_path):
    cfg_path, rule_path = write_project(tmp_path, make_rth_days(n_days=300))
    with pytest.raises(Refused, match="not locked"):
        discover(rule_path, load_config(cfg_path))


def test_no_edge_fails_and_confirmation_refused(tmp_path):
    cfg_path, rule_path = write_project(tmp_path, make_rth_days(n_days=520, edge=0.0, seed=3))
    cfg = load_config(cfg_path)
    rule, h = load_rule(rule_path)
    open_log(cfg).lock(rule, h)
    res = discover(rule_path, cfg)
    assert res.entry["payload"]["metric"] == "bp"
    with pytest.raises(Refused, match="doesn't pass"):
        confirm(rule_path, cfg)
    assert TrialLog(cfg.trial_log).confirmations_served() == 0


def test_planted_edge_passes_and_confirms_once(tmp_path):
    cfg_path, rule_path = write_project(tmp_path, make_rth_days(n_days=520, edge=0.6, seed=1))
    cfg = load_config(cfg_path)
    rule, h = load_rule(rule_path)
    open_log(cfg).lock(rule, h)
    d = discover(rule_path, cfg)
    assert d.entry["payload"]["summary"]["t"] > 5
    c = confirm(rule_path, cfg)
    assert c.entry["payload"]["summary"]["mean"] > 0
    assert all(pd.Timestamp(x).year == 2021 for x in c.trades.day)
    with pytest.raises(Refused, match="already been confirmed"):
        confirm(rule_path, cfg)
    log = TrialLog(cfg.trial_log)
    log.verify()
    assert log.confirmations_served() == 1
    report = build_report(cfg)
    assert "PASS" in report and "Confirmation" in report and "1** confirmation run" in report


def test_more_trials_can_flip_a_pass_and_block_confirmation(tmp_path):
    cfg_path, rule_path = write_project(tmp_path, make_rth_days(n_days=520, edge=0.025, seed=1))
    cfg = load_config(cfg_path)
    rule, h = load_rule(rule_path)
    log = open_log(cfg)
    log.lock(rule, h)
    t = discover(rule_path, cfg).entry["payload"]["summary"]["t"]
    assert 1.96 < t < 4, t  # passes on its own...
    # ...until enough other trials are locked that the Bonferroni bar rises above it
    n = 0
    while log.bar(cfg.stats.alpha) <= t:
        r = normalize({**BASE, "meta": {"name": f"variant-{n}"}})
        log.lock(r, rule_hash(r))
        n += 1
        assert n < 5000
    with pytest.raises(Refused, match="below the bar"):
        confirm(rule_path, cfg)


def test_editing_config_after_lock_is_refused(tmp_path):
    cfg_path, rule_path = write_project(tmp_path, make_rth_days(n_days=300))
    rule, h = load_rule(rule_path)
    open_log(load_config(cfg_path)).lock(rule, h)
    text = cfg_path.read_text().replace(
        'discovery = ["2020-01-01", "2020-12-31"]', 'discovery = ["2020-01-01", "2021-12-31"]'
    )
    cfg_path.write_text(
        text.replace('confirmation = ["2021-01-01", "2021-12-31"]', 'confirmation = ["2022-01-01", "2022-12-31"]')
    )
    with pytest.raises(Refused, match=r"edge\.toml changed"):
        discover(rule_path, load_config(cfg_path))


def test_lowering_alpha_after_lock_is_refused(tmp_path):
    cfg_path, rule_path = write_project(tmp_path, make_rth_days(n_days=300))
    rule, h = load_rule(rule_path)
    open_log(load_config(cfg_path)).lock(rule, h)
    cfg_path.write_text(cfg_path.read_text().replace("[stats]", "[stats]\nalpha = 0.5"))
    with pytest.raises(Refused, match=r"edge\.toml changed"):
        discover(rule_path, load_config(cfg_path))


def test_confirm_needs_discovery_on_current_engine(tmp_path, monkeypatch):
    cfg_path, rule_path = write_project(tmp_path, make_rth_days(n_days=520, edge=0.6, seed=1))
    cfg = load_config(cfg_path)
    rule, h = load_rule(rule_path)
    open_log(cfg).lock(rule, h)
    discover(rule_path, cfg)
    monkeypatch.setattr(runner, "engine_version", lambda: "some-other-engine")
    with pytest.raises(Refused, match="engine"):
        confirm(rule_path, cfg)


def test_report_shows_log_anchor(tmp_path):
    cfg_path, rule_path = write_project(tmp_path, make_rth_days(n_days=300))
    cfg = load_config(cfg_path)
    rule, h = load_rule(rule_path)
    log = open_log(cfg)
    log.lock(rule, h)
    count, head = log.head()
    assert count == 2 and f"`{head[:16]}`" in build_report(cfg)
