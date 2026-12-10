"""v0.3: the agent proposes ideas from what has been tried (design: docs/v0.3-propose.md).

This module builds what the model is allowed to see. It reads the trial log and keeps a fixed list of
fields; everything else stays out. In particular no confirmation entry is ever read (honesty rule 3:
the confirmation period stays a one-time test), and no prices, trades or data fingerprints are passed
on (rule 7).
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .agent import RULE_FORMAT_DOC, AgentError, Backend, OllamaBackend, _strip_fence, to_toml, write_rule
from .rules import load_rule
from .stats import passes
from .trials import TrialLog

MAX_N = 5  # honesty rule 5: more ideas per session only means more trials for the same evidence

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


# ------------------------------------------------------------------ the model call
SYSTEM_PROPOSE = f"""\
You suggest new trading ideas for a backtester that guards against overfitting. You get the list of
rules already tried, each with its discovery numbers and its verdict against the current bar.

The ideas must fit this rule language, because a separate translator turns each one into a rule:

{RULE_FORMAT_DOC}

Rules for you:
- Write each idea in plain English, the way a trader would say it. Don't write rule JSON or field names.
- Each idea must be a different mechanism, not a re-tuning of a rule that was already tried: don't
  change only a time, a threshold, a stop size or a target of a past rule. That's a parameter tweak,
  and the backtester treats it as overfitting.
- Every idea that gets tested is a new trial and raises the bar for all of them. Fewer, better-argued
  ideas beat many. You may return fewer than asked, or none.
- why: one sentence on why the idea might work. draws_on: the rule_hash values of past rules it builds
  on, or an empty list.
- You never see prices or data, only the summary below. Don't claim anything the summary doesn't show."""


def propose_prompt_sha256() -> str:
    """Hash of the propose instructions. It goes into the provenance of every lock that comes from them."""
    return hashlib.sha256(SYSTEM_PROPOSE.encode()).hexdigest()


def propose_schema(n: int) -> dict[str, Any]:
    idea = {
        "type": "object",
        "properties": {
            "idea": {"type": "string"},
            "why": {"type": "string"},
            "draws_on": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["idea", "why", "draws_on"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {"ideas": {"type": "array", "items": idea, "maxItems": n}},
        "required": ["ideas"],
        "additionalProperties": False,
    }


@dataclass
class Idea:
    idea: str  # the only text the translator gets: the translation eval was scored on idea-only input
    why: str
    draws_on: list[str]


@dataclass
class Proposal:
    """One propose session's ideas and where they came from. Nothing here has touched data yet."""

    ideas: list[Idea]
    asked: int
    dropped: int  # ideas past the cap that the model returned anyway; never shown, never translated
    source: str  # the backend: "local" or "api"
    model: str
    model_digest: str
    prompt_sha256: str
    session_id: str
    trials_before: int
    bar_t_before: float
    unknown_refs: list[str] = field(default_factory=list)  # draws_on hashes not in the history

    def provenance(self, i: int) -> dict[str, Any]:
        """The propose part of a lock entry's provenance, for idea ``i``. Sits next to the translator's."""
        it = self.ideas[i]
        return {
            "source": "propose",
            "session_id": self.session_id,
            "backend": self.source,
            "model": self.model,
            "model_digest": self.model_digest,
            "prompt_sha256": self.prompt_sha256,
            "why": it.why,
            "draws_on": it.draws_on,
        }


def propose_ideas(backend: Backend, hist: dict[str, Any], n: int, session_id: str | None = None) -> Proposal:
    """Ask the model for up to ``n`` ideas. It sees ``hist`` (from ``history``) and the rule language only."""
    if not 1 <= n <= MAX_N:
        raise ValueError(f"n must be between 1 and {MAX_N}, got {n}")
    digest = backend.digest() if isinstance(backend, OllamaBackend) else ""
    body = json.dumps(hist, indent=1)
    msg = f"Rules tried so far:\n{body}\n\nSuggest up to {n} new ideas."
    reply = backend.chat(SYSTEM_PROPOSE, [{"role": "user", "content": msg}], "high", propose_schema(n))
    try:
        out = json.loads(_strip_fence(reply.text))
    except json.JSONDecodeError as e:
        raise AgentError(f"the model's reply wasn't valid JSON: {e}") from e
    raw = out.get("ideas") if isinstance(out, dict) else None
    if not isinstance(raw, list):
        raise AgentError("the model's reply has no list of ideas")

    known = {t["rule_hash"] for t in hist.get("tried", [])}
    ideas: list[Idea] = []
    for x in raw:
        if not isinstance(x, dict) or not str(x.get("idea", "")).strip():
            raise AgentError(f"an idea in the reply is malformed: {x!r}")
        refs = [str(r)[:12] for r in x.get("draws_on") or []]
        ideas.append(Idea(str(x["idea"]).strip(), str(x.get("why", "")).strip(), refs))
    kept = ideas[:n]
    unknown = {r for it in kept for r in it.draws_on if r not in known}
    return Proposal(
        ideas=kept,
        asked=n,
        dropped=len(ideas) - len(kept),
        source=backend.source,
        model=reply.model,
        model_digest=digest,
        prompt_sha256=propose_prompt_sha256(),
        session_id=session_id or uuid.uuid4().hex[:12],
        trials_before=int(hist["trials"]),
        bar_t_before=float(hist["bar_t"]),
        unknown_refs=sorted(set(unknown)),
    )


# ------------------------------------------------------------------ from ideas to locks
_HHMM = re.compile(r"^\d\d:\d\d$")


