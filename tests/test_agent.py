"""The agent layer, tested with a fake client: no network, no key, no model calls."""

import json
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from conftest import make_rth_days, write_project
from edge_or_noise import agent
from edge_or_noise.__main__ import main
from edge_or_noise.rules import DIRECTIONS, SIGNAL_TYPES, STOP_TYPES, TARGET_TYPES, load_rule, normalize, rule_hash
from edge_or_noise.trials import TrialLog

H3_IDEA = "At noon, trade in the direction of the move since the 09:30 open, and get out at 15:59."
H3_HASH = "9b2b3acec1578714b32dccc56fbf9d19e9cedf904a02fdf0934bfaa1bcb1505d"


def _reply(text, stop_reason="end_turn", model="claude-opus-5-5"):
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=[SimpleNamespace(type="text", text=text)],
        _request_id="req_test",
        model=model,
    )


def _translation(rule=None, expressible=True, differences=()):
    """What the model returns: every field present, null when unused (as the schema requires)."""
    out = {"expressible": expressible, "differences_from_idea": list(differences), "rule": None}
    if rule is not None:
        stop = {"type": "none", "points": None, "fraction": None, "lookback_days": None, **rule["exit"]["stop"]}
        target = {"type": "none", "r": None, **rule["exit"]["target"]}
        out["rule"] = {
            "meta": {"name": rule["meta"]["name"], "hypothesis": rule["meta"]["hypothesis"]},
            "signal": dict(rule["signal"]),
            "exit": {"time": rule["exit"]["time"], "stop": stop, "target": target},
        }
    return _reply(json.dumps(out))


class FakeClient:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.requests.append(kwargs)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


@pytest.fixture
def h3():
    rule, h = load_rule("examples/rules/midday_continuation.toml")
    return rule, h


# ------------------------------------------------------------------ guards on the rule format
def test_h3_hash_is_pinned(h3):
    """Any new default in rules.py would change this hash and silently unlock H3 in a live trial log."""
    assert h3[1] == H3_HASH


