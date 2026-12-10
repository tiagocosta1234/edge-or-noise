"""Write the markdown report from the trial log. Numbers come only from logged run summaries."""

from __future__ import annotations

from typing import Any

from .config import Config, config_hash
from .runner import current_bar, discovery_verdict
from .trials import LogError, TrialLog


def _fmt(s: dict[str, Any], unit: str) -> str:
    if not s or s.get("n", 0) == 0:
        return "no trades"
    return f"n={s['n']}, mean {s['mean']:+.4f} {unit}, t {s['t']:+.2f}, win {s['win_pct']:.1f}%"


def origin(lock: dict[str, Any]) -> str:
    """Who came up with a locked rule: "person" (a rule file), "translated" (a person's idea, a model
    wrote the rule) or "proposed" (a model suggested the idea too, through ``propose``)."""
    prov = lock["payload"].get("provenance") or {}
    if "propose" in prov:
        return "proposed"
    return "translated" if prov.get("source") else "person"


def _origin_line(lock: dict[str, Any]) -> str:
    prov = lock["payload"].get("provenance") or {}
    kind = origin(lock)
    if kind == "person":
        return "Origin: rule file written by a person."
    if kind == "translated":
        return f'Origin: a person\'s idea, rule written by a model ({prov["source"]}): "{prov.get("idea", "")}"'
    pr = prov["propose"]
    approved = "locked with --yes" if pr.get("approved") == "--yes" else "approved by a person"
    near = f"; **near-duplicate of `{pr['near_duplicate_of'][:12]}`**" if pr.get("near_duplicate_of") else ""
    return (
        f"Origin: **suggested by a model** (propose session `{pr.get('session_id', '')}`, {pr.get('model', '')}, "
        f'{approved}{near}): "{prov.get("idea", "")}" Its reason: {pr.get("why", "")}'
    )


def build_report(cfg: Config) -> str:
    log = TrialLog(cfg.trial_log)
    try:
        log.verify()
        integrity = "verified (hash chain intact)"
    except LogError as e:
        integrity = f"**BROKEN: {e}**"
    bar = current_bar(log, cfg)
    prior = cfg.stats.prior_trials
    count, head = log.head()
    pinned = log.config_hash()
    if pinned is None:
        cfg_line = "not pinned yet (no runs)"
    elif pinned == config_hash(cfg):
        cfg_line = f"matches the log (`{pinned[:12]}`)"
    else:
        cfg_line = "**DIFFERENT from the one this log was started with: results below used other settings**"
    locks = log.of_kind("lock")
    by = {k: sum(origin(x) == k for x in locks) for k in ("person", "translated", "proposed")}
    lines = [
        "# edge-or-noise report",
        "",
        f"- Trial log: {integrity}; {count} entries; latest hash `{head[:16]}` "
        "(record these elsewhere to make a truncated log detectable)",
        f"- Config (split, market, stats): {cfg_line}",
        f"- Trials: **{log.n_trials() + prior}** ({log.n_trials()} locked in this log"
        + (f" + {prior} tried on this data before it started" if prior else "")
        + f"). Significance bar now: **t ≥ {bar:.2f}** "
        f"(two-sided, alpha {cfg.stats.alpha}, Bonferroni over all trials)",
        f"- Where the locked rules came from: {by['person']} written by a person, {by['translated']} a person's "
        f"idea translated by a model, **{by['proposed']} suggested by a model** (`propose`)",
        f"- Held-back data used: **{log.confirmations_served()}** confirmation run(s)",
        f"- Discovery {cfg.split.discovery[0]} → {cfg.split.discovery[1]}; "
        f"confirmation {cfg.split.confirmation[0]} → {cfg.split.confirmation[1]}",
        "",
    ]
    for lock in locks:
        h = lock["rule_hash"]
        rule = lock["payload"]["rule"]
        lines += [
            f"## {rule['meta'].get('name') or h[:12]}  (`{h[:12]}`)",
            "",
            f"*{rule['meta'].get('hypothesis', '')}*",
            "",
            _origin_line(lock),
            "",
        ]
        disc = log.of_kind("discovery", h)
        if not disc:
            lines += ["Locked, not run yet.", ""]
            continue
        p = disc[-1]["payload"]
        unit = p["metric"]
        ok, why = discovery_verdict(log, h, cfg)
        dirty = " **(uncommitted engine code)**" if p["engine"].endswith("-dirty") else ""
        lines += [
            f"**Discovery** ({p['window'][0]} → {p['window'][1]}, metric {unit}, engine {p['engine']}{dirty})",
            "",
            f"- Net: {_fmt(p['summary'], unit)}",
            f"- Gross (before costs): {_fmt(p['gross_summary'], unit)}",
            f"- Always-long baseline: {_fmt(p['baselines']['always_long'], unit)}",
            f"- Random-days baseline: {_fmt(p['baselines']['random_days'], unit)}",
            f"- **Verdict: {'PASS' if ok else 'FAIL'}**: {why}",
            "",
        ]
        if p["by_year"]:
            lines += ["| Year | Trades | Mean | t | Win % |", "|---|---|---|---|---|"]
            lines += [
                f"| {y} | {s['n']} | {s['mean']:+.4f} | {s['t']:+.2f} | {s['win_pct']:.1f} |"
                for y, s in p["by_year"].items()
            ]
            lines.append("")
        if "roll_days_skipped" in p:
            lines += [
                f"Contract-roll days skipped ({p['roll_calendar']}): {len(p['roll_days_skipped'])}",
                "",
            ]
        if p.get("data_warnings"):
            lines += [f"Data warnings: {', '.join(p['data_warnings'])}", ""]
        conf = log.of_kind("confirmation", h)
        if conf:
            c = conf[-1]["payload"]
            lines += [
                f"**Confirmation** ({c['window'][0]} → {c['window'][1]})",
                "",
                f"- Net: {_fmt(c['summary'], unit)}",
                f"- Always-long baseline: {_fmt(c['baselines']['always_long'], unit)}",
                f"- Random-days baseline: {_fmt(c['baselines']['random_days'], unit)}",
                "",
            ]
    return "\n".join(lines) + "\n"
