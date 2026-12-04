"""Append-only, hash-chained trial log (JSON lines).

Every lock and every run is an entry. Each entry stores the hash of the previous one, so
editing, reordering or deleting entries is detectable with ``verify()``. The exception is
deleting entries from the *end*: catching that needs an external anchor, i.e. the count and
latest hash from ``head()`` recorded somewhere else (a commit, a public post).

Entry kinds: ``init`` (pins the log to a config hash), ``lock``, ``discovery``, ``confirmation``.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from statistics import NormalDist
from typing import Any

GENESIS = "0" * 64


class LogError(RuntimeError):
    pass


def _entry_hash(entry: dict[str, Any]) -> str:
    body = {k: v for k, v in entry.items() if k != "entry_hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class TrialLog:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    # ------------------------------------------------------------ reading
    def entries(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        with self.path.open(encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def verify(self) -> None:
        """Raise LogError if the chain is broken (edited, deleted or reordered entries)."""
        prev = GENESIS
        for i, e in enumerate(self.entries()):
            if e.get("seq") != i:
                raise LogError(f"entry {i}: sequence number {e.get('seq')} (deleted or reordered entries)")
            if e.get("prev_hash") != prev:
                raise LogError(f"entry {i}: broken chain (an earlier entry was changed or removed)")
            if _entry_hash(e) != e.get("entry_hash"):
                raise LogError(f"entry {i}: contents were edited")
            prev = e["entry_hash"]

    def config_hash(self) -> str | None:
        init = self.of_kind("init")
        return init[0]["payload"]["config_hash"] if init else None

    def pin_config(self, config_hash: str) -> None:
        """Pin a new log to a config, or refuse if the log belongs to a different config."""
        current = self.config_hash()
        if current is None:
            if self.entries():
                raise LogError("log has entries but no init entry; start a new log")
            self.append("init", "", {"config_hash": config_hash})
        elif current != config_hash:
            raise LogError(
                "edge.toml changed since this log was started (split, market or stats settings). "
                "Results under different settings aren't comparable: restore the settings or start a new log."
            )

    def head(self) -> tuple[int, str]:
        """(entry count, latest entry hash). Publish or commit these to make a truncated tail detectable."""
        e = self.entries()
        return len(e), (e[-1]["entry_hash"] if e else GENESIS)

    def of_kind(self, kind: str, rule_hash: str | None = None) -> list[dict[str, Any]]:
        return [e for e in self.entries() if e["kind"] == kind and (rule_hash is None or e["rule_hash"] == rule_hash)]

    def is_locked(self, rule_hash: str) -> bool:
        return bool(self.of_kind("lock", rule_hash))

    def n_trials(self) -> int:
        """Number of distinct locked rules: the multiple-testing count."""
        return len({e["rule_hash"] for e in self.of_kind("lock")})

    def confirmations_served(self) -> int:
        return len(self.of_kind("confirmation")) + len(self.of_kind("reconfirmation"))

    def bar(self, alpha: float, prior_trials: int = 0) -> float:
        """Two-sided Bonferroni critical t for all trials so far (1.96 for 1, 2.39 for 3).

        ``prior_trials`` counts ideas already tried on the same data before this log started.
        """
        n = max(1, self.n_trials() + prior_trials)
        return NormalDist().inv_cdf(1 - alpha / (2 * n))

    # ------------------------------------------------------------ writing
    def append(self, kind: str, rule_hash: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.verify()
        existing = self.entries()
        entry = {
            "seq": len(existing),
            "time": datetime.now(UTC).isoformat(timespec="seconds"),
            "kind": kind,
            "rule_hash": rule_hash,
            "payload": payload,
            "prev_hash": existing[-1]["entry_hash"] if existing else GENESIS,
        }
        entry["entry_hash"] = _entry_hash(entry)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, sort_keys=True) + "\n")
        return entry

    def lock(self, rule: dict[str, Any], rule_hash: str, provenance: dict[str, Any] | None = None) -> dict[str, Any]:
        """Record a rule before any data is loaded. Locking the same rule twice is a no-op.

        ``provenance`` (optional) records where the rule came from, e.g. the agent's idea text and caveats.
        It is not part of the rule, so it doesn't change the hash.
        """
        if self.is_locked(rule_hash):
            return self.of_kind("lock", rule_hash)[0]
        payload: dict[str, Any] = {"rule": rule}
        if provenance is not None:
            payload["provenance"] = provenance
        return self.append("lock", rule_hash, payload)
