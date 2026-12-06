"""Rule files: parse, fill in defaults, validate, and hash.

The hash covers the *normalized* rule (every default filled in, sorted JSON), so changing any
field, or a default in this file, gives a new hash, and therefore a new trial.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import tomllib
from pathlib import Path
from typing import Any

RULE_FORMAT = 1
SIGNAL_TYPES = {
    "direction_since": {"anchor_time", "entry_time"},
    "direction_vs_prior_close": {"signal_time", "entry_time", "fade", "min_move_pct"},
    "opening_range_breakout": {"range_start", "range_end", "entry_until"},
}
# Signals that compare prices across sessions. They need market.roll_calendar, because a contract roll in
# an unadjusted continuous series looks like a real overnight move.
CROSS_SESSION_TYPES = {"direction_vs_prior_close"}
STOP_TYPES = {"none": set(), "points": {"points"}, "range_fraction": {"fraction", "lookback_days"}, "anchor": set()}
TARGET_TYPES = {"none": set(), "r_multiple": {"r"}}
DIRECTIONS = {"both", "long", "short"}
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

DEFAULTS = {
    "meta": {"name": "", "hypothesis": "", "author": "human"},
    "signal": {"direction": "both"},
    "exit": {"time": "15:59", "stop": {"type": "none"}, "target": {"type": "none"}},
}


class RuleError(ValueError):
    pass


def _merge(defaults: dict[str, Any], given: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(defaults)
    for k, v in given.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _time(value: object, where: str) -> str:
    if not isinstance(value, str) or not _HHMM.match(value):
        raise RuleError(f"{where} must be a time like '09:30', got {value!r}")
    return value


def _typed(block: dict[str, Any], allowed: dict[str, set[str]], where: str) -> dict[str, Any]:
    t = block.get("type")
    if t not in allowed:
        raise RuleError(f"{where}.type must be one of {sorted(allowed)}, got {t!r}")
    extra = set(block) - allowed[t] - {"type"}
    missing = allowed[t] - set(block)
    if extra or missing:
        raise RuleError(f"{where} ({t}): missing {sorted(missing)}, unexpected {sorted(extra)}")
    return block


def normalize(raw: dict[str, Any]) -> dict[str, Any]:
    """Fill in defaults and validate. Returns the canonical rule dict."""
    unknown = set(raw) - {"meta", "signal", "exit"}
    if unknown:
        raise RuleError(f"unknown sections {sorted(unknown)} (market and split belong in edge.toml)")
    for section, allowed in (("meta", {"name", "hypothesis", "author"}), ("exit", {"time", "stop", "target"})):
        extra = set(raw.get(section, {})) - allowed
        if extra:
            raise RuleError(f"unknown keys in [{section}]: {sorted(extra)} (allowed: {sorted(allowed)})")
    rule = _merge(DEFAULTS, raw)
    rule["format"] = RULE_FORMAT

    sig = rule["signal"]
    st = sig.get("type")
    if st not in SIGNAL_TYPES:
        raise RuleError(f"signal.type must be one of {sorted(SIGNAL_TYPES)}, got {st!r}")
    extra = set(sig) - SIGNAL_TYPES[st] - {"type", "direction"}
    missing = SIGNAL_TYPES[st] - set(sig)
    if extra or missing:
        raise RuleError(f"signal ({st}): missing {sorted(missing)}, unexpected {sorted(extra)}")
    if sig["direction"] not in DIRECTIONS:
        raise RuleError(f"signal.direction must be one of {sorted(DIRECTIONS)}")
    if st == "direction_since":
        for k in ("anchor_time", "entry_time"):
            _time(sig[k], f"signal.{k}")
        if not sig["anchor_time"] < sig["entry_time"]:
            raise RuleError("signal.anchor_time must be before signal.entry_time")
    elif st == "opening_range_breakout":
        for k in ("range_start", "range_end", "entry_until"):
            _time(sig[k], f"signal.{k}")
        if not sig["range_start"] < sig["range_end"] <= sig["entry_until"]:
            raise RuleError("signal times must satisfy range_start < range_end <= entry_until")
    else:  # direction_vs_prior_close
        for k in ("signal_time", "entry_time"):
            _time(sig[k], f"signal.{k}")
        if not sig["signal_time"] <= sig["entry_time"]:
            raise RuleError("signal.signal_time must be at or before signal.entry_time")
        if not isinstance(sig["fade"], bool):
            raise RuleError(f"signal.fade must be true or false, got {sig['fade']!r}")
        m = sig["min_move_pct"]
        if isinstance(m, bool) or not isinstance(m, int | float) or not m >= 0:
            raise RuleError(f"signal.min_move_pct must be a number >= 0, got {m!r}")
        sig["min_move_pct"] = float(m)  # 0 and 0.0 must hash the same

    ex = rule["exit"]
    _time(ex["time"], "exit.time")
    last_entry = "entry_until" if st == "opening_range_breakout" else "entry_time"
    if not sig[last_entry] < ex["time"]:
        raise RuleError(f"exit.time must be after signal.{last_entry}")
    stop = _typed(ex["stop"], STOP_TYPES, "exit.stop")
    target = _typed(ex["target"], TARGET_TYPES, "exit.target")
    if stop["type"] == "points" and not stop["points"] > 0:
        raise RuleError("exit.stop.points must be > 0")
    if stop["type"] == "range_fraction":
        if not stop["fraction"] > 0 or int(stop["lookback_days"]) < 1:
            raise RuleError("exit.stop: fraction must be > 0 and lookback_days >= 1")
        stop["lookback_days"] = int(stop["lookback_days"])
    if target["type"] != "none":
        if stop["type"] == "none":
            raise RuleError("an R-multiple target needs a stop")
        if not target["r"] > 0:
            raise RuleError("exit.target.r must be > 0")
    return rule


def rule_hash(rule: dict[str, Any]) -> str:
    canonical = json.dumps(rule, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def load_rule(path: str | Path) -> tuple[dict[str, Any], str]:
    try:
        raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise RuleError(f"{path}: not valid TOML ({e})") from e
    rule = normalize(raw)
    return rule, rule_hash(rule)


def has_stop(rule: dict[str, Any]) -> bool:
    return bool(rule["exit"]["stop"]["type"] != "none")
