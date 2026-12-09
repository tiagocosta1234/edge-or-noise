"""The agent layer: plain-English idea -> rule file, and commentary on a discovery run.

The model never decides what runs. It has two jobs, each a single request with no tools:

1. ``translate``: turn an idea into a rule. It sees the idea and the rule format, and **no market
   data and no results**. Its output is checked by ``rules.normalize``. If the idea can't be
   expressed exactly, it must say so, and nothing is locked. It must never quietly approximate.
2. ``comment``: explain a finished discovery run. It sees that run's logged summary only, never
   confirmation results, and the pass/fail verdict is printed by code, not by the model.

``confirm`` is not reachable from here: a human runs it.

The model runs in one of three places, and the lock entry records which:

- ``OllamaBackend``: a model on this machine under Ollama. Free, nothing leaves the machine.
- ``AnthropicBackend``: Claude through the API. The ``anthropic`` package is an optional extra
  (``pip install -e ".[agent]"``), imported lazily so the runner, the tests and CI need neither the
  network nor a key.
- manual: a prompt file pasted into any chat, and the reply pasted back (``manual_prompt``).
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from collections.abc import Callable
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
    "range_start": "string",
    "range_end": "string",
    "entry_until": "string",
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
signal.type "opening_range_breakout": the range is the high and low of the bars starting from
  range_start up to (not including) range_end. From range_end up to (not including) entry_until, the
  first 1-minute bar that closes above the range high -> long, below the range low -> short; entry is at
  the open of the next bar. At most one trade a day; no break before entry_until -> no trade. entry_until
  is the time the entry window ends, written as that time: the bar starting at entry_until is already
  outside the window, so don't subtract a minute. The anchor is the range's
  opposite edge (the low for a long, the high for a short). Fields: range_start, range_end, entry_until.
signal.direction: "both", or "long"/"short" to take only that trade side (after any fade). For a breakout,
  "long" or "short" watches only that side of the range.
exit.time: leave at the close of the last bar at or before this time (same day).
exit.stop.type:
  "none"
  "points": a fixed distance in price points (field: points)
  "range_fraction": fraction x the average regular-session high-low range of the previous
     lookback_days sessions, today excluded (fields: fraction, lookback_days)
  "anchor": the stop distance is |entry - anchor|, placed on the losing side of the entry (for a fade
     of a gap, that is the gap's size beyond the entry, and a 1R target is the prior close; for a
     breakout, the stop sits at the range's opposite edge)
exit.target.type: "none", or "r_multiple" (field: r), a target r times the stop distance. Needs a stop.
Unused fields must be null.

That is the whole language. There are no indicators, no prior-day highs or lows, no candle closes on
other timeframes, no pullback or retest entries, no other filters and no position sizing. The only
opening-range logic is the breakout above."""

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
- Ideas often give a stop or target as a price level, or as a distance from some other price. Before
  deciding it can't be expressed, work out each one as a distance from the entry and check whether a
  stop type above gives that distance. A target at the anchor price is r_multiple with r = 1 and an
  "anchor" stop, which is possible only when the anchor is on the profit side of the entry, as in a
  fade; the stop is then the same distance on the other side of the entry. A target as far from the
  entry as the stop is r = 1.
- When an idea gives a stop as a distance but doesn't say which price it is measured from, measure it
  from the entry and say so in differences_from_idea.
- meta.name: short kebab-case. meta.hypothesis: one sentence on why the idea might work."""

SYSTEM_COMMENT = """\
You comment on one discovery run of a trading rule for the person who proposed it. The pass/fail
verdict has already been decided by code; don't restate it as your own judgement or soften it.
In at most 120 words, plain prose: say what the numbers show (net vs gross, the two baselines, how
stable it is across years) and whether costs or one year carry the result. Don't suggest parameter
changes: every new variant is a new trial and raises the bar for all of them.
Take every number and comparison from "facts", which code computed from the run. Quote numbers with
the unit they're given in. Never convert units, never write R or bp as a percentage, and don't
average years yourself."""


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


# ------------------------------------------------------------------ backends
@dataclass
class Reply:
    text: str
    request_id: str
    model: str
    assistant_content: Any  # what goes back into the conversation when a rule is sent back for a fix


class Backend(Protocol):
    """Where the model runs. ``source`` goes into the lock entry's provenance."""

    source: str

    def chat(self, system: str, messages: list[dict[str, Any]], effort: str, schema: Any = None) -> Reply: ...


