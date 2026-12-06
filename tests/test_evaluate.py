"""The translation eval harness, with a scripted fake model: no Ollama, no network."""

import json
from pathlib import Path

import pytest

from edge_or_noise import agent, evaluate
from edge_or_noise.agent import Reply

CASES = Path(__file__).parents[1] / "evals" / "translation" / "cases.toml"


class FakeBackend:
    """Answers each idea from a script: a rule body, "refuse", "garbage" (not JSON) or "invalid" (a bad rule)."""

    source = "local"

    def __init__(self, script):
        self.script = script
        self.calls = 0

    def chat(self, system, messages, effort, schema=None):
        self.calls += 1
        idea = messages[0]["content"].removeprefix("Idea:\n")
        what = self.script[idea]
        if what == "garbage":
            return Reply("not json", "", "fake", "not json")
        if what == "refuse":
            out = {"expressible": False, "differences_from_idea": ["can't"], "rule": None}
        elif what == "invalid":
            out = {"expressible": True, "differences_from_idea": [], "rule": {"signal": {"type": "nope"}}}
        else:
            out = {"expressible": True, "differences_from_idea": [], "rule": {"meta": {"name": "x"}, **what}}
        text = json.dumps(out)
        return Reply(text, "", "fake", text)


@pytest.fixture(scope="module")
def cases():
    return evaluate.load_cases(CASES)


def _perfect(cases):
    return {c["idea"]: (c["rule"] if c["expect"] == "rule" else "refuse") for c in cases}


def test_the_cases_file_is_valid_and_balanced(cases):
    assert len(cases) == 16
    for split in evaluate.SPLITS:
        rs = [c for c in cases if c["split"] == split]
        assert sum(c["expect"] == "refuse" for c in rs) == 3
        assert sum(c["expect"] == "rule" for c in rs) == 5


def test_heldout_holds_the_six_demo_texts_word_for_word(cases):
    prompts = Path(__file__).parents[1] / "demo" / "prompts"
    demo = {(prompts / f"idea{n}.txt").read_text(encoding="utf-8").strip() for n in range(1, 7)}
    assert demo <= {c["idea"] for c in cases if c["split"] == "heldout"}


def test_demo_ground_truth_matches_the_example_rules(cases):
    from edge_or_noise.rules import load_rule

    by_id = {c["id"]: c for c in cases}
    examples = Path(__file__).parents[1] / "examples" / "rules"
    for cid, name in [
        ("demo-3-gap-fade", "gap_fade"),
        ("demo-4-afternoon-momentum", "afternoon_momentum"),
        ("demo-6-midday-range-stop", "midday_continuation"),
    ]:
        assert by_id[cid]["expected"] == evaluate.body(load_rule(examples / f"{name}.toml")[0])


def test_a_perfect_model_scores_all_correct(cases):
    results = evaluate.evaluate(cases, FakeBackend(_perfect(cases)), {})
    assert {r["outcome"] for r in results} == {"correct"}
    s = evaluate.summarize(results)
    assert s["dev"]["correct"] == s["heldout"]["correct"] == 8


def test_each_outcome_class(cases):
    by_id = {c["id"]: c for c in cases}
    script = _perfect(cases)
    script[by_id["demo-3-gap-fade"]["idea"]] = "refuse"  # what the demo saw
    script[by_id["rsi-oversold"]["idea"]] = by_id["demo-5-midday-no-stop"]["rule"]  # approximated
    wrong = json.loads(json.dumps(by_id["demo-6-midday-range-stop"]["rule"]))
    wrong["exit"]["stop"]["fraction"] = 0.5
    script[by_id["demo-6-midday-range-stop"]["idea"]] = wrong
    script[by_id["since-open-points-stop"]["idea"]] = "garbage"
    results = {r["id"]: r for r in evaluate.evaluate(cases, FakeBackend(script), {})}

    assert results["demo-3-gap-fade"]["outcome"] == "false_refusal"
    assert results["rsi-oversold"]["outcome"] == "false_acceptance"
    assert results["demo-6-midday-range-stop"]["outcome"] == "wrong_rule"
    assert results["demo-6-midday-range-stop"]["expected"] == by_id["demo-6-midday-range-stop"]["expected"]
    assert results["since-open-points-stop"]["outcome"] == "error"
    assert sum(r["outcome"] == "correct" for r in results.values()) == 12  # the rest still ran