def test_output_schema_matches_the_rule_format():
    every_field = set().union(*SIGNAL_TYPES.values(), *STOP_TYPES.values(), *TARGET_TYPES.values())
    assert every_field <= set(agent.FIELD_TYPES)
    schema = agent.output_schema()
    rule = schema["properties"]["rule"]["properties"]
    assert rule["signal"]["properties"]["type"]["enum"] == sorted(SIGNAL_TYPES)
    assert rule["signal"]["properties"]["direction"]["enum"] == sorted(DIRECTIONS)
    assert rule["exit"]["properties"]["stop"]["properties"]["type"]["enum"] == sorted(STOP_TYPES)
    assert rule["exit"]["properties"]["target"]["properties"]["type"]["enum"] == sorted(TARGET_TYPES)

    def closed(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            for v in node.values():
                closed(v)

    closed(schema)


@pytest.mark.parametrize(
    "raw",
    [
        {"signal": {"type": "direction_since", "anchor_time": "09:30", "entry_time": "12:00"}},
        {
            "meta": {"name": 'quote "test"', "hypothesis": "back\\slash, é"},
            "signal": {"type": "direction_since", "anchor_time": "10:00", "entry_time": "11:00", "direction": "short"},
            "exit": {
                "time": "15:00",
                "stop": {"type": "points", "points": 12.5},
                "target": {"type": "r_multiple", "r": 2},
            },
        },
        {
            "signal": {"type": "direction_since", "anchor_time": "09:30", "entry_time": "13:00"},
            "exit": {"stop": {"type": "anchor"}},
        },
    ],
)
def test_rule_files_round_trip(tmp_path, raw):
    rule = normalize(raw)
    path = agent.write_rule(rule, tmp_path, idea="line one\nline two")
    assert load_rule(path) == (rule, rule_hash(rule))


def test_rule_file_name_cant_escape_the_directory(tmp_path):
    rule = normalize(
        {
            "meta": {"name": r"../../outside\evil:name"},
            "signal": {"type": "direction_since", "anchor_time": "09:30", "entry_time": "12:00"},
        }
    )
    path = agent.write_rule(rule, tmp_path / "rules")
    assert path.parent == tmp_path / "rules"
    assert path.name.startswith("outside-evil-name-")


def test_provenance_doesnt_change_the_hash(tmp_path, h3):
    rule, h = h3
    log = TrialLog(tmp_path / "t.jsonl")
    entry = log.lock(rule, h, provenance={"idea": "x"})
    assert entry["rule_hash"] == h and entry["payload"]["provenance"] == {"idea": "x"}
    plain = TrialLog(tmp_path / "u.jsonl").lock(rule, h)
    assert plain["payload"] == {"rule": rule}  # no provenance key unless given


# ------------------------------------------------------------------ translate
def test_translate_h3_gives_the_hand_written_rule(h3):
    rule, _ = h3
    client = FakeClient(_translation(rule))
    tr = agent.translate(H3_IDEA, client=client)
    assert tr.expressible and tr.attempts == 1
    strip = lambda r: {k: v for k, v in r.items() if k != "meta"}  # noqa: E731
    assert strip(tr.rule) == strip(rule)
    assert tr.rule["meta"]["author"] == "agent"
    assert tr.provenance()["idea"] == H3_IDEA
    assert tr.provenance()["served_by"] == ["claude-opus-5-5"]


def test_provenance_records_a_fallback_model(h3):
    tr = agent.translate(H3_IDEA, client=FakeClient(_translation(h3[0])))
    tr2 = agent.translate(
        H3_IDEA,
        client=FakeClient(SimpleNamespace(**{**vars(_translation(h3[0])), "model": "claude-opus-4-8"})),
    )
    assert tr.provenance()["served_by"] == ["claude-opus-5-5"]
    assert tr2.provenance()["served_by"] == ["claude-opus-4-8"]
    assert tr2.provenance()["model_requested"] == agent.MODEL


def test_control_characters_in_the_idea_still_give_a_loadable_file(tmp_path, h3):
    path = agent.write_rule(h3[0], tmp_path, idea="tab\there, bell\x07, nul\x00, done\rreturn")
    assert load_rule(path)[1] == h3[1]


def test_translate_request_holds_only_the_idea(h3):
    client = FakeClient(_translation(h3[0]))
    agent.translate(H3_IDEA, client=client)
    (req,) = client.requests
    assert req["model"] == agent.MODEL
    assert req["messages"] == [{"role": "user", "content": f"Idea:\n{H3_IDEA}"}]
    assert req["output_config"]["format"]["type"] == "json_schema"
    assert req["fallbacks"] == "default" and req["betas"] == ["server-side-fallback-2026-07-01"]
    assert "thinking" not in req  # can't be disabled on this model; effort is the control
    blob = json.dumps(req, default=str).lower()
    for word in ("summary", "baseline", "discovery", "confirmation", "parquet"):
        assert word not in blob


def test_translate_retries_an_invalid_rule(h3):
    bad = json.loads(_translation(h3[0]).content[0].text)
    bad["rule"]["signal"]["anchor_time"] = "13:00"  # after the entry time
    client = FakeClient(_reply(json.dumps(bad)), _translation(h3[0]))
    tr = agent.translate(H3_IDEA, client=client)
    assert tr.expressible and tr.attempts == 2
    feedback = client.requests[1]["messages"][-1]["content"]
    assert "anchor_time must be before" in feedback


def test_translate_gives_up_after_max_attempts(h3):
    bad = json.loads(_translation(h3[0]).content[0].text)
    bad["rule"]["exit"]["time"] = "25:00"
    client = FakeClient(*[_reply(json.dumps(bad))] * agent.MAX_ATTEMPTS)
    with pytest.raises(agent.AgentError, match="no valid rule"):
        agent.translate(H3_IDEA, client=client)
    assert len(client.requests) == agent.MAX_ATTEMPTS


@pytest.mark.parametrize(("stop_reason", "message"), [("refusal", "declined"), ("max_tokens", "cut off")])
def test_translate_stops_on_bad_stop_reasons(stop_reason, message):
    with pytest.raises(agent.AgentError, match=message):
        agent.translate(H3_IDEA, client=FakeClient(_reply("", stop_reason)))


def test_api_errors_become_agent_errors():
    err = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))
    with pytest.raises(agent.AgentError, match="couldn't reach the API"):
        agent.translate(H3_IDEA, client=FakeClient(err))


# ------------------------------------------------------------------ the idea command
def _project(tmp_path):
    cfg_path, rule_path = write_project(tmp_path, make_rth_days(n_days=300))
    rule, _ = load_rule(rule_path)
    return cfg_path, rule


