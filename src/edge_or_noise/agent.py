"""The agent layer: plain-English idea -> rule file, and commentary on a discovery run.

The model never decides what runs. It has two jobs, each a single request with no tools:

1. ``translate``: turn an idea into a rule. It sees the idea and the rule format, and **no market
   data and no results**. Its output is checked by ``rules.normalize``. If the idea can't be
   expressed exactly, it must say so, and nothing is locked. It must never quietly approximate.
2. ``comment``: explain a finished discovery run. It sees that run's logged summary only, never
   confirmation results, and the pass/fail verdict is printed by code, not by the model.

``confirm`` is not reachable from here: a human runs it.

The ``anthropic`` package is an optional extra (``pip install -e ".[agent]"``), imported lazily so the
runner, the tests and CI need neither the network nor a key.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, cast

from .rules import DIRECTIONS, SIGNAL_TYPES, STOP_TYPES, TARGET_TYPES, RuleError, normalize, rule_hash

MODEL = "claude-opus-5-5"
CREDENTIALS_HELP = "Sign in with `ant auth login`, or set ANTHROPIC_API_KEY"
MAX_ATTEMPTS = 3

# JSON type of every rule field the model can fill. A test checks this covers every field in rules.py.
FIELD_TYPES: dict[str, str] = {
    "anchor_time": "string",
    "entry_time": "string",
    "signal_time": "string",
    "fade": "boolean",
    "min_move_pct": "number",
    "points": "number",
    "fraction": "number",
    "lookback_days": "integer",
    "r": "number",
}


class AgentError(RuntimeError):
    """The model couldn't produce a valid rule, declined, or was cut off."""


class Messages(Protocol):
    def create(self, **kwargs: Any) -> Any: ...


class Beta(Protocol):
    @property
    def messages(self) -> Messages: ...


class Client(Protocol):
    """The slice of ``anthropic.Anthropic`` the agent uses, so tests can pass a fake."""

    @property
    def beta(self) -> Beta: ...


def default_client() -> Client:
    try:
        import anthropic
    except ImportError as e:  # pragma: no cover - depends on the environment
        raise AgentError('the agent needs the anthropic package: pip install -e ".[agent]"') from e
    try:
        # cast: the SDK's typed create() is narrower than this Protocol's **kwargs, which fakes rely on
        client = cast(Client, anthropic.Anthropic())
    except anthropic.AnthropicError as e:
        raise AgentError(f"{e}. {CREDENTIALS_HELP}") from e
    return client


# ------------------------------------------------------------------ schema
def _nullable(json_type: str) -> dict[str, Any]:
    return {"anyOf": [{"type": json_type}, {"type": "null"}]}


def _fields(names: set[str]) -> dict[str, Any]:
    return {n: _nullable(FIELD_TYPES[n]) for n in sorted(names)}


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": sorted(props), "additionalProperties": False}


def output_schema() -> dict[str, Any]:
    """The translation's output schema, built from the constants in rules.py so the two can't drift."""
    signal_fields = set().union(*SIGNAL_TYPES.values())
    stop_fields = set().union(*STOP_TYPES.values())
    target_fields = set().union(*TARGET_TYPES.values())
    rule = _obj(
        {
            "meta": _obj({"name": {"type": "string"}, "hypothesis": {"type": "string"}}),
            "signal": _obj(
                {
                    "type": {"type": "string", "enum": sorted(SIGNAL_TYPES)},
                    "direction": {"type": "string", "enum": sorted(DIRECTIONS)},
                    **_fields(signal_fields),
                }
            ),
            "exit": _obj(
                {
                    "time": {"type": "string"},
                    "stop": _obj({"type": {"type": "string", "enum": sorted(STOP_TYPES)}, **_fields(stop_fields)}),
                    "target": _obj(
                        {"type": {"type": "string", "enum": sorted(TARGET_TYPES)}, **_fields(target_fields)}
                    ),
                }
            ),
        }
    )
    return _obj(
        {
            "expressible": {"type": "boolean"},
            "differences_from_idea": {"type": "array", "items": {"type": "string"}},
            "rule": rule,
        }
    )


