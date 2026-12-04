# Contributing

Thanks for your interest. Issues and pull requests are welcome.

## The one rule

This project exists to stop strategy research from fooling itself. A change that makes it easier
to pass by accident will not be merged, however convenient it is. Examples: re-running confirmation,
letting a rule choose its own metric, or loading data past the end of the discovery window.
If a change touches the runner, the trial log or the pass rule, explain in the pull request why
it keeps the guarantees in [docs/design.md](docs/design.md).

## Setup

```
git clone https://github.com/tiagocosta1234/edge-or-noise
cd edge-or-noise
python -m venv .venv
. .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

## Checks

CI runs these, and a pull request needs all of them to pass:

```
ruff check .
ruff format --check .
mypy
pytest --cov
```

- Tests must not need market data. Use the synthetic bars in `tests/conftest.py`. Tests that need
  real data must skip cleanly when it is missing (see `tests/test_reproduce_h3.py`).
- Warnings are errors in the test suite. Fix the cause rather than filtering the warning.
- New behaviour needs a test. A bug fix needs a test that fails without the fix.

## Pull requests

- Keep each pull request to one change.
- Add a line under `[Unreleased]` in [CHANGELOG.md](CHANGELOG.md).
- Never commit market data. Most data licences forbid redistributing it.