class AnthropicBackend:
    """Claude through the Anthropic API (needs credits)."""

    source = "api"

    def __init__(self, client: Client | None = None) -> None:
        self.client = client or default_client()

    def chat(self, system: str, messages: list[dict[str, Any]], effort: str, schema: Any = None) -> Reply:
        resp = _request(self.client, system, messages, effort, schema)
        rid = str(getattr(resp, "_request_id", None) or "")
        return Reply(_text(resp), rid, str(getattr(resp, "model", None) or ""), resp.content)


DEFAULT_LOCAL_MODEL = "qwen3:30b-a3b"
LOCAL_TIMEOUT_S = 1800  # a large model on a CPU can take minutes per reply


def ollama_url() -> str:
    host = os.environ.get("OLLAMA_HOST", "").strip() or "127.0.0.1:11434"
    if host.startswith("0.0.0.0"):  # a bind address, not one to connect to
        host = "127.0.0.1" + host[len("0.0.0.0") :]
    return (host if "://" in host else f"http://{host}").rstrip("/")


Post = Callable[[str, dict[str, Any] | None], dict[str, Any]]


def _http(url: str, body: dict[str, Any] | None) -> dict[str, Any]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=LOCAL_TIMEOUT_S) as r:
        return cast(dict[str, Any], json.loads(r.read().decode("utf-8")))


class OllamaBackend:
    """A model running on this machine under Ollama (https://ollama.com). Free, and nothing leaves the machine.

    The reply is constrained to the same JSON schema as the API's. Temperature 0 and a fixed seed make
    a rerun give the same rule, and the model's digest goes into the lock entry, so the exact weights
    that wrote a rule are on record.
    """

    source = "local"

    def __init__(self, model: str = DEFAULT_LOCAL_MODEL, url: str | None = None, post: Post | None = None) -> None:
        self.model = model
        self.url = url or ollama_url()
        self._post = post or _http
        self._digest: str | None = None

    def _call(self, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        try:
            return self._post(self.url + path, body)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise AgentError(f"Ollama has no model {self.model!r}. Get it with: ollama pull {self.model}") from e
            raise AgentError(f"Ollama error {e.code} at {self.url}{path}") from e
        except (urllib.error.URLError, OSError) as e:
            raise AgentError(
                f"couldn't reach Ollama at {self.url}. Start it (open Ollama, or run `ollama serve`)"
            ) from e

    def digest(self) -> str:
        if self._digest is None:
            tags = self._call("/api/tags", None).get("models", [])
            names = {self.model, f"{self.model}:latest"}
            found = [m.get("digest", "") for m in tags if m.get("name") in names or m.get("model") in names]
            if not found:
                raise AgentError(f"Ollama has no model {self.model!r}. Get it with: ollama pull {self.model}")
            self._digest = str(found[0])
        return self._digest

    def chat(self, system: str, messages: list[dict[str, Any]], effort: str, schema: Any = None) -> Reply:
        self.digest()  # fail early, with a clear message, if the model isn't there
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "stream": False,
            "options": {"temperature": 0, "seed": 0, "num_ctx": 16384},
        }
        if schema is not None:
            body["format"] = schema
        out = self._call("/api/chat", body)
        if out.get("done_reason") == "length":
            raise AgentError("the local model's reply was cut off (context or length limit)")
        text = str(out.get("message", {}).get("content", ""))
        return Reply(text, "", str(out.get("model", self.model)), text)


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
    source: str = "api"  # "api"; "local" for a model on this machine; "manual" for a reply pasted by hand
    model_digest: str = ""  # local only: the exact weights that answered

    def provenance(self) -> dict[str, Any]:
        """What goes into the lock entry: the idea, the model's caveats, and how the rule was produced."""
        if self.source == "local":
            return {
                "idea": self.idea,
                "differences_from_idea": self.differences,
                "source": "local",
                "runtime": "ollama",
                "model": self.served_by[-1] if self.served_by else "",
                "model_digest": self.model_digest,
                "attempts": self.attempts,
            }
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


