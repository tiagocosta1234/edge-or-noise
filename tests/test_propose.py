"""v0.3 propose: what the model is allowed to see about past trials (docs/v0.3-propose.md)."""

from __future__ import annotations

import json
from typing import Any

from edge_or_noise.propose import history
from edge_or_noise.rules import normalize, rule_hash
from edge_or_noise.trials import TrialLog

# A value that appears only in confirmation payloads, so a leak can be spotted anywhere in the output.
SECRET = 987.654321


def _rule(entry_time: str) -> dict[str, Any]:
    return normalize(
        {
            "signal": {
                "type": "direction_vs_prior_close",
                "signal_time": "09:30",
                "entry_time": entry_time,
                "fade": True,
                "min_move_pct": 0.3,
            },
            "exit": {"time": "15:59"},
        }
    )


def _payload(mean: float, t: float) -> dict[str, Any]:
    return {
        "window": ["2020-01-01", "2023-12-31"],
        "metric": "bps",
        "summary": {"n": 400, "mean": mean, "t": t, "win_pct": 52.0},
        "gross_summary": {"n": 400, "mean": mean + 1, "t": t, "win_pct": 53.0},
        "by_year": {"2020": {"n": 100, "mean": mean, "t": 1.0, "win_pct": 51.0}},
        "baselines": {
            "always_long": {"n": 400, "mean": 0.0, "t": 0.1, "win_pct": 50.0},
            "random_days": {"n": 400, "mean": 0.0, "t": 0.0, "win_pct": 50.0},
        },
        "cost_points": 0.5,
        "engine": "test",
        "data": {"bytes": 123, "sha256": "f" * 64},
        "data_warnings": [],
    }


def _log(tmp_path: Any) -> tuple[TrialLog, str, str, str]:
    log = TrialLog(tmp_path / "trials.jsonl")
    a, b, c = _rule("09:30"), _rule("09:31"), _rule("09:32")
    ha, hb, hc = rule_hash(a), rule_hash(b), rule_hash(c)
    log.lock(a, ha, provenance={"idea": "fade the open gap", "source": "local"})
    log.append("discovery", ha, _payload(mean=5.0, t=4.0))
    conf = _payload(mean=SECRET, t=SECRET)
    log.append("confirmation", ha, conf)
    log.lock(b, hb)
    log.append("discovery", hb, _payload(mean=0.5, t=0.8))
    log.lock(c, hc)  # locked, never run
    return log, ha, hb, hc


def test_history_never_shows_confirmation_results(tmp_path):
    # Honesty rule 3: the confirmation period is a one-time test; the model must never learn from it.
    log, *_ = _log(tmp_path)
    out = json.dumps(history(log, alpha=0.05, prior_trials=0, margin=0.0))
    assert str(SECRET) not in out
    assert "confirm" not in out.lower()


def test_history_keeps_only_summary_fields(tmp_path):
    # Honesty rule 7: rules and summary statistics only; no data fingerprint, by-year split or costs.
    log, *_ = _log(tmp_path)
    out = json.dumps(history(log, alpha=0.05, prior_trials=0, margin=0.0))
    for leak in ("sha256", "by_year", "gross_summary", "cost_points", "data_warnings", "engine"):
        assert leak not in out


def test_history_lists_every_locked_rule_with_its_verdict(tmp_path):
    log, ha, hb, hc = _log(tmp_path)
    h = history(log, alpha=0.05, prior_trials=2, margin=0.0)
    assert h["trials"] == 5  # 3 locked here + 2 tried before this log
    assert h["bar_t"] == round(log.bar(0.05, 2), 3)
    by = {x["rule_hash"]: x for x in h["tried"]}
    assert set(by) == {ha[:12], hb[:12], hc[:12]}
    assert by[ha[:12]]["idea"] == "fade the open gap"
    assert by[ha[:12]]["verdict"].startswith("passes discovery")
    assert by[hb[:12]]["verdict"].startswith("fails discovery")
    assert by[hc[:12]]["discovery"] is None
    assert by[hc[:12]]["verdict"] == "locked, not run yet"


def test_history_verdict_uses_the_current_bar(tmp_path):
    # A t of 4.0 passes with 3 trials but not once the count is huge: proposals raise the bar for everyone.
    log, ha, *_ = _log(tmp_path)
    h = history(log, alpha=0.05, prior_trials=10**9, margin=0.0)
    assert next(x for x in h["tried"] if x["rule_hash"] == ha[:12])["verdict"].startswith("fails discovery")