def _strip_nulls(x: Any) -> Any:
    if isinstance(x, dict):
        return {k: _strip_nulls(v) for k, v in x.items() if v is not None}
    return x


def to_rule(raw_rule: dict[str, Any]) -> dict[str, Any]:
    """The model's rule (nulls for unused fields) -> a normalized rule authored by the agent."""
    r = _strip_nulls(raw_rule)
    r.setdefault("meta", {})["author"] = "agent"
    return normalize(r)


# ------------------------------------------------------------------ prompts
RULE_FORMAT_DOC = """\
A rule trades one market in the regular session (times are exchange local time, 24h "HH:MM").

signal.type "direction_since": compare the open of the bar at entry_time with the open of the bar at
  anchor_time (same day). Up -> long, down -> short, flat -> no trade. Entry is at that entry_time open.
  The anchor is the anchor_time open. Fields: anchor_time, entry_time.
signal.type "direction_vs_prior_close": compare the open of the bar at signal_time with the previous
  session's regular-hours close (the anchor). Up -> long, down -> short; fade=true trades the opposite
  way. No trade if the move is smaller than min_move_pct percent of the prior close (0 = any move).
  Entry is at the open of the bar at entry_time (at or after signal_time). Gaps are this type with
  signal_time = the session open. Fields: signal_time, entry_time, fade, min_move_pct.
signal.direction: "both", or "long"/"short" to take only that trade side (after any fade).
exit.time: leave at the close of the last bar at or before this time (same day).
exit.stop.type:
  "none"
  "points": a fixed distance in price points (field: points)
  "range_fraction": fraction x the average regular-session high-low range of the previous
     lookback_days sessions, today excluded (fields: fraction, lookback_days)
  "anchor": the stop distance is |entry - anchor|, placed on the losing side of the entry (for a fade
     of a gap, that is the gap's size beyond the entry, and a 1R target is the prior close)
exit.target.type: "none", or "r_multiple" (field: r), a target r times the stop distance. Needs a stop.
Unused fields must be null.

That is the whole language. There are no indicators, no prior-day highs or lows, no opening-range
levels, no other filters and no position sizing."""

SYSTEM_TRANSLATE = f"""\
You translate trading ideas into rule files for a backtester that guards against overfitting.

{RULE_FORMAT_DOC}

Rules for you:
- Translate; don't improve. Don't add filters, stops or targets the idea doesn't ask for, and don't pick
  parameters to make the idea look better. You will never see data or results.
- If the idea needs anything the language can't express, set expressible to false and list what's
  missing in differences_from_idea. Never approximate silently.
- If it is expressible but you had to choose something the idea left open (a time, a side), set
  expressible to true and list every such choice in differences_from_idea, in plain words.
- meta.name: short kebab-case. meta.hypothesis: one sentence on why the idea might work."""

SYSTEM_COMMENT = """\
You comment on one discovery run of a trading rule for the person who proposed it. The pass/fail
verdict has already been decided by code; don't restate it as your own judgement or soften it.
In at most 120 words, plain prose: say what the numbers show (net vs gross, the two baselines, how
stable it is across years) and whether costs or one year carry the result. Don't suggest parameter
changes: every new variant is a new trial and raises the bar for all of them."""


# ------------------------------------------------------------------ calls
def _request(client: Client, system: str, messages: list[dict[str, Any]], effort: str, schema: Any = None) -> Any:
    output_config: dict[str, Any] = {"effort": effort}
    if schema is not None:
        output_config["format"] = {"type": "json_schema", "schema": schema}
    try:
        resp = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            system=system,
            messages=messages,
            output_config=output_config,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",  # a policy decline is retried server-side on Anthropic's default fallback model
        )
    except Exception as e:
        raise _api_error(e) from e
    if resp.stop_reason == "refusal":
        raise AgentError("the model declined this request")
    if resp.stop_reason == "max_tokens":
        raise AgentError("the model's reply was cut off (max_tokens)")
    return resp