def translate(
    idea: str, client: Client | None = None, max_attempts: int = MAX_ATTEMPTS, backend: Backend | None = None
) -> Translation:
    """Idea -> rule. The request holds the idea and the rule format only: no data, no results.

    ``backend`` is where the model runs; by default Claude through the API (with ``client``).
    """
    backend = backend or AnthropicBackend(client)
    digest = backend.digest() if isinstance(backend, OllamaBackend) else ""
    messages: list[dict[str, Any]] = [{"role": "user", "content": f"Idea:\n{idea}"}]
    ids: list[str] = []
    models: list[str] = []

    def result(ok: bool, diffs: list[str], rule: dict[str, Any] | None, attempt: int) -> Translation:
        h = rule_hash(rule) if rule is not None else None
        return Translation(idea, ok, diffs, rule, h, attempt, ids, models, backend.source, digest)

    for attempt in range(1, max_attempts + 1):
        reply = backend.chat(SYSTEM_TRANSLATE, messages, "high", output_schema())
        ids.append(reply.request_id)
        models.append(reply.model)
        try:
            out = json.loads(_strip_fence(reply.text))
        except json.JSONDecodeError as e:
            raise AgentError(f"the model's reply wasn't valid JSON: {e}") from e
        try:
            ok, diffs, rule = _check_reply(out)
        except (RuleError, KeyError, TypeError) as e:
            messages += [
                {"role": "assistant", "content": reply.assistant_content},
                {"role": "user", "content": f"That rule is invalid: {e}. Return a corrected one."},
            ]
            continue
        if not ok or rule is None:
            return result(False, diffs, None, attempt)
        return result(True, diffs, rule, attempt)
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


def comment(
    rule: dict[str, Any],
    discovery_payload: dict[str, Any],
    verdict: str,
    client: Client | None = None,
    backend: Backend | None = None,
) -> str:
    """Commentary on one discovery run. Gets an allowlisted part of that run's payload: never confirmation."""
    backend = backend or AnthropicBackend(client)
    body = _comment_body(rule, discovery_payload, verdict)
    return backend.chat(SYSTEM_COMMENT, [{"role": "user", "content": body}], "medium").text.strip()


def _comment_body(rule: dict[str, Any], discovery_payload: dict[str, Any], verdict: str) -> str:
    shown = {k: discovery_payload[k] for k in COMMENT_FIELDS if k in discovery_payload}
    body = {"rule": rule, "verdict": verdict, "facts": comment_facts(shown), "discovery": shown}
    return json.dumps(body, indent=1, default=str)


UNITS = {
    "R": "R: profit per trade in multiples of that trade's stop distance. Not a percentage.",
    "bp": "bp: basis points of the entry price (1 bp = 0.01%).",
}


def comment_facts(shown: dict[str, Any]) -> dict[str, Any]:
    """Every number the commentary may quote, labelled with its unit, and every comparison, made by code.

    A small local model misread units and flipped a baseline comparison in the six-idea demo, so the model
    gets these ready-made instead of working them out (see demo/RESULTS.md).
    """
    unit = str(shown.get("metric", ""))
    digits = 4 if unit == "R" else 2

    def num(x: float) -> str:
        return f"{x:+.{digits}f} {unit}"

    facts: dict[str, Any] = {"unit": UNITS.get(unit, unit)}
    net, gross = shown.get("summary") or {}, shown.get("gross_summary") or {}
    if net.get("n"):
        facts["net"] = f"mean {num(net['mean'])}, t {net['t']:+.2f}, n {net['n']}"
    if gross.get("n"):
        facts["gross"] = f"mean {num(gross['mean'])}, t {gross['t']:+.2f}"
        if net.get("n"):
            facts["costs"] = f"average cost per trade {num(gross['mean'] - net['mean'])}"
    if net.get("n"):
        vs = {}
        for name, b in (shown.get("baselines") or {}).items():
            if b.get("n"):
                side = "above" if net["mean"] > b["mean"] else "not above"
                vs[name] = f"net mean {num(net['mean'])} is {side} the {name} mean {num(b['mean'])}"
        facts["net_vs_baselines"] = vs
    years = {y: v for y, v in (shown.get("by_year") or {}).items() if v.get("n")}
    if years:
        facts["years"] = {y: f"mean {num(v['mean'])}, n {v['n']}" for y, v in years.items()}
        up = sorted(y for y, v in years.items() if v["mean"] > 0)
        facts["positive_years"] = f"{len(up)} of {len(years)}" + (f": {', '.join(up)}" if up else "")
    return facts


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