def _shape(x: Any) -> Any:
    """The rule with every number and time blanked out: what's left is its mechanism."""
    if isinstance(x, dict):
        return {k: _shape(v) for k, v in x.items()}
    if isinstance(x, bool):
        return x
    if isinstance(x, int | float) or (isinstance(x, str) and _HHMM.match(x)):
        return "#"
    return x


def near_duplicate_of(rule: dict[str, Any], log: TrialLog) -> str | None:
    """Rule 4: the hash of a locked rule that differs from ``rule`` only in numbers and times, if any.

    ``meta`` (name, hypothesis) is ignored: renaming a rule doesn't make it a new idea. An exact
    duplicate is not reported here; it has the same hash and is caught first.
    """
    mine = _shape({"signal": rule["signal"], "exit": rule["exit"]})
    for lock in log.of_kind("lock"):
        other = lock["payload"]["rule"]
        if _shape({"signal": other["signal"], "exit": other["exit"]}) == mine:
            return str(lock["rule_hash"])
    return None


@dataclass
class Outcome:
    """What happened to one proposed idea. Only ``locked`` ones count as trials."""

    idea: Idea
    status: str  # "not expressible", "duplicate", "near duplicate", "can't run", "declined" or "locked"
    differences: list[str] = field(default_factory=list)
    rule_hash: str | None = None
    rule_path: Path | None = None
    similar_to: str | None = None  # the locked rule a duplicate or near-duplicate matches


@dataclass
class Session:
    outcomes: list[Outcome]
    trials_before: int
    trials_after: int
    bar_before: float
    bar_after: float

    def summary(self) -> str:
        """Rule 2, after the session: how many trials it added and how far the bar moved."""
        added = self.trials_after - self.trials_before
        return (
            f"This session locked {added} new trial{'s' if added != 1 else ''}: "
            f"{self.trials_before} -> {self.trials_after}, bar t {self.bar_before:.2f} -> {self.bar_after:.2f}."
        )


Translate = Callable[[str], Any]  # idea text -> agent.Translation
Approve = Callable[[str], bool]  # the text shown before a lock -> lock it?


def lock_proposals(
    proposal: Proposal,
    log: TrialLog,
    alpha: float,
    prior_trials: int,
    translate: Translate,
    approve: Approve,
    rules_dir: str | Path,
    allow_near: bool = False,
    auto_yes: bool = False,
    cant_run: Callable[[dict[str, Any]], str | None] | None = None,
) -> Session:
    """Each idea -> translator -> checks -> the bar -> a person approves -> lock. Never runs any data.

    The translator gets the idea text only, never the model's reason or the past results: the
    translation eval was scored on idea-only input, and that's the only input it is trusted with.

    ``approve`` is always called with the rule and the bar (rule 2), also with ``auto_yes``; then its
    answer is ignored and the lock records "--yes". ``cant_run`` returns why a rule can't run on this
    config (or None); such a rule is never locked, so it never becomes a trial that can't be tested.
    """
    trials_before = log.n_trials() + prior_trials
    bar_before = log.bar(alpha, prior_trials)
    outcomes: list[Outcome] = []
    for i, idea in enumerate(proposal.ideas):
        tr = translate(idea.idea)
        if not tr.expressible or tr.rule is None or tr.rule_hash is None:
            outcomes.append(Outcome(idea, "not expressible", tr.differences))
            continue
        if log.is_locked(tr.rule_hash):
            outcomes.append(Outcome(idea, "duplicate", tr.differences, tr.rule_hash, similar_to=tr.rule_hash))
            continue
        near = near_duplicate_of(tr.rule, log)
        if near is not None and not allow_near:
            outcomes.append(Outcome(idea, "near duplicate", tr.differences, tr.rule_hash, similar_to=near))
            continue
        why_not = cant_run(tr.rule) if cant_run is not None else None
        if why_not is not None:
            outcomes.append(Outcome(idea, "can't run", [why_not], tr.rule_hash))
            continue
        path = write_rule(tr.rule, rules_dir, idea=idea.idea)
        if load_rule(path)[1] != tr.rule_hash:  # discovery reads the file, so it must be the rule we lock
            raise AgentError(f"the written rule file {path} doesn't load back to the same rule")
        now, after = log.bar(alpha, prior_trials), log.bar(alpha, prior_trials + 1)
        lines = [f"Idea {i + 1}: {idea.idea}", f"Why (the model's words): {idea.why}", "", to_toml(tr.rule)]
        if tr.differences:
            lines.append("Where the rule differs from the idea, or fills in something it left open:")
            lines += [f"  - {d}" for d in tr.differences]
        if near is not None:
            lines.append(f"Near-duplicate of locked rule {near[:12]} (only numbers or times differ).")
        n = log.n_trials() + prior_trials
        lines.append(f"Trials {n} -> {n + 1}. Bar now t {now:.2f}, after this lock t {after:.2f}, for every rule.")
        answer = approve("\n".join(lines))
        if not (auto_yes or answer):
            outcomes.append(Outcome(idea, "declined", tr.differences, tr.rule_hash, path))
            continue
        prov = tr.provenance()  # the translator's own record stays as it is
        prov["propose"] = {**proposal.provenance(i), "approved": "--yes" if auto_yes else "asked"}
        if near is not None:
            prov["propose"]["near_duplicate_of"] = near
        log.lock(tr.rule, tr.rule_hash, provenance=prov)
        outcomes.append(Outcome(idea, "locked", tr.differences, tr.rule_hash, path, near))
    return Session(outcomes, trials_before, log.n_trials() + prior_trials, bar_before, log.bar(alpha, prior_trials))