def test_a_rule_that_stays_invalid_is_an_error_not_a_crash(cases):
    case = cases[0]
    r = evaluate.run_case(case, FakeBackend({case["idea"]: "invalid"}))
    assert r["outcome"] == "error" and "attempts" in r["error"]


def test_meta_doesnt_affect_the_score(cases):
    case = next(c for c in cases if c["expect"] == "rule")
    rule = {**case["rule"], "meta": {"name": "something-else", "hypothesis": "whatever"}}
    assert evaluate.run_case(case, FakeBackend({case["idea"]: rule}))["outcome"] == "correct"


def test_main_writes_a_header_every_case_and_a_summary(tmp_path, cases, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)  # nothing may be written outside --out-dir
    out_dir = tmp_path / "scored"
    argv = ["--split", "dev", "--cases", str(CASES), "--out-dir", str(out_dir)]
    assert evaluate.main(argv, backend=FakeBackend(_perfect(cases))) == 0
    (out,) = out_dir.glob("*.jsonl")
    lines = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
    assert lines[0]["kind"] == "header"
    assert lines[0]["prompt_sha256"] == evaluate.prompt_hash()
    assert lines[0]["cases_sha256"] == evaluate.file_hash(CASES)
    assert [x["kind"] for x in lines[1:]] == ["case"] * 8 + ["summary"]
    assert lines[-1]["by_split"]["dev"]["correct"] == 8
    assert "False acceptances (inexpressible ideas turned into rules): 0" in capsys.readouterr().out
    assert [p.name for p in tmp_path.iterdir()] == ["scored"]  # no trial log, no rule files


def test_the_eval_builds_only_a_local_backend(tmp_path, cases, monkeypatch):
    made = []

    class StandInOllama(FakeBackend):
        def __init__(self, model):
            made.append(model)
            super().__init__(_perfect(cases))

        def digest(self):
            return "sha256:test"

    def no_api(*a, **k):
        raise AssertionError("the eval must never build an API backend")

    monkeypatch.setattr(agent, "AnthropicBackend", no_api)
    monkeypatch.setattr(agent, "OllamaBackend", StandInOllama)
    argv = ["--model", "some-model", "--split", "heldout", "--cases", str(CASES), "--out-dir", str(tmp_path)]
    assert evaluate.main(argv) == 0
    assert made == ["some-model"]
    (out,) = tmp_path.glob("*.jsonl")
    header = json.loads(out.read_text(encoding="utf-8").splitlines()[0])
    assert (header["model"], header["model_digest"], header["split"]) == ("some-model", "sha256:test", "heldout")


def test_cases_hash_ignores_line_endings(tmp_path):
    a, b = tmp_path / "a.toml", tmp_path / "b.toml"
    a.write_bytes(b"x = 1\ny = 2\n")
    b.write_bytes(b"x = 1\r\ny = 2\r\n")
    assert evaluate.file_hash(a) == evaluate.file_hash(b)


@pytest.mark.parametrize(
    ("text", "msg"),
    [
        ('[[case]]\nid="a"\nsplit="x"\nidea="i"\nexpect="refuse"\n', "split"),
        ('[[case]]\nid="a"\nsplit="dev"\nidea="i"\nexpect="maybe"\n', "expect"),
        ('[[case]]\nid="a"\nsplit="dev"\nidea="i"\nexpect="rule"\n[case.rule.signal]\ntype="nope"\n', "invalid"),
        ('[[case]]\nid="a"\nsplit="dev"\nidea="i"\nexpect="refuse"\n' * 2, "duplicate"),
    ],
)
def test_bad_cases_are_rejected(tmp_path, text, msg):
    p = tmp_path / "cases.toml"
    p.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=msg):
        evaluate.load_cases(p)