def test_history_of_an_empty_log(tmp_path):
    h = history(TrialLog(tmp_path / "none.jsonl"), alpha=0.05, prior_trials=0, margin=0.0)
    assert h == {"trials": 0, "bar_t": round(TrialLog(tmp_path / "x").bar(0.05), 3), "tried": []}


# ------------------------------------------------------------------ the model call
import pytest  # noqa: E402

from edge_or_noise.agent import AgentError, Reply  # noqa: E402
from edge_or_noise.propose import MAX_N, SYSTEM_PROPOSE, propose_ideas, propose_prompt_sha256  # noqa: E402


class RecordingBackend:
    """A scripted model that keeps everything it was sent, so a test can check what left the machine."""

    source = "local"

    def __init__(self, text: str) -> None:
        self.text = text
        self.sent: list[tuple[str, list[dict[str, Any]], Any]] = []

    def chat(self, system, messages, effort, schema=None):
        self.sent.append((system, messages, schema))
        return Reply(self.text, "", "fake-model", self.text)


def _ideas(k: int, draws_on: list[str] | None = None) -> str:
    return json.dumps(
        {"ideas": [{"idea": f"idea {i}", "why": f"because {i}", "draws_on": draws_on or []} for i in range(k)]}
    )


def test_propose_never_sends_confirmation_results(tmp_path):
    # Rule 3, checked on what is actually sent to the model, not just on what history() returns.
    log, *_ = _log(tmp_path)
    be = RecordingBackend(_ideas(1))
    propose_ideas(be, history(log, alpha=0.05, prior_trials=0, margin=0.0), n=3)
    system, messages, _ = be.sent[0]
    sent = system + json.dumps(messages)
    assert str(SECRET) not in sent
    assert "confirmation" not in json.dumps(messages).lower()
    for leak in ("sha256", "by_year", "gross_summary", "cost_points"):
        assert leak not in json.dumps(messages)


@pytest.mark.parametrize("n", [0, -1, MAX_N + 1])
def test_propose_refuses_n_outside_the_cap(tmp_path, n):
    # Rule 5: at most MAX_N ideas a session. Checked before any call to the model.
    be = RecordingBackend(_ideas(1))
    with pytest.raises(ValueError):
        propose_ideas(be, history(TrialLog(tmp_path / "t.jsonl"), 0.05, 0, 0.0), n=n)
    assert be.sent == []


def test_propose_keeps_only_n_ideas_and_counts_the_rest(tmp_path):
    # Not every Ollama version enforces maxItems; the cap is enforced in code anyway.
    be = RecordingBackend(_ideas(7))
    p = propose_ideas(be, history(TrialLog(tmp_path / "t.jsonl"), 0.05, 0, 0.0), n=3)
    assert [i.idea for i in p.ideas] == ["idea 0", "idea 1", "idea 2"]
    assert p.dropped == 4
    assert be.sent[0][2]["properties"]["ideas"]["maxItems"] == 3


def test_propose_records_where_the_ideas_came_from(tmp_path):
    # Rule 6: provenance for every lock that comes from propose.
    log, ha, *_ = _log(tmp_path)
    h = history(log, alpha=0.05, prior_trials=0, margin=0.0)
    be = RecordingBackend(_ideas(2, draws_on=[ha, "deadbeef0000"]))
    p = propose_ideas(be, h, n=2, session_id="s1")
    assert p.prompt_sha256 == propose_prompt_sha256() and len(p.prompt_sha256) == 64
    assert (p.source, p.model, p.session_id) == ("local", "fake-model", "s1")
    assert (p.trials_before, p.bar_t_before) == (h["trials"], h["bar_t"])
    assert p.ideas[0].draws_on == [ha[:12], "deadbeef0000"]
    assert p.unknown_refs == ["deadbeef0000"]
    prov = p.provenance(0)
    assert prov["source"] == "propose" and prov["backend"] == "local"
    assert prov["why"] == "because 0" and prov["session_id"] == "s1"


def test_propose_may_return_no_ideas(tmp_path):
    p = propose_ideas(RecordingBackend(_ideas(0)), history(TrialLog(tmp_path / "t.jsonl"), 0.05, 0, 0.0), n=3)
    assert p.ideas == [] and p.dropped == 0


