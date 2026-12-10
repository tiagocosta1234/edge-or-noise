# Changelog

All notable changes to this project are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[semantic versioning](https://semver.org/spec/v2.0.0.html). Until 1.0, minor versions may break things.

## [Unreleased]

## [1.0.0] - 2026-12-10

### Added
- `propose` (v0.3): the model suggests up to `--n` ideas (at most 5) from what has been tried, and each
  one goes the `idea` way: translate, show the rule and the bar now and after, lock if you approve,
  discover. Never confirm. The model sees discovery summaries only, never confirmation results or prices.
  The translator gets the idea text only. Exact duplicates are skipped; near-duplicates (only numbers or
  times differ from a locked rule) aren't locked unless `--allow-near`, and then count as trials. A rule
  this config can't run is never locked. The rule and the bar are printed before each lock, also with
  `--yes`. Every lock records the session, the propose prompt's hash and the model's reason next to the
  translator's provenance. Rules and reasons: `docs/v0.3-propose.md`.
- The report says where each locked rule came from: a rule file written by a person, a person's idea
  translated by a model, or an idea a model suggested through `propose` (with its session, model, reason,
  and whether it was approved or locked with `--yes`). The header counts all three.
- A translation eval: `python -m edge_or_noise.evaluate` scores a local model against 16 ideas with
  known answers in `evals/translation/cases.toml`, split into dev and held-out before any run. It
  reports correct, wrong rule, false refusal, false acceptance and error separately. Every run records
  the model, its digest, and hashes of the prompt and the cases. It only calls the translator: no locks,
  no rule files, no trial log.
- `evaluate --resume FILE` finishes an interrupted eval run. It refuses if the model's digest, the prompt
  or the cases changed since the run started, and it marks where the run was resumed. A new run never
  overwrites an existing results file.
- Eval runs also record a hash of the reply's JSON schema. The schema is built from the rule language, so
  a new signal or stop type changes it even when the prompt text doesn't, and `--resume` refuses then.
- The translation eval's baseline, prompt v0 with `qwen3:30b-a3b`: 15 of 16 correct, no false
  acceptances, and one false refusal (the demo's gap-fade wording). Results are in
  `evals/translation/RESULTS.md`, and the full run is in `evals/translation/scored/`.
- A second eval set, `evals/translation/cases-2.toml` (10 cases: rewordings of the gap-fade miss and
  breakout ideas), and the rule a prompt change must pass, both written before any run.
- Eval results for prompt v1 (the breakout): 15 of 16 on the first set, every outcome the same as v0, and
  9 of 10 on the second. A prompt v2 aimed at the gap-fade miss fixed it but moved one breakout case
  from right to wrong, so it failed the pre-registered rule and was not merged. Details in
  `evals/translation/RESULTS.md`.
- A release workflow builds the package and uploads it to PyPI when a GitHub release is published, with
  PyPI trusted publishing (no stored token). It refuses a tag that doesn't match the package version.
- Dependabot keeps the CI actions up to date, grouped into one monthly update.
- Signal type `opening_range_breakout` (`range_start`, `range_end`, `entry_until`): long on the first
  1-minute close above the opening range, short below it, entering at the next bar's open. With `long` or
  `short` only that side is watched. An `anchor` stop sits at the range's opposite edge. The conventions
  are in `docs/design.md`, and an example is in `examples/rules/opening_range_breakout.toml`. It has
  only been tested on synthetic sessions; no breakout rule has been run on real data.

### Changed
- Eval results files are named after their case file too (`...-prompt-<hash>-<cases>-<split>.jsonl`):
  two case files run on the same day had the same name, and the overwrite guard refused the second.
  Runs from before this change keep their old names.
- The README opens with real output from the demo: one rule that ran and failed the bar, and one idea
  that was refused.
- Each trade now records its entry minute (`entry_min`), and the baselines replay every trade at its own
  entry minute. Results for the existing signal types are unchanged.
- The translation prompt and the reply schema describe the breakout, so translation scores from before
  this change belong to the previous prompt version.

## [0.2.1] - 2026-12-06

### Fixed
- The model's commentary on a discovery run could misread units and comparisons: in the six-idea demo
  it wrote R values as percentages and called a net mean below a baseline it beat. The commentary request
  now carries a `facts` block worked out by code: every number labelled with its unit, the cost per trade,
  each net-vs-baseline comparison and the count of positive years. The model is told to quote only
  those, never to convert units or write R or bp as a percentage. Verdicts were never affected: code
  decides those.

## [0.2.0] - 2026-12-06

### Added
- Signal type `direction_vs_prior_close`: the move from the previous session's close to `signal_time`,
  followed or faded, with an optional minimum move, entering at `entry_time`. It expresses gap fades and
  overnight momentum. Example rules for the original H1 and H2 ideas are in `examples/rules/`.
- `market.roll_calendar` (`"expiry_week"` or `"none"`). Signals that compare prices across sessions refuse
  to run without it, and every run records the roll days it skipped; the report shows the count. While
  unset, it's left out of the config hash, so existing trial logs keep matching.
- Tests reproducing the hand-run H1 and H2 studies on real data, run locally when the data is present.
- The agent: `python -m edge_or_noise idea "..."` turns a plain-English idea into a rule file with
  Claude (`claude-opus-5-5`), shows how the rule differs from the idea, asks before locking, then runs
  discovery and adds commentary. The model sees no market data when translating and no confirmation
  results ever. Ideas the rule language can't express are refused, and nothing is locked. Install with
  `pip install -e ".[agent]"`.
- Agent manual mode, no API key needed: `idea "..." --manual` writes the translation request to a
  prompt file to paste into a chat, and `idea "..." --reply reply.json` runs the chat's reply through
  the same checks. Lock entries record `source: manual`.
- The agent can run on your own machine: `idea "..." --local [MODEL]` uses a model under Ollama
  (default `qwen3:30b-a3b`), free and offline. The reply is held to the same JSON schema, at
  temperature 0 with a fixed seed. Lock entries record `source: local`, the model and its digest.
- The six-idea demo, run once on 6 Dec 2026 with the local model. Five of six outcomes match the
  pre-registration: ideas 1-2 refused, ideas 4-6 FAIL. Idea 3, the gap fade, was refused when it should
  have been translated. Results, mistakes and the model's commentary errors are in `demo/RESULTS.md`,
  and the run logs, rule files and demo trial log are committed. A dated errata section in
  `demo/README.md` corrects the pre-registered trade-count check. A test keeps the committed demo record
  consistent without market data.
- Lock entries can carry provenance (the idea text, the model's caveats, request IDs) without changing
  the rule hash.
- A test pins the hash of the example H3 rule, so a change to the rule defaults can't silently unlock
  rules in an existing trial log.
- `stats.prior_trials` in `edge.toml`: ideas already tried on the same data before the trial log
  started. They count towards the Bonferroni bar, and the report and `lock` show them. The setting is
  pinned with the rest of the config. With the default of 0, trial logs from 0.1.0 stay valid.

## [0.1.0] - 2026-12-04

### Added
- The honest runner: `lock`, `discover`, `confirm`, `report` and `verify` commands.
- Rule files with a closed schema. Unknown sections or keys are rejected, and each rule is identified
  by the hash of its normalized form, so any edit is a new trial.
- A hash-chained, append-only trial log, pinned to a hash of the split, market and stats settings.
- Discovery loads bars only up to the end of the discovery window.
- Confirmation is gated: it needs a discovery pass under the current Bonferroni bar, the same engine
  version and the same data file, and it runs once per rule.
- Baselines: always long, and the same trades on random days.
- A 1-minute bar simulator with costs, stops, R-multiple targets and time exits.
- A generated markdown report with per-year tables.
- A test that reproduces the original hand-run H3 study trade for trade, when local data is present.
- CI on Python 3.11 to 3.14 (Linux) and Windows: ruff, ruff format, strict mypy, and pytest with
  coverage. Warnings fail the tests.
- `py.typed`, so the package's type hints are visible to users.

### Fixed
- The command line now prints one clear error and exits with code 2 for an invalid rule, a missing
  file, a bad `edge.toml` or a tampered trial log, instead of a Python traceback.

## [0.0.1] - 2026-12-04

### Added
- The data validator: schema, integrity, tick grid, coverage, gaps, jumps, contract rolls, and
  agreement with a second data source. Available as `python -m edge_or_noise.validate`.
- Project skeleton, design document and rule format.

[Unreleased]: https://github.com/tiagocosta1234/edge-or-noise/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/tiagocosta1234/edge-or-noise/compare/v0.2.1...v1.0.0
[0.2.1]: https://github.com/tiagocosta1234/edge-or-noise/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/tiagocosta1234/edge-or-noise/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/tiagocosta1234/edge-or-noise/compare/v0.0.1...v0.1.0
[0.0.1]: https://github.com/tiagocosta1234/edge-or-noise/releases/tag/v0.0.1
