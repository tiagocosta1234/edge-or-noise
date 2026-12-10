"""v0.3: the agent proposes ideas from what has been tried (design: docs/v0.3-propose.md).

This module builds what the model is allowed to see. It reads the trial log and keeps a fixed list of
fields; everything else stays out. In particular no confirmation entry is ever read (honesty rule 3:
the confirmation period stays a one-time test), and no prices, trades or data fingerprints are passed
on (rule 7).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from typing import Any

from .agent import RULE_FORMAT_DOC, AgentError, Backend, OllamaBackend, _strip_fence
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
