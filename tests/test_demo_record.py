"""The committed six-idea demo record (demo/) stays consistent: no market data needed.

The demo was run once, on 6 Dec 2026, and one propose session followed on 10 Dec 2026 (see
demo/RESULTS.md). These tests check that what's committed hangs together: the trial log's chain is
intact and pinned to the demo's config, every lock matches a committed rule file, and every lock was
translated by the pre-registered local model.
"""

import json
from pathlib import Path

import pytest

from edge_or_noise.config import config_hash, load_config
from edge_or_noise.rules import load_rule, rule_hash
from edge_or_noise.trials import TrialLog

DEMO = Path(__file__).parents[1] / "demo"
LOG = DEMO / "demo-trials.jsonl"
DIGEST = "ad815644918f0eaab341c12b67837cc6dd4562342cdaf118f83d5d554cb37226"


@pytest.fixture(scope="module")
def entries():
    return [json.loads(line) for line in LOG.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_chain_verifies():
    TrialLog(LOG).verify()


def test_log_is_pinned_to_the_demo_config(entries):
    assert entries[0]["kind"] == "init"
    cfg = load_config(DEMO / "edge.example.toml")
    assert entries[0]["payload"]["config_hash"] == config_hash(cfg)


def test_three_locks_each_followed_by_its_discovery_run(entries):
    six_idea = entries[1:7]
    assert [e["kind"] for e in six_idea] == ["lock", "discovery"] * 3
    for lock, run in zip(six_idea[0::2], six_idea[1::2], strict=True):
        assert run["rule_hash"] == lock["rule_hash"]


def test_one_propose_session_locked_then_ran_its_two_ideas(entries):
    session = entries[7:]
    assert [e["kind"] for e in session] == ["lock", "lock", "discovery", "discovery"]
    assert [e["rule_hash"] for e in session[2:]] == [e["rule_hash"] for e in session[:2]]
    for lock in session[:2]:
        p = lock["payload"]["provenance"]["propose"]
        assert (p["source"], p["session_id"], p["approved"]) == ("propose", "55590b98a4f0", "--yes")


def test_every_lock_matches_a_committed_rule_file(entries):
    on_disk = {load_rule(p)[1] for p in (DEMO / "rules").glob("*.toml")}
    locks = [e for e in entries if e["kind"] == "lock"]
    assert {e["rule_hash"] for e in locks} == on_disk
    for e in locks:
        assert rule_hash(e["payload"]["rule"]) == e["rule_hash"]


def test_every_lock_came_from_the_preregistered_local_model(entries):
    for e in entries:
        if e["kind"] == "lock":
            prov = e["payload"]["provenance"]
            assert (prov["source"], prov["model"], prov["model_digest"]) == ("local", "qwen3:30b-a3b", DIGEST)


def test_no_confirmation_was_run(entries):
    assert all(e["kind"] in {"init", "lock", "discovery"} for e in entries)
