"""v0.3: the agent proposes ideas from what has been tried (design: docs/v0.3-propose.md).

This module builds what the model is allowed to see. It reads the trial log and keeps a fixed list of
fields; everything else stays out. In particular no confirmation entry is ever read (honesty rule 3:
the confirmation period stays a one-time test), and no prices, trades or data fingerprints are passed
on (rule 7).
"""

from __future__ import annotations

from typing import Any

from .stats import passes
from .trials import TrialLog

# Discovery fields the model may see. Anything else in a discovery payload stays out.
_SUMMARY_FIELDS = ("n", "mean", "t", "win_pct")


def _clean(summary: dict[str, Any]) -> dict[str, Any]:
    return {k: summary[k] for k in _SUMMARY_FIELDS if k in summary}


def history(log: TrialLog, alpha: float, prior_trials: int, margin: float) -> dict[str, Any]:
    """What has been tried, for the propose prompt: each locked rule, its latest discovery, its verdict.

    Reads only ``lock`` and ``discovery`` entries. The verdict uses the current bar, the same one
    ``confirm`` would use, so a rule that passed when fewer ideas had been tried may now fail.
    """
    bar = log.bar(alpha, prior_trials)
    tried: list[dict[str, Any]] = []
    for lock in log.of_kind("lock"):
        h = lock["rule_hash"]
        item: dict[str, Any] = {"rule_hash": h[:12], "rule": lock["payload"]["rule"]}
        idea = lock["payload"].get("provenance", {}).get("idea")
        if idea:
            item["idea"] = idea
        runs = log.of_kind("discovery", h)
        if not runs:
            item["discovery"] = None
            item["verdict"] = "locked, not run yet"
        else:
            p = runs[-1]["payload"]
            item["discovery"] = {
                "window": p["window"],
                "metric": p["metric"],
                "summary": _clean(p["summary"]),
                "baselines": {name: _clean(b) for name, b in p["baselines"].items()},
            }
            ok, why = passes(p["summary"], p["baselines"], bar, margin)
            item["verdict"] = ("passes discovery: " if ok else "fails discovery: ") + why
        tried.append(item)
    return {"trials": log.n_trials() + prior_trials, "bar_t": round(bar, 3), "tried": tried}
