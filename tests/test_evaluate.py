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
    assert lines[0]["schema_sha256"] == evaluate.schema_hash()
    assert [x["kind"] for x in lines[1:]] == ["case"] * 8 + ["summary"]
    assert lines[-1]["by_split"]["dev"]["correct"] == 8
    assert "False acceptances (inexpressible ideas turned into rules): 0" in capsys.readouterr().out
    assert [p.name for p in tmp_path.iterdir()] == ["scored"]  # no trial log, no rule files


def test_each_case_file_gets_its_own_results_file(tmp_path, cases):
    other = tmp_path / "cases-2.toml"
    other.write_bytes(CASES.read_bytes())
    out_dir = tmp_path / "scored"
    for path in (CASES, other):
        argv = ["--split", "dev", "--cases", str(path), "--out-dir", str(out_dir)]
        assert evaluate.main(argv, backend=FakeBackend(_perfect(cases))) == 0
    names = sorted(p.name for p in out_dir.glob("*.jsonl"))
    assert len(names) == 2
    assert names[0].endswith("-cases-2-dev.jsonl") and names[1].endswith("-cases-dev.jsonl")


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


# ------------------------------------------------------------------ resuming an interrupted run
class Interrupted(Exception):
    pass


def _interrupted_run(tmp_path, cases, after):
    """A results file left by a run stopped after ``after`` cases, as the real baseline was."""
    count = 0

    def stop(_r):
        nonlocal count
        count += 1
        if count == after:
            raise Interrupted

    header = {
        "time": "2026-12-06T21:38:00+00:00",
        "model": "fake",
        "model_digest": "",
        "prompt_sha256": evaluate.prompt_hash(),
        "cases_sha256": evaluate.file_hash(CASES),
        "split": "all",
    }
    out = tmp_path / "run.jsonl"
    with pytest.raises(Interrupted):
        evaluate.evaluate(cases, FakeBackend(_perfect(cases)), header, out, stop)
    return out


def test_resume_finishes_only_the_missing_cases(tmp_path, cases):
    out = _interrupted_run(tmp_path, cases, after=3)
    backend = FakeBackend(_perfect(cases))
    assert evaluate.main(["--resume", str(out), "--cases", str(CASES)], backend=backend) == 0
    assert backend.calls == 13
    kinds = [json.loads(x)["kind"] for x in out.read_text(encoding="utf-8").splitlines()]
    assert kinds == ["header"] + ["case"] * 3 + ["resume"] + ["case"] * 13 + ["summary"]
    header, done, complete = evaluate.read_run(out)
    assert complete and len(done) == 16 and len({r["id"] for r in done}) == 16
    assert header["time"] == "2026-12-06T21:38:00+00:00"  # the original header is kept


def test_resume_refuses_a_changed_prompt(tmp_path, cases, monkeypatch, capsys):
    out = _interrupted_run(tmp_path, cases, after=2)
    before = out.read_bytes()
    monkeypatch.setattr(agent, "SYSTEM_TRANSLATE", agent.SYSTEM_TRANSLATE + " Be careful.")
    assert evaluate.main(["--resume", str(out), "--cases", str(CASES)], backend=FakeBackend({})) == 2
    assert "prompt_sha256 changed" in capsys.readouterr().err
    assert out.read_bytes() == before


def test_resume_refuses_a_complete_run(tmp_path, cases):
    out = tmp_path / "s"
    argv = ["--split", "dev", "--cases", str(CASES), "--out-dir", str(out)]
    assert evaluate.main(argv, backend=FakeBackend(_perfect(cases))) == 0
    (run,) = out.glob("*.jsonl")
    assert evaluate.main(["--resume", str(run), "--cases", str(CASES)], backend=FakeBackend({})) == 2


def test_a_run_is_never_overwritten(tmp_path, cases, capsys):
    argv = ["--split", "dev", "--cases", str(CASES), "--out-dir", str(tmp_path)]
    assert evaluate.main(argv, backend=FakeBackend(_perfect(cases))) == 0
    (run,) = tmp_path.glob("*.jsonl")
    before = run.read_bytes()
    assert evaluate.main(argv, backend=FakeBackend(_perfect(cases))) == 2
    assert "never overwritten" in capsys.readouterr().err
    assert run.read_bytes() == before


def test_read_run_rejects_a_file_without_a_header(tmp_path):
    p = tmp_path / "x.jsonl"
    p.write_text('{"kind": "case"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="no header"):
        evaluate.read_run(p)


def test_resume_refuses_a_changed_reply_schema(tmp_path, cases, monkeypatch, capsys):
    out = _interrupted_run(tmp_path, cases, after=2)
    lines = out.read_text(encoding="utf-8").splitlines()
    header = json.loads(lines[0])
    header["schema_sha256"] = "0" * 64  # the rule language changed since the run started
    out.write_text("\n".join([json.dumps(header), *lines[1:]]) + "\n", encoding="utf-8")
    assert evaluate.main(["--resume", str(out), "--cases", str(CASES)], backend=FakeBackend({})) == 2
    assert "schema_sha256 changed" in capsys.readouterr().err


def test_a_new_signal_type_changes_the_schema_hash(monkeypatch):
    from edge_or_noise import rules

    before = evaluate.schema_hash()
    monkeypatch.setitem(rules.SIGNAL_TYPES, "opening_range", {"entry_time"})
    assert evaluate.schema_hash() != before


def test_resume_of_a_run_without_a_schema_hash_records_it(tmp_path, cases):
    out = _interrupted_run(tmp_path, cases, after=3)  # header written by evaluate(): no schema hash here
    assert "schema_sha256" not in json.loads(out.read_text(encoding="utf-8").splitlines()[0])
    assert evaluate.main(["--resume", str(out), "--cases", str(CASES)], backend=FakeBackend(_perfect(cases))) == 0
    resume = next(json.loads(x) for x in out.read_text(encoding="utf-8").splitlines() if '"resume"' in x)
    assert resume["schema_sha256"] == evaluate.schema_hash()
