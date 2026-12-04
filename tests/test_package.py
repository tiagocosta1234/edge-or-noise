import tomllib
from pathlib import Path

import edge_or_noise


def test_version():
    assert edge_or_noise.__version__


def test_example_rule_parses():
    path = Path(__file__).parents[1] / "examples" / "rules" / "midday_continuation.toml"
    rule = tomllib.loads(path.read_text(encoding="utf-8"))
    assert rule["signal"]["type"] == "direction_since" and "split" not in rule