@pytest.mark.parametrize("text", ["not json", "[]", '{"ideas": "x"}', '{"ideas": [{"idea": " "}]}'])
def test_propose_rejects_a_bad_reply(tmp_path, text):
    with pytest.raises(AgentError):
        propose_ideas(RecordingBackend(text), history(TrialLog(tmp_path / "t.jsonl"), 0.05, 0, 0.0), n=2)


def test_propose_prompt_has_the_rule_language_and_no_data():
    from edge_or_noise.agent import RULE_FORMAT_DOC

    assert RULE_FORMAT_DOC in SYSTEM_PROPOSE
    assert "plain English" in SYSTEM_PROPOSE


# ------------------------------------------------------------------ from ideas to locks
from edge_or_noise.agent import Translation  # noqa: E402
from edge_or_noise.propose import Idea, Proposal, lock_proposals, near_duplicate_of  # noqa: E402


def _orb() -> dict[str, Any]:
    return normalize(
        {
            "signal": {
                "type": "opening_range_breakout",
                "range_start": "09:30",
                "range_end": "09:45",
                "entry_until": "11:00",
            },
            "exit": {"time": "15:59", "stop": {"type": "anchor"}},
        }
    )


def _tr(idea: str, rule: dict[str, Any] | None, diffs: list[str] | None = None) -> Translation:
    h = rule_hash(rule) if rule is not None else None
    return Translation(idea, rule is not None, diffs or [], rule, h, 1, [""], ["fake-model"], "local", "sha256:abc")


def _proposal(*ideas: str) -> Proposal:
    return Proposal(
        ideas=[Idea(t, f"why {t}", []) for t in ideas],
        asked=len(ideas),
        dropped=0,
        source="local",
        model="fake-model",
        model_digest="sha256:abc",
        prompt_sha256=propose_prompt_sha256(),
        session_id="s1",
        trials_before=0,
        bar_t_before=0.0,
    )


class Translator:
    """Maps idea text to a scripted rule, and records every text it was given."""

    def __init__(self, rules: dict[str, dict[str, Any] | None]) -> None:
        self.rules = rules
        self.seen: list[str] = []

    def __call__(self, idea: str) -> Translation:
        self.seen.append(idea)
        return _tr(idea, self.rules[idea])


def _run(tmp_path, log, rules, answers=None, **kw):
    shown: list[str] = []
    answers = list(answers) if answers is not None else []

    def approve(text: str) -> bool:
        shown.append(text)
        return answers.pop(0) if answers else True

    tr = Translator(rules)
    s = lock_proposals(_proposal(*rules), log, 0.05, 0, tr, approve, tmp_path / "rules", **kw)
    return s, shown, tr


def test_translator_gets_the_idea_text_only(tmp_path):
    # The translation eval was scored on idea-only input: the model's reason must not reach the translator.
    log = TrialLog(tmp_path / "t.jsonl")
    _, _, tr = _run(tmp_path, log, {"breakout of the first 15 minutes": _orb()})
    assert tr.seen == ["breakout of the first 15 minutes"]


def test_lock_shows_the_bar_before_and_counts_a_trial(tmp_path):
    # Rules 1 and 2: the bar is shown before the person approves, and a lock is a trial.
    log = TrialLog(tmp_path / "t.jsonl")
    log.lock(_rule("09:30"), rule_hash(_rule("09:30")))
    s, shown, _ = _run(tmp_path, log, {"orb": _orb()})
    bar_1, bar_2 = TrialLog(tmp_path / "x").bar(0.05, 1), TrialLog(tmp_path / "x").bar(0.05, 2)
    assert len(shown) == 1
    assert f"Bar now t {bar_1:.2f}, after this lock t {bar_2:.2f}" in shown[0]
    assert "Trials 1 -> 2" in shown[0]
    assert (s.trials_before, s.trials_after) == (1, 2)
    assert s.bar_after > s.bar_before
    assert "locked 1 new trial: 1 -> 2" in s.summary()
    assert [o.status for o in s.outcomes] == ["locked"]


def test_a_declined_idea_is_not_a_trial(tmp_path):
    log = TrialLog(tmp_path / "t.jsonl")
    s, shown, _ = _run(tmp_path, log, {"orb": _orb()}, answers=[False])
    assert [o.status for o in s.outcomes] == ["declined"] and len(shown) == 1
    assert log.n_trials() == 0 and s.trials_after == s.trials_before
    assert s.outcomes[0].rule_path is not None and s.outcomes[0].rule_path.exists()  # kept to edit by hand