def _lock_entries(tmp_path):
    return [e for e in TrialLog(tmp_path / "trials.jsonl").entries() if e["kind"] == "lock"]


def test_idea_command_full_flow(tmp_path, capsys):
    cfg_path, rule = _project(tmp_path)
    client = FakeClient(
        _translation(rule, differences=["exit at 15:59 chosen for 'the close'"]), _reply("Nothing here.")
    )
    argv = ["idea", H3_IDEA, "--yes", "--config", str(cfg_path), "--rules-dir", str(tmp_path / "rules")]
    assert main(argv, client=client) == 0
    out = capsys.readouterr().out
    assert "Verdict (decided by code): FAIL" in out
    assert "Commentary (from the model, not a verdict):\nNothing here." in out
    assert "exit at 15:59 chosen" in out

    (lock,) = _lock_entries(tmp_path)
    assert lock["payload"]["provenance"]["idea"] == H3_IDEA
    kinds = [e["kind"] for e in TrialLog(tmp_path / "trials.jsonl").entries()]
    assert "discovery" in kinds and "confirmation" not in kinds

    body = json.loads(client.requests[1]["messages"][0]["content"])
    assert set(body) == {"rule", "verdict", "facts", "discovery"}
    assert set(body["discovery"]) <= set(agent.COMMENT_FIELDS)  # no data path, no engine version
    assert body["discovery"]["window"] == ["2020-01-01", "2020-12-31"]  # the discovery window only
    for req in client.requests:
        blob = json.dumps(req, default=str)
        assert "parquet" not in blob and str(tmp_path) not in blob and str(tmp_path).replace("\\", "/") not in blob


def test_idea_command_asks_before_locking(tmp_path, monkeypatch, capsys):
    cfg_path, rule = _project(tmp_path)
    monkeypatch.setattr("builtins.input", lambda _: "n")
    argv = ["idea", H3_IDEA, "--config", str(cfg_path), "--rules-dir", str(tmp_path / "rules")]
    assert main(argv, client=FakeClient(_translation(rule))) == 0
    assert "Not locked" in capsys.readouterr().out
    assert _lock_entries(tmp_path) == []
    assert len(list((tmp_path / "rules").glob("*.toml"))) == 1


def test_idea_command_refuses_what_it_cant_express(tmp_path, capsys):
    cfg_path, _ = _project(tmp_path)
    client = FakeClient(_translation(expressible=False, differences=["needs the prior day's close"]))
    argv = ["idea", "Fade gaps over 0.3%", "--yes", "--config", str(cfg_path), "--rules-dir", str(tmp_path / "rules")]
    assert main(argv, client=client) == 3
    assert "needs the prior day's close" in capsys.readouterr().out
    assert _lock_entries(tmp_path) == []
    assert not (tmp_path / "rules").exists()


def test_idea_command_reports_agent_errors(tmp_path, capsys):
    cfg_path, _ = _project(tmp_path)
    argv = ["idea", H3_IDEA, "--yes", "--config", str(cfg_path), "--rules-dir", str(tmp_path / "rules")]
    assert main(argv, client=FakeClient(_reply("", "refusal"))) == 2
    assert "agent error: the model declined" in capsys.readouterr().err
    assert _lock_entries(tmp_path) == []


def test_idea_command_needs_text(tmp_path, capsys):
    cfg_path, _ = _project(tmp_path)
    with pytest.raises(SystemExit):
        main(["idea", "  ", "--config", str(cfg_path)])
    assert "idea needs the idea text" in capsys.readouterr().err


def _status_error(cls, code):
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls(f"status {code}", response=httpx2.Response(code, request=req), body=None)


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (_status_error(anthropic.AuthenticationError, 401), "rejected the credentials"),
        (_status_error(anthropic.RateLimitError, 429), "rate limited"),
        (_status_error(anthropic.InternalServerError, 500), "API error 500"),
    ],
    ids=["auth", "rate-limit", "server"],
)
def test_api_status_errors_become_agent_errors(error, message):
    with pytest.raises(agent.AgentError, match=message):
        agent.translate(H3_IDEA, client=FakeClient(error))


def test_other_exceptions_are_not_hidden():
    with pytest.raises(ZeroDivisionError):
        agent.translate(H3_IDEA, client=FakeClient(ZeroDivisionError("bug")))


def test_invalid_json_is_an_agent_error():
    with pytest.raises(agent.AgentError, match="valid JSON"):
        agent.translate(H3_IDEA, client=FakeClient(_reply("not json")))


