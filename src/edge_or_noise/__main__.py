"""Command line.

python -m edge_or_noise {lock,discover,confirm} RULE.toml [--config edge.toml]
python -m edge_or_noise {report,verify} [--config edge.toml]
python -m edge_or_noise idea "plain-English idea" [--yes] [--rules-dir DIR] [--config edge.toml]
python -m edge_or_noise idea "plain-English idea" --local [MODEL]    (a model on this machine, via Ollama: free)
python -m edge_or_noise idea "plain-English idea" --manual           (no API: writes a prompt to paste into a chat)
python -m edge_or_noise idea "plain-English idea" --reply REPLY.json (no API: runs the reply the chat gave)
python -m edge_or_noise propose [--n 3] [--local [MODEL]] [--yes] [--allow-near]  (the model suggests ideas)
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path
from typing import Any

from .config import ConfigError, load_config
from .report import build_report
from .rules import RuleError, load_rule
from .runner import Refused, check_rolls, confirm, discover, discovery_verdict, open_log
from .trials import LogError, TrialLog

NEEDS_RULE = ("lock", "discover", "confirm")
NOT_EXPRESSIBLE = 3


def _write(directory: str, name: str, text: str) -> Path:
    path = Path(directory) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _idea(
    text: str,
    cfg: Any,
    rules_dir: str,
    yes: bool,
    client: Any,
    manual: bool = False,
    reply: str | None = None,
    local: str | None = None,
) -> int:
    """Idea -> rule (no data) -> you approve -> lock -> discover -> commentary. Never confirms.

    ``local`` runs the model on this machine under Ollama. ``manual`` and ``reply`` need no model call:
    the translation request becomes a prompt file to paste into any chat, and the chat's reply is
    checked exactly as an API reply would be.
    """
    from . import agent

    log = open_log(cfg)  # refuse a changed edge.toml before spending anything on the API
    tag = hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    if manual:
        prompt = _write(rules_dir, f"prompt-{tag}.md", agent.manual_prompt(text))
        print(f"Prompt written to {prompt}. Nothing was locked.")
        print("Paste it into a chat with Claude, save the JSON it replies with as reply.json, then run:")
        print(f'  python -m edge_or_noise idea "{text}" --reply reply.json')
        return 0
    backend = agent.OllamaBackend(local) if local else None
    if reply is not None:
        tr = agent.parse_manual_reply(text, Path(reply).read_text(encoding="utf-8"))
    else:
        if backend is not None:
            print(f"Translating with {local} on this machine (Ollama). On a CPU this can take a few minutes.")
        tr = agent.translate(text, client=client, backend=backend)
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
    verdict = f"{'PASS' if ok else 'FAIL'}: {why}"
    if reply is not None:
        cp = _write(
            rules_dir, f"commentary-prompt-{tr.rule_hash[:8]}.md", agent.comment_prompt(tr.rule, payload, verdict)
        )
        print(f"\nFor commentary, paste {cp} into a chat (optional: the verdict above stands either way).")
    else:
        note = agent.comment(tr.rule, payload, verdict, client=client, backend=backend)
        print(f"\nCommentary (from the model, not a verdict):\n{note}")
    if ok:
        print(f"\nConfirmation is yours to run, once: python -m edge_or_noise confirm {path}")
    return 0


def _ask(text: str) -> bool:
    print(f"\n{text}")
    return input("Lock it? [y/N] ").strip().lower() in ("y", "yes")


def _show(text: str) -> bool:
    """--yes: the rule and the bar are still printed before each lock, just not asked about."""
    print(f"\n{text}\nLocking (--yes).")
    return True


def _propose(cfg: Any, n: int, rules_dir: str, yes: bool, client: Any, local: str | None, allow_near: bool) -> int:
    """The model suggests up to n ideas from what has been tried -> each goes the `idea` way. Never confirms.

    Honesty rules: docs/v0.3-propose.md. The model sees discovery summaries only, every lock is a trial,
    and the bar is shown before each lock.
    """
    from . import agent, propose

    log = open_log(cfg)
    st = cfg.stats
    backend: agent.Backend = agent.OllamaBackend(local) if local else agent.AnthropicBackend(client)
    hist = propose.history(log, st.alpha, st.prior_trials, st.baseline_margin)
    where = f"{local} on this machine (Ollama)" if local else "the API"
    ideas = "idea" if n == 1 else "ideas"
    print(f"{hist['trials']} trials so far, bar t {hist['bar_t']:.2f}. Asking {where} for up to {n} {ideas}.")
    prop = propose.propose_ideas(backend, hist, n)
    print(f"Session {prop.session_id}: {len(prop.ideas)} idea{'s' if len(prop.ideas) != 1 else ''} proposed.")
    if prop.dropped:
        print(f"The model returned {prop.dropped} more than asked; those were dropped unread.")
    if prop.unknown_refs:
        print(f"It cited rules that aren't in the log: {', '.join(prop.unknown_refs)}")
    for i, it in enumerate(prop.ideas, 1):
        print(f"  {i}. {it.idea}\n     why: {it.why}")

    def translate(text: str) -> Any:
        return agent.translate(text, client=client, backend=backend)

    def cant_run(rule: dict[str, Any]) -> str | None:
        try:
            check_rolls(rule, cfg)
        except Refused as e:
            return str(e)
        return None

    session = propose.lock_proposals(
        prop,
        log,
        st.alpha,
        st.prior_trials,
        translate,
        _show if yes else _ask,
        rules_dir,
        allow_near=allow_near,
        auto_yes=yes,
        cant_run=cant_run,
    )
    print()
    for i, o in enumerate(session.outcomes, 1):
        print(f"Idea {i}: {o.status}" + (f" (matches {o.similar_to[:12]})" if o.similar_to else ""))
        if o.status in ("not expressible", "can't run"):
            for d in o.differences:
                print(f"  - {d}")
        if o.status != "locked" or o.rule_path is None or o.rule_hash is None:
            continue
        try:
            payload = discover(o.rule_path, cfg).entry["payload"]
        except Refused as e:  # it stays locked, so it counts; run it by hand once the cause is fixed
            print(f"  discover REFUSED: {e}\n  Run it later: python -m edge_or_noise discover {o.rule_path}")
            continue
        s = payload["summary"]
        ok, why = discovery_verdict(open_log(cfg), o.rule_hash, cfg)
        print(f"  discover: n={s['n']} mean {s['mean']:+.4f} {payload['metric']} t {s['t']:+.2f}")
        print(f"  Verdict (decided by code): {'PASS' if ok else 'FAIL'}: {why}")
        if ok:
            print(f"  Confirmation is yours to run, once: python -m edge_or_noise confirm {o.rule_path}")
    print(f"\n{session.summary()}")
    return 0


def main(argv: list[str] | None = None, client: Any = None) -> int:
    p = argparse.ArgumentParser(prog="edge_or_noise")
    p.add_argument("command", choices=["lock", "discover", "confirm", "report", "verify", "idea", "propose"])
    p.add_argument("rule", nargs="?", metavar="RULE_OR_IDEA", help="a rule file, or the idea text for `idea`")
    p.add_argument("--config", default="edge.toml")
    p.add_argument("--yes", action="store_true", help="idea, propose: lock and run without asking")
    p.add_argument("--n", type=int, default=3, help="propose: how many ideas to ask for (1 to 5)")
    p.add_argument(
        "--allow-near", action="store_true", help="propose: let near-duplicates of locked rules through (as trials)"
    )
    p.add_argument("--rules-dir", default="rules/agent", help="idea: where to write the rule file")
    no_api = p.add_mutually_exclusive_group()
    no_api.add_argument(
        "--local",
        nargs="?",
        const="qwen3:30b-a3b",
        metavar="MODEL",
        help="idea: run the model on this machine with Ollama (default qwen3:30b-a3b)",
    )
    no_api.add_argument("--manual", action="store_true", help="idea: write a prompt to paste into a chat (no API)")
    no_api.add_argument("--reply", metavar="FILE", help="idea: run the JSON reply the chat gave (no API)")
    a = p.parse_args(argv)
    if a.command in NEEDS_RULE and not a.rule:
        p.error(f"{a.command} needs a rule file")
    if a.command == "idea" and not (a.rule and a.rule.strip()):
        p.error("idea needs the idea text, in quotes")
    if a.command == "propose":
        from .propose import MAX_N

        if a.rule is not None:
            p.error("propose takes no idea text: the model suggests the ideas")
        if a.manual or a.reply:
            p.error("propose needs a model: use --local, or the API")
        if not 1 <= a.n <= MAX_N:
            p.error(f"--n must be between 1 and {MAX_N} (more ideas only means more trials for the same evidence)")
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        cfg = load_config(a.config)
        log = TrialLog(cfg.trial_log)
        if a.command == "idea":
            return _idea(a.rule, cfg, a.rules_dir, a.yes, client, a.manual, a.reply, a.local)
        if a.command == "propose":
            return _propose(cfg, a.n, a.rules_dir, a.yes, client, a.local, a.allow_near)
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
