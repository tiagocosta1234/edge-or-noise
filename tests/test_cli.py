import pytest

from conftest import make_rth_days, write_project
from edge_or_noise.__main__ import main


def test_cli_full_flow(tmp_path, capsys):
    cfg_path, rule_path = write_project(tmp_path, make_rth_days(n_days=300))
    cfg = ["--config", str(cfg_path)]

    assert main(["discover", str(rule_path), *cfg]) == 2  # not locked yet
    assert "not locked" in capsys.readouterr().err

    assert main(["lock", str(rule_path), *cfg]) == 0
    assert "Trials now: 1" in capsys.readouterr().out

    assert main(["discover", str(rule_path), *cfg]) == 0
    out = capsys.readouterr().out
    assert "discover: n=" in out and "# edge-or-noise report" in out

    assert main(["confirm", str(rule_path), *cfg]) == 2  # no edge in this market, so refused
    assert "REFUSED" in capsys.readouterr().err

    assert main(["verify", *cfg]) == 0
    assert "trial log OK: 3 entries" in capsys.readouterr().out

    assert main(["report", *cfg]) == 0
    assert "Verdict: FAIL" in capsys.readouterr().out


def test_cli_rejects_invalid_rule(tmp_path, capsys):
    cfg_path, rule_path = write_project(tmp_path, make_rth_days(n_days=30))
    rule_path.write_text(rule_path.read_text() + '\n[market]\nsymbol = "ES"\n')
    assert main(["lock", str(rule_path), "--config", str(cfg_path)]) == 2
    assert "unknown sections" in capsys.readouterr().err


def test_cli_missing_rule_argument(tmp_path, capsys):
    cfg_path, _ = write_project(tmp_path, make_rth_days(n_days=30))
    with pytest.raises(SystemExit) as e:
        main(["lock", "--config", str(cfg_path)])
    assert e.value.code == 2
    assert "lock needs a rule file" in capsys.readouterr().err


def test_cli_missing_config(tmp_path, capsys):
    assert main(["report", "--config", str(tmp_path / "nope.toml")]) == 2
    assert "error:" in capsys.readouterr().err


def test_cli_tampered_log(tmp_path, capsys):
    cfg_path, rule_path = write_project(tmp_path, make_rth_days(n_days=30))
    assert main(["lock", str(rule_path), "--config", str(cfg_path)]) == 0
    log = next(tmp_path.rglob("trials.jsonl"))
    log.write_text(log.read_text().replace("test-continuation", "edited-name"))
    capsys.readouterr()
    assert main(["verify", "--config", str(cfg_path)]) == 2
    assert "contents were edited" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda t: t.replace("[split]", "[splitt]"), "missing setting 'split'"),
        (lambda t: t.replace("[stats]", "[stats]\nalpah = 0.1"), "alpah"),
        (lambda t: t + "\n[[[", "not valid TOML"),
    ],
    ids=["missing-section", "typo-key", "bad-toml"],
)
def test_cli_bad_config(tmp_path, capsys, edit, message):
    cfg_path, _ = write_project(tmp_path, make_rth_days(n_days=30))
    cfg_path.write_text(edit(cfg_path.read_text()))
    assert main(["report", "--config", str(cfg_path)]) == 2
    err = capsys.readouterr().err
    assert err.startswith("error: ") and message in err


def test_cli_engine_bugs_are_not_hidden(tmp_path, monkeypatch):
    cfg_path, rule_path = write_project(tmp_path, make_rth_days(n_days=30))
    assert main(["lock", str(rule_path), "--config", str(cfg_path)]) == 0

    def boom(*args, **kwargs):
        raise ValueError("engine bug")

    monkeypatch.setattr("edge_or_noise.__main__.discover", boom)
    with pytest.raises(ValueError, match="engine bug"):
        main(["discover", str(rule_path), "--config", str(cfg_path)])