# ------------------------------------------------------------------ manual mode (no API)
def _manual_reply(rule):
    return json.loads(_translation(rule).content[0].text)


def test_manual_prompt_holds_the_idea_and_schema_only():
    text = agent.manual_prompt(H3_IDEA)
    assert H3_IDEA in text and '"differences_from_idea"' in text
    for word in ("summary", "baseline", "parquet", "confirmation"):
        assert word not in text.lower()


def test_manual_reply_in_a_code_fence_is_accepted(h3):
    reply = "```json\n" + json.dumps(_manual_reply(h3[0])) + "\n```"
    tr = agent.parse_manual_reply(H3_IDEA, reply)
    assert tr.expressible and tr.source == "manual"
    assert tr.provenance()["source"] == "manual" and "model_requested" not in tr.provenance()


@pytest.mark.parametrize(
    ("reply", "message"),
    [("not json", "isn't valid JSON"), ('{"expressible": true, "rule": {}}', "Paste this error back")],
)
def test_manual_reply_errors_say_what_to_do(reply, message):
    with pytest.raises(agent.AgentError, match=message):
        agent.parse_manual_reply(H3_IDEA, reply)


def test_idea_manual_writes_a_prompt_and_locks_nothing(tmp_path, capsys):
    cfg_path, _ = _project(tmp_path)
    argv = ["idea", H3_IDEA, "--manual", "--config", str(cfg_path), "--rules-dir", str(tmp_path / "rules")]
    assert main(argv) == 0
    (prompt,) = (tmp_path / "rules").glob("prompt-*.md")
    assert H3_IDEA in prompt.read_text(encoding="utf-8")
    assert "--reply reply.json" in capsys.readouterr().out
    assert _lock_entries(tmp_path) == []


def test_idea_reply_runs_without_any_client(tmp_path, capsys):
    cfg_path, rule = _project(tmp_path)
    reply = tmp_path / "reply.json"
    reply.write_text(json.dumps(_manual_reply(rule)), encoding="utf-8")
    rules = tmp_path / "rules"
    argv = ["idea", H3_IDEA, "--reply", str(reply), "--yes", "--config", str(cfg_path), "--rules-dir", str(rules)]
    assert main(argv, client=None) == 0  # no client: an API call would fail
    assert "Verdict (decided by code): FAIL" in capsys.readouterr().out
    (lock,) = _lock_entries(tmp_path)
    assert lock["payload"]["provenance"]["source"] == "manual"
    (cp,) = rules.glob("commentary-prompt-*.md")
    text = cp.read_text(encoding="utf-8")
    assert "parquet" not in text and str(tmp_path) not in text and '"summary"' in text


def test_idea_reply_that_cant_be_expressed_locks_nothing(tmp_path):
    cfg_path, _ = _project(tmp_path)
    reply = tmp_path / "reply.json"
    reply.write_text(json.dumps({"expressible": False, "differences_from_idea": ["needs an EMA"], "rule": None}))
    argv = ["idea", "EMA pullback", "--reply", str(reply), "--config", str(cfg_path)]
    assert main(argv) == 3
    assert _lock_entries(tmp_path) == []


def test_manual_and_reply_cant_be_combined(tmp_path):
    with pytest.raises(SystemExit):
        main(["idea", H3_IDEA, "--manual", "--reply", "x.json"])


# ------------------------------------------------------------------ local model (Ollama), faked
class FakeOllama:
    """Stands in for Ollama's HTTP API: /api/tags lists models, /api/chat returns the queued replies."""

    def __init__(self, *contents, models=("qwen3:30b-a3b",), done_reason="stop"):
        self.contents = list(contents)
        self.models = models
        self.done_reason = done_reason
        self.calls = []

    def __call__(self, url, body):
        self.calls.append((url, body))
        if url.endswith("/api/tags"):
            return {"models": [{"name": m, "model": m, "digest": f"digest-{m}"} for m in self.models]}
        return {"model": body["model"], "message": {"content": self.contents.pop(0)}, "done_reason": self.done_reason}

    def chats(self):
        return [body for url, body in self.calls if url.endswith("/api/chat")]


def _local_text(rule=None, **kw):
    return _translation(rule, **kw).content[0].text


