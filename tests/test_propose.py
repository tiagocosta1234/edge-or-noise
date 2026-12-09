"""v0.3 propose: what the model is allowed to see about past trials (docs/v0.3-propose.md)."""

from __future__ import annotations

import json
from typing import Any

from edge_or_noise.propose import history
from edge_or_noise.rules import normalize, rule_hash
from edge_or_noise.trials import TrialLog

# A value that appears only in confirmation payloads, so a leak can be spotted anywhere in the output.
SECRET = 987.654321


def _rule(entry_time: str) -> dict[str, Any]:
    return normalize(
        {
            "signal": {
                "type": "direction_vs_prior_close",
                "signal_time": "09:30",
                "entry_time": entry_time,
                "fade": True,
                "min_move_pct": 0.3,
            },
            "exit": {"time": "15:59"},
        }
    )


def _payload(mean: float, t: float) -> dict[str, Any]:
    return {
        "window": ["2020-01-01", "2023-12-31"],
        "metric": "bps",
        "summary": {"n": 400, "mean": mean, "t": t, "win_pct": 52.0},
        "gross_summary": {"n": 400, "mean": mean + 1, "t": t, "win_pct": 53.0},
        "by_year": {"2020": {"n": 100, "mean": mean, "t": 1.0, "win_pct": 51.0}},
        "baselines": {
            "always_long": {"n": 400, "mean": 0.0, "t": 0.1, "win_pct": 50.0},
            "random_days": {"n": 400, "mean": 0.0, "t": 0.0, "win_pct": 50.0},
        },
        "cost_points": 0.5,
        "engine": "test",
        "data": {"bytes": 123, "sha256": "f" * 64},
        "data_warnings": [],
    }


def _log(tmp_path: Any) -> tuple[TrialLog, str, str, str]:
    log = TrialLog(tmp_path / "trials.jsonl")
    a, b, c = _rule("09:30"), _rule("09:31"), _rule("09:32")
    ha, hb, hc = rule_hash(a), rule_hash(b), rule_hash(c)
    log.lock(a, ha, provenance={"idea": "fade the open gap", "source": "local"})
    log.append("discovery", ha, _payload(mean=5.0, t=4.0))
    conf = _payload(mean=SECRET, t=SECRET)
    log.append("confirmation", ha, conf)
    log.lock(b, hb)
    log.append("discovery", hb, _payload(mean=0.5, t=0.8))
    log.lock(c, hc)  # locked, never run
    return log, ha, hb, hc


def test_history_never_shows_confirmation_results(tmp_path):
    # Honesty rule 3: the confirmation period is a one-time test; the model must never learn from it.
    log, *_ = _log(tmp_path)
    out = json.dumps(history(log, alpha=0.05, prior_trials=0, margin=0.0))
    assert str(SECRET) not in out
    assert "confirm" not in out.lower()


def test_history_keeps_only_summary_fields(tmp_path):
    # Honesty rule 7: rules and summary statistics only; no data fingerprint, by-year split or costs.
    log, *_ = _log(tmp_path)
    out = json.dumps(history(log, alpha=0.05, prior_trials=0, margin=0.0))
    for leak in ("sha256", "by_year", "gross_summary", "cost_points", "data_warnings", "engine"):
        assert leak not in out


def test_history_lists_every_locked_rule_with_its_verdict(tmp_path):
    log, ha, hb, hc = _log(tmp_path)
    h = history(log, alpha=0.05, prior_trials=2, margin=0.0)
    assert h["trials"] == 5  # 3 locked here + 2 tried before this log
    assert h["bar_t"] == round(log.bar(0.05, 2), 3)
    by = {x["rule_hash"]: x for x in h["tried"]}
    assert set(by) == {ha[:12], hb[:12], hc[:12]}
    assert by[ha[:12]]["idea"] == "fade the open gap"
    assert by[ha[:12]]["verdict"].startswith("passes discovery")
    assert by[hb[:12]]["verdict"].startswith("fails discovery")
    assert by[hc[:12]]["discovery"] is None
    assert by[hc[:12]]["verdict"] == "locked, not run yet"


def test_history_verdict_uses_the_current_bar(tmp_path):
    # A t of 4.0 passes with 3 trials but not once the count is huge: proposals raise the bar for everyone.
    log, ha, *_ = _log(tmp_path)
    h = history(log, alpha=0.05, prior_trials=10**9, margin=0.0)
    assert next(x for x in h["tried"] if x["rule_hash"] == ha[:12])["verdict"].startswith("fails discovery")


def test_history_of_an_empty_log(tmp_path):
    h = history(TrialLog(tmp_path / "none.jsonl"), alpha=0.05, prior_trials=0, margin=0.0)
    assert h == {"trials": 0, "bar_t": round(TrialLog(tmp_path / "x").bar(0.05), 3), "tried": []}
