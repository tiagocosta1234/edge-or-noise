"""Write the markdown report from the trial log. Numbers come only from logged run summaries."""
from __future__ import annotations

from .config import Config
from .runner import discovery_verdict
from .trials import LogError, TrialLog


def _fmt(s: dict, unit: str) -> str:
    if not s or s.get("n", 0) == 0:
        return "no trades"
    return f"n={s['n']}, mean {s['mean']:+.4f} {unit}, t {s['t']:+.2f}, win {s['win_pct']:.1f}%"


def build_report(cfg: Config) -> str:
    log = TrialLog(cfg.trial_log)
    try:
        log.verify()
        integrity = "verified (hash chain intact)"
    except LogError as e:
        integrity = f"**BROKEN: {e}**"
    bar = log.bar(cfg.stats.alpha)
    lines = [
        "# edge-or-noise report", "",
        f"- Trial log: {integrity}",
        f"- Trials locked: **{log.n_trials()}**. Significance bar now: **t ≥ {bar:.2f}** "
        f"(two-sided, alpha {cfg.stats.alpha}, Bonferroni over all trials)",
        f"- Held-back data used: **{log.confirmations_served()}** confirmation run(s)",
        f"- Discovery {cfg.split.discovery[0]} → {cfg.split.discovery[1]}; "
        f"confirmation {cfg.split.confirmation[0]} → {cfg.split.confirmation[1]}", "",
    ]
    for lock in log.of_kind("lock"):
        h = lock["rule_hash"]
        rule = lock["payload"]["rule"]
        lines += [f"## {rule['meta'].get('name') or h[:12]}  (`{h[:12]}`)", "",
                  f"*{rule['meta'].get('hypothesis', '')}*", ""]
        disc = log.of_kind("discovery", h)
        if not disc:
            lines += ["Locked, not run yet.", ""]
            continue
        p = disc[-1]["payload"]
        unit = p["metric"]
        ok, why = discovery_verdict(log, h, cfg)
        lines += [f"**Discovery** ({p['window'][0]} → {p['window'][1]}, metric {unit}, engine {p['engine']})", "",
                  f"- Net: {_fmt(p['summary'], unit)}",
                  f"- Gross (before costs): {_fmt(p['gross_summary'], unit)}",
                  f"- Always-long baseline: {_fmt(p['baselines']['always_long'], unit)}",
                  f"- Random-days baseline: {_fmt(p['baselines']['random_days'], unit)}",
                  f"- **Verdict: {'PASS' if ok else 'FAIL'}**: {why}", ""]
        if p["by_year"]:
            lines += ["| Year | Trades | Mean | t | Win % |", "|---|---|---|---|---|"]
            lines += [f"| {y} | {s['n']} | {s['mean']:+.4f} | {s['t']:+.2f} | {s['win_pct']:.1f} |"
                      for y, s in p["by_year"].items()]
            lines.append("")
        if p.get("data_warnings"):
            lines += [f"Data warnings: {', '.join(p['data_warnings'])}", ""]
        conf = log.of_kind("confirmation", h)
        if conf:
            c = conf[-1]["payload"]
            lines += [f"**Confirmation** ({c['window'][0]} → {c['window'][1]})", "",
                      f"- Net: {_fmt(c['summary'], unit)}",
                      f"- Always-long baseline: {_fmt(c['baselines']['always_long'], unit)}",
                      f"- Random-days baseline: {_fmt(c['baselines']['random_days'], unit)}", ""]
    return "\n".join(lines) + "\n"