def _agent_hash(rule):
    """The hash of the rule as the agent writes it (author "agent"), same as an API translation gives."""
    return rule_hash(agent.to_rule(json.loads(_local_text(rule))["rule"]))


def test_local_translation_records_the_exact_model(h3):
    fake = FakeOllama(_local_text(h3[0]))
    tr = agent.translate(H3_IDEA, backend=agent.OllamaBackend(post=fake, url="http://x"))
    assert tr.rule_hash == _agent_hash(h3[0])
    prov = tr.provenance()
    assert prov["source"] == "local" and prov["runtime"] == "ollama"
    assert prov["model"] == "qwen3:30b-a3b" and prov["model_digest"] == "digest-qwen3:30b-a3b"
    (body,) = fake.chats()
    assert body["format"] == agent.output_schema() and body["stream"] is False
    assert body["options"]["temperature"] == 0 and body["options"]["seed"] == 0
    assert body["messages"][0] == {"role": "system", "content": agent.SYSTEM_TRANSLATE}
    assert body["messages"][1:] == [{"role": "user", "content": f"Idea:\n{H3_IDEA}"}]  # the idea, no data


def test_local_invalid_rule_is_sent_back_with_the_error(h3):
    bad = json.loads(_local_text(h3[0]))
    bad["rule"]["exit"]["time"] = "25:00"
    fake = FakeOllama(json.dumps(bad), _local_text(h3[0]))
    tr = agent.translate(H3_IDEA, backend=agent.OllamaBackend(post=fake, url="http://x"))
    assert tr.attempts == 2 and tr.rule_hash == _agent_hash(h3[0])
    retry = fake.chats()[1]["messages"]
    assert retry[2] == {"role": "assistant", "content": json.dumps(bad)}
    assert retry[3]["content"].startswith("That rule is invalid")


def test_local_refusal_locks_nothing_and_says_why():
    fake = FakeOllama(_local_text(expressible=False, differences=["needs an EMA"]))
    tr = agent.translate("EMA pullback", backend=agent.OllamaBackend(post=fake, url="http://x"))
    assert not tr.expressible and tr.rule is None and tr.differences == ["needs an EMA"]


def _raises(exc):
    def post(url, body):
        raise exc

    return post


@pytest.mark.parametrize(
    ("post", "message"),
    [
        (FakeOllama(models=("gemma4:latest",)), "ollama pull qwen3:30b-a3b"),
        (_raises(urllib.error.URLError("refused")), "couldn't reach Ollama"),
        (_raises(urllib.error.HTTPError("u", 404, "not found", {}, None)), "ollama pull"),  # type: ignore[arg-type]
        (_raises(urllib.error.HTTPError("u", 500, "boom", {}, None)), "Ollama error 500"),  # type: ignore[arg-type]
        (FakeOllama("{}", done_reason="length"), "cut off"),
    ],
    ids=["model-missing", "not-running", "chat-404", "server-error", "cut-off"],
)
def test_local_errors_say_what_to_do(post, message):
    with pytest.raises(agent.AgentError, match=message):
        agent.translate(H3_IDEA, backend=agent.OllamaBackend(post=post, url="http://x"))


def test_local_model_name_without_tag_matches_latest(h3):
    fake = FakeOllama(_local_text(h3[0]), models=("gemma4:latest",))
    tr = agent.translate(H3_IDEA, backend=agent.OllamaBackend("gemma4", post=fake, url="http://x"))
    assert tr.provenance()["model_digest"] == "digest-gemma4:latest"


@pytest.mark.parametrize(
    ("env", "url"),
    [
        (None, "http://127.0.0.1:11434"),
        ("0.0.0.0:11434", "http://127.0.0.1:11434"),
        ("http://box:9999/", "http://box:9999"),
        ("box", "http://box"),
    ],
)
def test_ollama_url_follows_ollama_host(monkeypatch, env, url):
    if env is None:
        monkeypatch.delenv("OLLAMA_HOST", raising=False)
    else:
        monkeypatch.setenv("OLLAMA_HOST", env)
    assert agent.ollama_url() == url