def _api_error(e: Exception) -> Exception:
    """Turn the SDK's typed errors into one clear AgentError; anything else is re-raised unchanged."""
    try:
        import anthropic
    except ImportError:  # pragma: no cover
        return e
    if isinstance(e, anthropic.AuthenticationError | anthropic.PermissionDeniedError):
        return AgentError(f"the API rejected the credentials. {CREDENTIALS_HELP}")
    if isinstance(e, anthropic.RateLimitError):
        return AgentError("rate limited by the API after retries; try again later")
    if isinstance(e, anthropic.APIStatusError):
        return AgentError(f"API error {e.status_code}: {e.message} (request {e.request_id})")
    if isinstance(e, anthropic.APIConnectionError):
        return AgentError("couldn't reach the API (network error)")
    return e


def _text(resp: Any) -> str:
    return "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")


@dataclass
class Translation:
    idea: str
    expressible: bool
    differences: list[str]
    rule: dict[str, Any] | None
    rule_hash: str | None
    attempts: int
    request_ids: list[str] = field(default_factory=list)
    served_by: list[str] = field(default_factory=list)
    source: str = "api"  # "api", or "manual" when the reply was pasted from a chat by hand

    def provenance(self) -> dict[str, Any]:
        """What goes into the lock entry: the idea, the model's caveats, and how the rule was produced."""
        if self.source == "manual":
            return {
                "idea": self.idea,
                "differences_from_idea": self.differences,
                "source": "manual",
                "note": "reply pasted by hand from a chat; the model and its inputs can't be verified",
            }
        return {
            "idea": self.idea,
            "differences_from_idea": self.differences,
            "source": "api",
            "model_requested": MODEL,
            "served_by": self.served_by,  # differs from MODEL when a server-side fallback answered
            "attempts": self.attempts,
            "request_ids": self.request_ids,
        }


def _check_reply(out: Any) -> tuple[bool, list[str], dict[str, Any] | None]:
    """(expressible, differences, normalized rule or None). Raises RuleError, KeyError or TypeError if invalid."""
    if not isinstance(out, dict):
        raise TypeError("the reply must be a JSON object")
    diffs = [str(d) for d in out.get("differences_from_idea", [])]
    if not out.get("expressible"):
        return False, diffs, None
    return True, diffs, to_rule(out["rule"])


def translate(idea: str, client: Client | None = None, max_attempts: int = MAX_ATTEMPTS) -> Translation:
    """Idea -> rule. The request holds the idea and the rule format only: no data, no results."""
    client = client or default_client()
    messages: list[dict[str, Any]] = [{"role": "user", "content": f"Idea:\n{idea}"}]
    ids: list[str] = []
    models: list[str] = []
    for attempt in range(1, max_attempts + 1):
        resp = _request(client, SYSTEM_TRANSLATE, messages, "high", output_schema())
        ids.append(str(getattr(resp, "_request_id", None) or ""))
        models.append(str(getattr(resp, "model", None) or ""))
        try:
            out = json.loads(_text(resp))
        except json.JSONDecodeError as e:
            raise AgentError(f"the model's reply wasn't valid JSON: {e}") from e
        try:
            ok, diffs, rule = _check_reply(out)
        except (RuleError, KeyError, TypeError) as e:
            messages += [
                {"role": "assistant", "content": resp.content},
                {"role": "user", "content": f"That rule is invalid: {e}. Return a corrected one."},
            ]
            continue
        if not ok or rule is None:
            return Translation(idea, False, diffs, None, None, attempt, ids, models)
        return Translation(idea, True, diffs, rule, rule_hash(rule), attempt, ids, models)
    raise AgentError(f"no valid rule after {max_attempts} attempts")


