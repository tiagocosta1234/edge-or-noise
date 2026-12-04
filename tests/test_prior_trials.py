"""stats.prior_trials: ideas tried on the same data before the trial log started."""

import hashlib
import json
from dataclasses import asdict, replace
from statistics import NormalDist

import pytest

from conftest import make_rth_days, write_project
from edge_or_noise.__main__ import main
from edge_or_noise.config import ConfigError, Stats, config_hash, load_config
from edge_or_noise.report import build_report
from edge_or_noise.rules import load_rule
from edge_or_noise.runner import Refused, confirm, current_bar, discover, open_log
from edge_or_noise.trials import TrialLog


def _set_prior(cfg_path, n):
    cfg_path.write_text(cfg_path.read_text().replace("[stats]", f"[stats]\nprior_trials = {n}"))


def test_prior_trials_raise_the_bar(tmp_path):
    log = TrialLog(tmp_path / "t.jsonl")
    assert log.bar(0.05, prior_trials=0) == pytest.approx(1.96, abs=0.01)
    assert log.bar(0.05, prior_trials=3) == pytest.approx(2.39, abs=0.01)  # 0 here + 3 before


@pytest.mark.parametrize("bad", [-1, 1.5, True, "3"])
def test_prior_trials_must_be_a_whole_number(bad):
    with pytest.raises(ConfigError, match="prior_trials"):
        Stats(prior_trials=bad)


def test_zero_prior_trials_keeps_old_config_hashes(tmp_path):
    cfg_path, _ = write_project(tmp_path, make_rth_days(n_days=30))
    cfg = load_config(cfg_path)
    stats = asdict(cfg.stats)
    del stats["prior_trials"]
    market = asdict(cfg.market)
    del market["roll_calendar"]
    old_body = {
        "split": {
            "discovery": [d.isoformat() for d in cfg.split.discovery],
            "confirmation": [d.isoformat() for d in cfg.split.confirmation],
        },
        "market": market,
        "stats": stats,
    }
    old = hashlib.sha256(json.dumps(old_body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert config_hash(cfg) == old  # a 0.1.0 trial log still matches
    assert config_hash(replace(cfg, stats=replace(cfg.stats, prior_trials=4))) != old


def test_prior_trials_are_pinned(tmp_path):
    cfg_path, rule_path = write_project(tmp_path, make_rth_days(n_days=60))
    _set_prior(cfg_path, 10)
    rule, h = load_rule(rule_path)
    open_log(load_config(cfg_path)).lock(rule, h)
    cfg_path.write_text(cfg_path.read_text().replace("prior_trials = 10", "prior_trials = 0"))
    with pytest.raises(Refused, match=r"edge\.toml changed"):
        discover(rule_path, load_config(cfg_path))


def test_prior_trials_can_block_a_pass(tmp_path):
    bars = make_rth_days(n_days=520, edge=0.025, seed=1)

    # Without prior trials the planted edge passes discovery.
    cfg_path, rule_path = write_project(tmp_path, bars)
    cfg = load_config(cfg_path)
    rule, h = load_rule(rule_path)
    open_log(cfg).lock(rule, h)
    t = discover(rule_path, cfg).entry["payload"]["summary"]["t"]
    assert 1.96 < t < 4, t

    # A fresh project on the same data, declaring enough earlier trials that the bar is above t.
    prior = 1
    while NormalDist().inv_cdf(1 - 0.05 / (2 * (prior + 1))) <= t:
        prior += 1
    other = tmp_path / "with_prior"
    other.mkdir()
    cfg_path, rule_path = write_project(other, bars)
    _set_prior(cfg_path, prior)
    cfg = load_config(cfg_path)
    open_log(cfg).lock(rule, h)
    assert discover(rule_path, cfg).entry["payload"]["summary"]["t"] == pytest.approx(t)
    assert current_bar(TrialLog(cfg.trial_log), cfg) > t
    with pytest.raises(Refused, match="below the bar"):
        confirm(rule_path, cfg)
    report = build_report(cfg)
    assert f"**{prior + 1}** (1 locked in this log + {prior} tried on this data before it started)" in report
    assert "Verdict: FAIL" in report


def test_lock_shows_prior_trials(tmp_path, capsys):
    cfg_path, rule_path = write_project(tmp_path, make_rth_days(n_days=30))
    _set_prior(cfg_path, 7)
    assert main(["lock", str(rule_path), "--config", str(cfg_path)]) == 0
    assert "Trials now: 1 + 7 prior = 8" in capsys.readouterr().out