def test_idea_local_runs_with_no_api_client(tmp_path, capsys, monkeypatch):
    cfg_path, rule = _project(tmp_path)
    fake = FakeOllama(_local_text(rule), "The move is small next to its noise.")
    monkeypatch.setattr(agent, "_http", fake)
    argv = ["idea", H3_IDEA, "--local", "--yes", "--config", str(cfg_path), "--rules-dir", str(tmp_path / "r")]
    assert main(argv, client=None) == 0
    out = capsys.readouterr().out
    assert "Verdict (decided by code): FAIL" in out and "small next to its noise" in out
    (lock,) = _lock_entries(tmp_path)
    assert lock["payload"]["provenance"]["source"] == "local"
    comment_body = fake.chats()[1]["messages"][1]["content"]
    assert "parquet" not in comment_body and str(tmp_path) not in comment_body


def test_local_and_manual_cant_be_combined():
    with pytest.raises(SystemExit):
        main(["idea", H3_IDEA, "--local", "--manual"])


# ------------------------------------------------------------------ commentary facts
# In the six-idea demo the local model wrote R values as percentages and called a net mean "below" a
# baseline it beat. The fix: code states the units and makes every comparison. These use the demo's own
# logged runs (demo/demo-trials.jsonl) as fixtures.
def _demo_run(seq):
    path = Path(__file__).parents[1] / "demo" / "demo-trials.jsonl"
    entry = json.loads(path.read_text(encoding="utf-8").splitlines()[seq])
    assert entry["kind"] == "discovery"
    return entry["payload"]


def test_facts_for_an_R_run_state_the_unit_and_the_right_baseline_comparison():
    shown = {k: v for k, v in _demo_run(6).items() if k in agent.COMMENT_FIELDS}  # idea 6
    f = agent.comment_facts(shown)
    assert "Not a percentage" in f["unit"]
    assert f["net"] == "mean +0.0575 R, t +1.35, n 1021"
    assert f["net_vs_baselines"]["always_long"] == "net mean +0.0575 R is above the always_long mean +0.0240 R"
    assert f["years"]["2019"] == "mean -0.1994 R, n 42"
    assert f["positive_years"] == "2 of 5: 2020, 2022"
    assert "%" not in json.dumps({k: v for k, v in f.items() if k != "unit"})


def test_facts_for_a_bp_run():
    shown = {k: v for k, v in _demo_run(2).items() if k in agent.COMMENT_FIELDS}  # idea 4
    f = agent.comment_facts(shown)
    assert f["unit"].startswith("bp:")
    assert f["net"] == "mean -1.94 bp, t -1.52, n 959"
    assert f["gross"] == "mean -1.12 bp, t -0.88"
    assert f["costs"] == "average cost per trade +0.82 bp"
    assert all("is not above" in s for s in f["net_vs_baselines"].values())
    assert f["years"]["2022"] == "mean -4.29 bp, n 228"
    assert f["positive_years"] == "1 of 5: 2020"


def test_facts_with_no_trades_are_left_out():
    shown = {"metric": "R", "summary": {"n": 0}, "gross_summary": {"n": 0}, "baselines": {}, "by_year": {}}
    assert agent.comment_facts(shown) == {"unit": agent.UNITS["R"]}


def test_comment_sends_the_facts_and_the_unit_rule():
    payload = _demo_run(6)
    client = FakeClient(_reply("Fine."))
    assert agent.comment({"meta": {}}, payload, "FAIL", client=client) == "Fine."
    req = client.requests[0]
    assert "never write R or bp as a percentage" in req["system"]
    body = json.loads(req["messages"][0]["content"])
    assert body["facts"] == agent.comment_facts(body["discovery"])
    assert "parquet" not in json.dumps(body)  # the data file stays out, facts included


# ------------------------------------------------------------------ propose command (v0.3)
def _proposals(*ideas):
    return json.dumps({"ideas": [{"idea": t, "why": f"why: {t}", "draws_on": []} for t in ideas]})