def test_lock_keeps_both_provenances(tmp_path):
    # Rule 6: the translator's record and the propose record, side by side.
    log = TrialLog(tmp_path / "t.jsonl")
    _run(tmp_path, log, {"orb": _orb()})
    prov = log.of_kind("lock")[0]["payload"]["provenance"]
    assert prov["source"] == "local" and prov["model_digest"] == "sha256:abc" and prov["idea"] == "orb"
    p = prov["propose"]
    assert p["source"] == "propose" and p["session_id"] == "s1" and p["approved"] == "asked"
    assert p["prompt_sha256"] == propose_prompt_sha256() and p["why"] == "why orb"


def test_yes_flag_is_recorded(tmp_path):
    log = TrialLog(tmp_path / "t.jsonl")
    s, shown, _ = _run(tmp_path, log, {"orb": _orb()}, answers=[False], auto_yes=True)
    assert len(shown) == 1 and "Bar now t" in shown[0]  # rule 2 holds with --yes too
    assert s.outcomes[0].status == "locked"
    assert log.of_kind("lock")[0]["payload"]["provenance"]["propose"]["approved"] == "--yes"


def test_not_expressible_is_never_locked(tmp_path):
    log = TrialLog(tmp_path / "t.jsonl")
    s, shown, _ = _run(tmp_path, log, {"buy when RSI is low": None})
    assert [o.status for o in s.outcomes] == ["not expressible"] and shown == [] and log.n_trials() == 0


def test_exact_duplicate_is_skipped(tmp_path):
    log = TrialLog(tmp_path / "t.jsonl")
    log.lock(_orb(), rule_hash(_orb()))
    s, shown, _ = _run(tmp_path, log, {"orb again": _orb()})
    assert [o.status for o in s.outcomes] == ["duplicate"] and shown == [] and log.n_trials() == 1


def test_near_duplicate_is_blocked(tmp_path):
    # Rule 4: same mechanism, only a time moved. The classic overfitting move.
    log = TrialLog(tmp_path / "t.jsonl")
    ha = rule_hash(_rule("09:30"))
    log.lock(_rule("09:30"), ha)
    s, shown, _ = _run(tmp_path, log, {"fade the gap a bit later": _rule("09:40")})
    assert [o.status for o in s.outcomes] == ["near duplicate"] and shown == []
    assert s.outcomes[0].similar_to == ha and log.n_trials() == 1


def test_near_duplicate_with_allow_near_is_shown_and_counts(tmp_path):
    log = TrialLog(tmp_path / "t.jsonl")
    ha = rule_hash(_rule("09:30"))
    log.lock(_rule("09:30"), ha)
    s, shown, _ = _run(tmp_path, log, {"later": _rule("09:40")}, allow_near=True)
    assert "Near-duplicate of locked rule " + ha[:12] in shown[0]
    assert s.outcomes[0].status == "locked" and log.n_trials() == 2
    assert log.of_kind("lock")[-1]["payload"]["provenance"]["propose"]["near_duplicate_of"] == ha


def test_near_duplicate_detection(tmp_path):
    log = TrialLog(tmp_path / "t.jsonl")
    log.lock(_rule("09:30"), rule_hash(_rule("09:30")))
    assert near_duplicate_of(_rule("09:45"), log) == rule_hash(_rule("09:30"))
    assert near_duplicate_of(_orb(), log) is None  # a different signal type is a different mechanism
    r = _rule("09:30")
    not_fade = normalize({"signal": {**r["signal"], "fade": False}, "exit": r["exit"]})
    assert near_duplicate_of(not_fade, log) is None  # direction flipped: a different idea, not a tweak


def test_a_rule_that_cant_run_is_never_locked(tmp_path):
    # A lock is a trial; a rule this config can't test must not become one.
    log = TrialLog(tmp_path / "t.jsonl")
    shown: list[str] = []
    s = lock_proposals(
        _proposal("fade the gap"),
        log,
        0.05,
        0,
        Translator({"fade the gap": _rule("09:30")}),
        lambda t: shown.append(t) or True,
        tmp_path / "rules",
        cant_run=lambda rule: "needs market.roll_calendar",
    )
    assert [o.status for o in s.outcomes] == ["can't run"] and s.outcomes[0].differences == [
        "needs market.roll_calendar"
    ]
    assert shown == [] and log.n_trials() == 0
