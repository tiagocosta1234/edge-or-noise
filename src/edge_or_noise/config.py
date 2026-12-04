"""Project configuration (edge.toml). Holds the discovery/confirmation split, so rule files can't move it."""

from __future__ import annotations

import hashlib
import json
import tomllib
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path


class ConfigError(ValueError):
    """edge.toml is missing, malformed or inconsistent."""


ROLL_CALENDARS = {"", "none", "expiry_week"}


@dataclass(frozen=True)
class Market:
    symbol: str = "NQ"
    timezone: str = "America/New_York"
    rth_start: str = "09:30"
    rth_end: str = "16:00"
    tick_size: float = 0.25
    cost_points: float = 1.0
    min_rth_bars: int = 380
    # How to find contract rolls in an unadjusted continuous series, for signals that compare prices across
    # sessions: "expiry_week" skips Monday-Friday of the week of the third Friday of Mar/Jun/Sep/Dec,
    # "none" skips nothing (adjusted data, or a deliberate choice). Unset refuses cross-session signals.
    roll_calendar: str = ""

    def __post_init__(self) -> None:
        if self.roll_calendar not in ROLL_CALENDARS:
            raise ConfigError(
                f"market.roll_calendar must be one of {sorted(ROLL_CALENDARS)}, got {self.roll_calendar!r}"
            )


@dataclass(frozen=True)
class Split:
    discovery: tuple[date, date]
    confirmation: tuple[date, date]

    def __post_init__(self) -> None:
        d0, d1 = self.discovery
        c0, c1 = self.confirmation
        if not (d0 <= d1 < c0 <= c1):
            raise ConfigError("split must be: discovery start <= discovery end < confirmation start <= end")


@dataclass(frozen=True)
class Stats:
    alpha: float = 0.05
    baseline_margin: float = 0.0
    random_day_samples: int = 20
    seed: int = 0
    prior_trials: int = 0

    def __post_init__(self) -> None:
        if isinstance(self.prior_trials, bool) or not isinstance(self.prior_trials, int) or self.prior_trials < 0:
            raise ConfigError(f"stats.prior_trials must be a whole number >= 0, got {self.prior_trials!r}")


@dataclass(frozen=True)
class Config:
    data_path: Path
    market: Market
    split: Split
    stats: Stats
    trial_log: Path
    results_dir: Path


def config_hash(cfg: Config) -> str:
    """Hash of everything that decides a result: split, market and stats settings (not file paths).

    The trial log is pinned to this hash. Changing any of these settings needs a new log, so a
    split can't be moved or a bar lowered after the fact.
    """
    body = {
        "split": {
            "discovery": [d.isoformat() for d in cfg.split.discovery],
            "confirmation": [d.isoformat() for d in cfg.split.confirmation],
        },
        "market": asdict(cfg.market),
        "stats": asdict(cfg.stats),
    }
    # Settings added after 0.1.0 are left out while unset, so logs from 0.1.0 keep matching.
    if cfg.stats.prior_trials == 0:
        del body["stats"]["prior_trials"]
    if cfg.market.roll_calendar == "":
        del body["market"]["roll_calendar"]
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _window(pair: list[str]) -> tuple[date, date]:
    if len(pair) != 2:
        raise ConfigError(f"a window needs exactly two dates, got {pair!r}")
    return date.fromisoformat(pair[0]), date.fromisoformat(pair[1])


def load_config(path: str | Path = "edge.toml") -> Config:
    path = Path(path)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: not valid TOML ({e})") from e
    base = path.parent
    try:
        sp = raw["split"]
        paths = raw.get("paths", {})
        return Config(
            data_path=(base / raw["data"]["path"]),
            market=Market(**raw.get("market", {})),
            split=Split(discovery=_window(sp["discovery"]), confirmation=_window(sp["confirmation"])),
            stats=Stats(**raw.get("stats", {})),
            trial_log=base / paths.get("trial_log", "trials.jsonl"),
            results_dir=base / paths.get("results_dir", "results"),
        )
    except ConfigError as e:
        raise ConfigError(f"{path}: {e}") from e
    except KeyError as e:
        raise ConfigError(f"{path}: missing setting {e}") from e
    except (TypeError, ValueError) as e:  # unknown keys in a section, or a malformed date
        raise ConfigError(f"{path}: {e}") from e