def test_propose_command_full_flow(tmp_path, capsys, monkeypatch):
    cfg_path, rule = _project(tmp_path)
    fake = FakeOllama(
        _proposals(H3_IDEA, "Buy when RSI is below 30."),
        _local_text(rule),
        _local_text(None, expressible=False, differences=["no indicators in the language"]),
    )
    monkeypatch.setattr(agent, "_http", fake)
    argv = ["propose", "--n", "2", "--local", "--yes", "--config", str(cfg_path), "--rules-dir", str(tmp_path / "r")]
    assert main(argv, client=None) == 0
    out = capsys.readouterr().out
    assert "0 trials so far" in out and "2 ideas proposed" in out
    assert "Bar now t" in out and "Locking (--yes)." in out  # the bar is shown even with --yes
    assert "Idea 1: locked" in out and "Verdict (decided by code): FAIL" in out
    assert "Idea 2: not expressible" in out and "no indicators in the language" in out
    assert "locked 1 new trial: 0 -> 1" in out
    (lock,) = _lock_entries(tmp_path)
    prov = lock["payload"]["provenance"]
    assert prov["source"] == "local" and prov["propose"]["source"] == "propose"
    assert prov["propose"]["approved"] == "--yes"
    chats = fake.chats()
    assert chats[0]["format"]["properties"]["ideas"]["maxItems"] == 2
    assert chats[1]["messages"][1:] == [{"role": "user", "content": f"Idea:\n{H3_IDEA}"}]  # idea text only
    kinds = [e["kind"] for e in TrialLog(tmp_path / "trials.jsonl").entries()]
    assert "confirmation" not in kinds  # propose never confirms
    # Rule 6: the report says which trials a machine suggested.
    assert main(["report", "--config", str(cfg_path)]) == 0
    report = capsys.readouterr().out
    assert "0 written by a person, 0 a person's idea translated by a model, **1 suggested by a model**" in report
    assert "Origin: **suggested by a model** (propose session `" in report and "locked with --yes" in report
    assert f"Its reason: why: {H3_IDEA}" in report


def test_propose_command_asks_before_each_lock(tmp_path, capsys, monkeypatch):
    cfg_path, rule = _project(tmp_path)
    monkeypatch.setattr(agent, "_http", FakeOllama(_proposals(H3_IDEA), _local_text(rule)))
    monkeypatch.setattr("builtins.input", lambda _: "n")
    argv = ["propose", "--n", "1", "--local", "--config", str(cfg_path), "--rules-dir", str(tmp_path / "r")]
    assert main(argv, client=None) == 0
    out = capsys.readouterr().out
    assert "Bar now t" in out and "Idea 1: declined" in out and "locked 0 new trials" in out
    assert _lock_entries(tmp_path) == []


@pytest.mark.parametrize("extra", [["--n", "6"], ["--n", "0"], ["some idea text"], ["--manual"], ["--reply", "r.json"]])
def test_propose_command_rejects_bad_arguments(tmp_path, extra):
    cfg_path, _ = _project(tmp_path)
    with pytest.raises(SystemExit) as e:
        main(["propose", *extra, "--config", str(cfg_path)])
    assert e.value.code == 2


def test_propose_command_reports_agent_errors(tmp_path, capsys, monkeypatch):
    cfg_path, _ = _project(tmp_path)
    monkeypatch.setattr(agent, "_http", FakeOllama("not json"))
    assert main(["propose", "--local", "--config", str(cfg_path)], client=None) == 2
    assert "agent error" in capsys.readouterr().err


def test_propose_command_never_locks_a_rule_this_config_cant_run(tmp_path, capsys, monkeypatch):
    # The test project has no market.roll_calendar, so a prior-close signal is refused before the lock.
    cfg_path, _ = _project(tmp_path)
    gap = normalize(
        {
            "meta": {"name": "fade-gap", "hypothesis": "gaps fill"},
            "signal": {
                "type": "direction_vs_prior_close",
                "signal_time": "09:30",
                "entry_time": "09:30",
                "fade": True,
                "min_move_pct": 0.3,
            },
            "exit": {"time": "15:59"},
        }
    )
    monkeypatch.setattr(agent, "_http", FakeOllama(_proposals("Fade gaps over 0.3%."), _local_text(gap)))
    argv = ["propose", "--n", "1", "--local", "--yes", "--config", str(cfg_path), "--rules-dir", str(tmp_path / "r")]
    assert main(argv, client=None) == 0
    out = capsys.readouterr().out
    assert "Idea 1: can't run" in out and "roll_calendar" in out and "locked 0 new trials" in out
    assert _lock_entries(tmp_path) == []


def test_report_tells_the_three_origins_apart(tmp_path, capsys):
    from edge_or_noise.report import origin

    def lock(prov):
        return {"payload": {"rule": {}, **({"provenance": prov} if prov is not None else {})}}

    assert origin(lock(None)) == "person"
    assert origin(lock({"idea": "x", "source": "local"})) == "translated"
    assert origin(lock({"idea": "x", "source": "manual"})) == "translated"
    assert origin(lock({"idea": "x", "source": "local", "propose": {"source": "propose"}})) == "proposed"