# ------------------------------------------------------------------ manual mode (no API)
def manual_prompt(idea: str) -> str:
    """The translation request as text to paste into a chat, for use without API credits.

    Same instructions and schema as the API request. A chat doesn't enforce the schema, so the reply is
    checked by ``parse_manual_reply`` exactly as an API reply is.
    """
    schema = json.dumps(output_schema(), indent=1)
    return (
        f"{SYSTEM_TRANSLATE}\n\nIdea:\n{idea}\n\n"
        "Reply with ONE JSON object and nothing else (no code fence, no commentary). It must match this "
        f"JSON schema, with null for every field the rule doesn't use:\n\n{schema}\n"
    )


def _strip_fence(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
        t = t.rsplit("```", 1)[0]
    return t.strip()


def parse_manual_reply(idea: str, text: str) -> Translation:
    """Check a reply pasted by hand. An invalid one is an AgentError whose message can be pasted back."""
    try:
        out = json.loads(_strip_fence(text))
    except json.JSONDecodeError as e:
        raise AgentError(f"the reply isn't valid JSON ({e}). Ask the chat for only the JSON object.") from e
    try:
        ok, diffs, rule = _check_reply(out)
    except (RuleError, KeyError, TypeError) as e:
        raise AgentError(f"that rule is invalid: {e}. Paste this error back into the chat and ask again.") from e
    if not ok or rule is None:
        return Translation(idea, False, diffs, None, None, 1, source="manual")
    return Translation(idea, True, diffs, rule, rule_hash(rule), 1, source="manual")


def comment_prompt(rule: dict[str, Any], discovery_payload: dict[str, Any], verdict: str) -> str:
    """The commentary request as text to paste into a chat. Same allowlisted inputs as ``comment``."""
    return f"{SYSTEM_COMMENT}\n\n{_comment_body(rule, discovery_payload, verdict)}\n"


# The only parts of a discovery payload the model may see. Leaves out the data file's path and the engine
# version, which say nothing about the result and may be private.
COMMENT_FIELDS = (
    "window",
    "metric",
    "summary",
    "gross_summary",
    "baselines",
    "by_year",
    "cost_points",
    "data_warnings",
)


def comment(rule: dict[str, Any], discovery_payload: dict[str, Any], verdict: str, client: Client | None = None) -> str:
    """Commentary on one discovery run. Gets an allowlisted part of that run's payload: never confirmation."""
    client = client or default_client()
    body = _comment_body(rule, discovery_payload, verdict)
    resp = _request(client, SYSTEM_COMMENT, [{"role": "user", "content": body}], "medium")
    return _text(resp).strip()


def _comment_body(rule: dict[str, Any], discovery_payload: dict[str, Any], verdict: str) -> str:
    shown = {k: discovery_payload[k] for k in COMMENT_FIELDS if k in discovery_payload}
    return json.dumps({"rule": rule, "verdict": verdict, "discovery": shown}, indent=1, default=str)


# ------------------------------------------------------------------ rule files
def _toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int | float):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)  # JSON string escapes are valid TOML basic strings
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{k} = {_toml_value(x)}" for k, x in v.items()) + " }"
    raise TypeError(f"can't write {v!r} to TOML")


def to_toml(rule: dict[str, Any], idea: str = "") -> str:
    """Write a normalized rule as a rule file. ``load_rule`` on the result gives back the same hash."""
    lines = ["# Rule file written by the edge-or-noise agent. Once locked, any change is a new trial."]
    printable = "".join(c if c.isprintable() or c == "\n" else " " for c in idea.strip())
    lines += [f"# Idea: {line}" for line in printable.splitlines()]
    for section in ("meta", "signal", "exit"):
        lines += ["", f"[{section}]"]
        lines += [f"{k} = {_toml_value(v)}" for k, v in rule[section].items()]
    return "\n".join(lines) + "\n"


def write_rule(rule: dict[str, Any], directory: str | Path, idea: str = "") -> Path:
    # The name comes from the model: keep it to safe characters so it can't escape the directory.
    slug = re.sub(r"[^a-z0-9]+", "-", rule["meta"]["name"].lower()).strip("-")[:60] or "rule"
    path = Path(directory) / f"{slug}-{rule_hash(rule)[:8]}.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(to_toml(rule, idea), encoding="utf-8")
    return path
