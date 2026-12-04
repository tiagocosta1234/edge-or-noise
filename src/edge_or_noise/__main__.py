"""Command line: python -m edge_or_noise {lock,discover,confirm,report,verify} [rule.toml] [--config edge.toml]"""

from __future__ import annotations

import argparse
import sys

from .config import ConfigError, load_config
from .report import build_report
from .rules import RuleError, load_rule
from .runner import Refused, confirm, discover, open_log
from .trials import LogError, TrialLog

NEEDS_RULE = ("lock", "discover", "confirm")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="edge_or_noise")
    p.add_argument("command", choices=["lock", "discover", "confirm", "report", "verify"])
    p.add_argument("rule", nargs="?")
    p.add_argument("--config", default="edge.toml")
    a = p.parse_args(argv)
    if a.command in NEEDS_RULE and not a.rule:
        p.error(f"{a.command} needs a rule file")
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        cfg = load_config(a.config)
        log = TrialLog(cfg.trial_log)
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
