"""Command line.

python -m edge_or_noise {lock,discover,confirm} RULE.toml [--config edge.toml]
python -m edge_or_noise {report,verify} [--config edge.toml]
python -m edge_or_noise idea "plain-English idea" [--yes] [--rules-dir DIR] [--config edge.toml]
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

from .config import ConfigError, load_config
from .report import build_report
from .rules import RuleError, load_rule
from .runner import Refused, confirm, discover, discovery_verdict, open_log
from .trials import LogError, TrialLog

NEEDS_RULE = ("lock", "discover", "confirm")
NOT_EXPRESSIBLE = 3


def _idea(text: str, cfg: Any, rules_dir: str, yes: bool, client: Any) -> int:
    """Idea -> rule (no data) -> you approve -> lock -> discover -> commentary. Never confirms."""
    from . import agent

    log = open_log(cfg)  # refuse a changed edge.toml before spending anything on the API
    tr = agent.translate(text, client=client)
    if not tr.expressible or tr.rule is None or tr.rule_hash is None:
        print("The rule language can't express this idea exactly, so nothing was locked:")
        for d in tr.differences:
            print(f"  - {d}")
        return NOT_EXPRESSIBLE
    path = agent.write_rule(tr.rule, rules_dir, idea=text)
    if load_rule(path)[1] != tr.rule_hash:  # discovery reads the file, so it must be the rule we lock
        raise agent.AgentError(f"the written rule file {path} doesn't load back to the same rule")
    print(f"Rule written to {path}:\n")
    print(agent.to_toml(tr.rule))
    if tr.differences:
        print("Where the rule differs from the idea, or fills in something it left open:")
        for d in tr.differences:
            print(f"  - {d}")
    prior = cfg.stats.prior_trials
    print(f"\nLocking adds a trial for good: {log.n_trials() + prior} now, {log.n_trials() + prior + 1} after.")
    if not yes and input("Lock it and run discovery? [y/N] ").strip().lower() not in ("y", "yes"):
        print("Not locked. The rule file stays, so you can edit it and lock it by hand.")
        return 0
    log.lock(tr.rule, tr.rule_hash, provenance=tr.provenance())
    res = discover(path, cfg)
    payload = res.entry["payload"]
    s = payload["summary"]
    ok, why = discovery_verdict(open_log(cfg), tr.rule_hash, cfg)
    print(f"\ndiscover: n={s['n']} mean {s['mean']:+.4f} {payload['metric']} t {s['t']:+.2f}")
    print(f"Verdict (decided by code): {'PASS' if ok else 'FAIL'}: {why}")
    note = agent.comment(tr.rule, payload, f"{'PASS' if ok else 'FAIL'}: {why}", client=client)
    print(f"\nCommentary (from the model, not a verdict):\n{note}")
    if ok:
        print(f"\nConfirmation is yours to run, once: python -m edge_or_noise confirm {path}")
    return 0


def main(argv: list[str] | None = None, client: Any = None) -> int:
    p = argparse.ArgumentParser(prog="edge_or_noise")
    p.add_argument("command", choices=["lock", "discover", "confirm", "report", "verify", "idea"])
    p.add_argument("rule", nargs="?", metavar="RULE_OR_IDEA", help="a rule file, or the idea text for `idea`")
    p.add_argument("--config", default="edge.toml")
    p.add_argument("--yes", action="store_true", help="idea: lock and run without asking")
    p.add_argument("--rules-dir", default="rules/agent", help="idea: where to write the rule file")
    a = p.parse_args(argv)
    if a.command in NEEDS_RULE and not a.rule:
        p.error(f"{a.command} needs a rule file")
    if a.command == "idea" and not (a.rule and a.rule.strip()):
        p.error("idea needs the idea text, in quotes")
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        cfg = load_config(a.config)
        log = TrialLog(cfg.trial_log)
        if a.command == "idea":
            return _idea(a.rule, cfg, a.rules_dir, a.yes, client)
        if a.command == "lock":
            rule, h = load_rule(a.rule)
            log = open_log(cfg)
            log.lock(rule, h)
            prior = cfg.stats.prior_trials
            extra = f" + {prior} prior = {log.n_trials() + prior}" if prior else ""
            print(f"locked {h[:12]} ({rule['meta']['name']}). Trials now: {log.n_trials()}{extra}")
        elif a.command in ("discover", "confirm"):
            res = (discover if a.command == "discover" else confirm)(a.rule, cfg)
            s = res.entry["payload"]["summary"]
            print(f"{a.command}: n={s['n']} mean {s['mean']:+.4f} {res.entry['payload']['metric']} t {s['t']:+.2f}")
            print(build_report(cfg))
        elif a.command == "report":
            print(build_report(cfg))
        else:
            log.verify()
            print(f"trial log OK: {len(log.entries())} entries")
    except Refused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    except (RuleError, ConfigError, LogError, OSError) as e:  # user input problems; anything else is a bug
        print(f"error: {e}", file=sys.stderr)
        return 2
    except RuntimeError as e:
        from .agent import AgentError

        if not isinstance(e, AgentError):
            raise
        print(f"agent error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
